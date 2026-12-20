"""retina-adsb-node: the single source of ADS-B truth on a RETINA node.

Runs readsb on the node's local receivers (a user's own receiver and the USB
dongle), falls back to network sources when no local receiver is live, and
serves one aircraft.json for blah2-api plus a /health report. The rules, and the reasons behind each one, are in
docs/DESIGN.md.

Invariants a future editor must keep:
- Consumers are answered from memory. Nothing on a request path waits on the
  network or on readsb.
- `now` in the served payload is the time the data was true, never the time it
  was fetched or served. blah2-api computes each position's time as
  now - seen_pos.
- A source that answers empty, garbage or nothing moves selection on to the
  next one. Empty is only reported when every network source answered empty.
- The dongle is claimed only when the choice is unambiguous: exactly one RTL
  device, and blah2 not using an RTL radio. readsb runs with
  --device-type=none otherwise, so it never opens a radio we did not claim.
"""

from __future__ import annotations

import argparse
import http.client
import json
import logging
import math
import os
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import yaml

__version__ = "0.2.0"

log = logging.getLogger("retina-adsb-node")

DEFAULT_UPSTREAMS = ("https://adsb.retina.fm", "https://api.adsb.lol")
DEFAULT_RADIUS_NM = 40.0
MAX_RADIUS_NM = 250.0
# readsb --net-connector input protocols. Output protocols would make readsb
# send data to the "receiver" instead of reading from it.
INPUT_PROTOCOLS = frozenset({"beast_in", "raw_in", "sbs_in", "sbs_in_jaero", "uat_in", "planefinder_in", "asterix_in"})
USER_AGENT = f"retina-adsb-node/{__version__} (+https://github.com/offworldlabs/retina-adsb-node)"

TICK_S = 1.0
LOCAL_FRESH_S = 5.0  # readsb rewrites aircraft.json every second
# No new messages for this long and the receiver counts as silent. Kept equal to
# blah2-api's match age: past it, a silent receiver's positions are useless.
RECEIVER_SILENT_S = 20.0
NETWORK_INTERVAL_S = 3.0
SOURCE_TIMEOUT_S = 1.5
MAX_BODY_BYTES = 8 * 1024 * 1024
NETWORK_MAX_AGE_S = 20.0  # blah2-api's matcher ignores positions older than this
UPSTREAM_FUTURE_SKEW_S = 5.0
UPSTREAM_PAST_SKEW_S = 60.0
READSB_RESTART_DELAY_S = 5.0
# A rate-limited upstream (HTTP 429) is left alone for its Retry-After, or this
# long without one, and never longer than the cap.
RATE_LIMIT_DEFAULT_S = 10.0
RATE_LIMIT_MAX_S = 600.0

DONGLE_SCAN_S = 5.0
# USB ids of RTL2832U dongles, the fleet-standard ADS-B receiver.
RTL_USB_IDS = frozenset({("0bda", "2832"), ("0bda", "2838")})
# The kernel's TV-tuner driver binds these dongles; librtlsdr detaches it.
KERNEL_TV_DRIVER = "dvb_usb_rtl28xxu"


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Receiver:
    host: str
    port: int
    protocol: str

    def connector(self) -> str:
        return f"{self.host},{self.port},{self.protocol}"


@dataclass(frozen=True)
class Settings:
    receiver: Receiver | None = None
    receiver_error: str | None = None
    network: bool = True
    upstreams: tuple[str, ...] = DEFAULT_UPSTREAMS
    radius_nm: float = DEFAULT_RADIUS_NM
    location: tuple[float, float] | None = None
    # adsb.device: None claims by the rule, "off" never claims, anything else is
    # the serial number of the one dongle to claim.
    device: str | None = None
    blah2_capture: str | None = None  # blah2's capture.device.type
    notes: tuple[str, ...] = ()


def parse_receiver(value: object) -> tuple[Receiver | None, str | None]:
    """Parse "host,port,protocol". Returns (receiver, None) or (None, error); empty is (None, None)."""
    if value is None or value == "":
        return None, None
    if not isinstance(value, str):
        return None, "must be a string host,port,protocol"
    parts = value.split(",")
    if len(parts) != 3:
        return None, "must be host,port,protocol"
    host, port, protocol = (p.strip() for p in parts)
    if not host or any(c.isspace() or not c.isprintable() or c in "\"'" for c in host):
        return None, "host is empty or contains spaces, quotes or control characters"
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        return None, "port must be a number from 1 to 65535"
    if protocol not in INPUT_PROTOCOLS:
        return None, f"protocol must be one of {', '.join(sorted(INPUT_PROTOCOLS))}"
    return Receiver(host, int(port), protocol), None


def _number(value: object) -> float | None:
    # bool is an int subclass and a string would be concatenated downstream:
    # both are rejected rather than coerced.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _section(mapping: object, key: str) -> dict:
    value = mapping.get(key) if isinstance(mapping, dict) else None
    return value if isinstance(value, dict) else {}


def _location(config: dict) -> tuple[float, float] | None:
    rx = _section(_section(config, "location"), "rx")
    lat, lon = _number(rx.get("latitude")), _number(rx.get("longitude"))
    if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        return None
    return lat, lon


def _upstreams(value: object, notes: list[str]) -> tuple[str, ...]:
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple)):
        notes.append("upstreams is not a list; using the defaults")
        return DEFAULT_UPSTREAMS
    cleaned = []
    for entry in value:
        url = entry.strip().rstrip("/") if isinstance(entry, str) else ""
        if url.startswith(("http://", "https://")) and not any(c.isspace() for c in url):
            cleaned.append(url)
        elif url:
            notes.append(f"ignored upstream {url!r}: not an http(s) URL")
    return tuple(cleaned)


def _device(value: object, notes: list[str]) -> str | None:
    if value is None or value == "" or value == "auto":
        return None
    if not isinstance(value, str) or not value or any(c.isspace() or not c.isprintable() or c in ",\"'" for c in value):
        notes.append(f"device {value!r} is not 'off' or a serial number; claiming by the rule")
        return None
    return value


def _blah2_capture(config: dict) -> str | None:
    value = _section(_section(config, "capture"), "device").get("type")
    return value if isinstance(value, str) else None


def blah2_uses_rtl(capture_type: str | None) -> bool:
    """True for blah2 capture types built on RTL chips (the KrakenSDR is five of them)."""
    kind = (capture_type or "").lower()
    return kind == "kraken" or "rtl" in kind


def settings_from_config(config: object) -> Settings:
    """Build Settings from a merged config.yml. Never raises: bad values become notes."""
    config = config if isinstance(config, dict) else {}
    notes: list[str] = []
    adsb = config.get("adsb")
    if isinstance(adsb, dict):
        values = {
            "receiver": adsb.get("receiver"),
            "network": adsb.get("network", True),
            "upstreams": adsb.get("upstreams", DEFAULT_UPSTREAMS),
            "radius": adsb.get("radius_nm", DEFAULT_RADIUS_NM),
            "device": adsb.get("device"),
        }
    else:
        # A node whose retina-node release predates the adsb: block. Read the
        # settings it has today so a shadow run and the first cutover behave
        # as that node is configured.
        legacy = _section(config, "tar1090")
        values = {
            "receiver": legacy.get("adsb_source"),
            "network": legacy.get("adsblol_fallback", True),
            "upstreams": legacy.get("adsb_upstreams", DEFAULT_UPSTREAMS),
            "radius": legacy.get("adsblol_radius", DEFAULT_RADIUS_NM),
            "device": None,
        }
        notes.append("no adsb: block; using the legacy tar1090: settings")

    receiver, receiver_error = parse_receiver(values["receiver"])
    if receiver_error:
        notes.append(f"receiver ignored: {receiver_error}")

    network = values["network"]
    if not isinstance(network, bool):
        notes.append("network is not true or false; using true")
        network = True

    radius = _number(values["radius"])
    if radius is None or radius <= 0:
        notes.append(f"radius {values['radius']!r} is not a positive number; using {DEFAULT_RADIUS_NM:g}")
        radius = DEFAULT_RADIUS_NM
    radius = min(radius, MAX_RADIUS_NM)

    return Settings(
        receiver=receiver,
        receiver_error=receiver_error,
        network=network,
        upstreams=_upstreams(values["upstreams"], notes),
        radius_nm=radius,
        location=_location(config),
        device=_device(values["device"], notes),
        blah2_capture=_blah2_capture(config),
        notes=tuple(notes),
    )


def load_settings(path: Path) -> Settings:
    try:
        config = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as exc:
        log.error("cannot read %s: %s", path, exc)
        return Settings(notes=(f"cannot read config: {exc.__class__.__name__}",))
    return settings_from_config(config)


# --------------------------------------------------------------------------
# Network sources
# --------------------------------------------------------------------------


class SourceError(Exception):
    """A network source did not give a usable answer."""

    def __init__(self, message: str, retry_after_s: float | None = None):
        super().__init__(message)
        self.retry_after_s = retry_after_s  # set for HTTP 429: wait this long before asking again


def retry_after(value: str | None) -> float:
    """Seconds to wait after an HTTP 429, from its Retry-After header (seconds form only)."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return RATE_LIMIT_DEFAULT_S
    if not math.isfinite(seconds) or seconds < 0:
        return RATE_LIMIT_DEFAULT_S
    return min(seconds, RATE_LIMIT_MAX_S)


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def upstream_url(base: str, location: tuple[float, float], radius_nm: float) -> str:
    lat, lon = location
    return f"{base}/v2/lat/{_fmt(lat)}/lon/{_fmt(lon)}/dist/{_fmt(radius_nm)}"


def upstream_now(value: object, requested_at: float) -> float:
    """The time an upstream's snapshot was true, in seconds.

    The v2 envelope's `now` (ms) is what its seen_pos values are measured from.
    It is used when it is plausible; otherwise the request time is the best
    bound available.
    """
    ms = _number(value)
    if ms is not None:
        now = ms / 1000.0
        if requested_at - UPSTREAM_PAST_SKEW_S <= now <= requested_at + UPSTREAM_FUTURE_SKEW_S:
            return now
    return requested_at


def fetch_v2(url: str, timeout: float = SOURCE_TIMEOUT_S, max_bytes: int = MAX_BODY_BYTES) -> tuple[float, list[dict]]:
    """Fetch an adsb.lol v2 response. Returns (now, aircraft) or raises SourceError.

    The read has an overall deadline and a size cap, so a slow-dripping or
    endless upstream fails rather than holding the refresh.
    """
    requested_at = time.time()
    deadline = time.monotonic() + timeout
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    body = bytearray()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            while chunk := response.read1(65536):
                body += chunk
                if len(body) > max_bytes:
                    raise SourceError("response too large")
                if time.monotonic() > deadline:
                    raise SourceError("timed out reading the response")
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise SourceError("HTTP 429", retry_after(exc.headers.get("Retry-After"))) from None
        raise SourceError(f"HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise SourceError(f"{reason}") from None

    try:
        data = json.loads(body)
    except ValueError:
        raise SourceError("response is not JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("ac"), list):
        raise SourceError("response is not an adsb.lol v2 envelope")
    aircraft = [a for a in data["ac"] if isinstance(a, dict) and isinstance(a.get("hex"), str)]
    return upstream_now(data.get("now"), requested_at), aircraft


# --------------------------------------------------------------------------
# readsb
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class RtlDevice:
    name: str  # sysfs name, e.g. "3-1"
    usb_id: str  # vendor:product
    serial: str | None
    driver: str | None  # kernel driver bound to its first interface, if any


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def scan_rtl(sysfs: Path) -> list[RtlDevice]:
    """The RTL2832U dongles attached, from /sys/bus/usb/devices."""
    try:
        entries = sorted(sysfs.iterdir())
    except OSError:
        return []
    devices = []
    for entry in entries:
        if ":" in entry.name:  # an interface, not a device
            continue
        vendor, product = _read(entry / "idVendor"), _read(entry / "idProduct")
        if (vendor, product) not in RTL_USB_IDS:
            continue
        driver = None
        for interface in sorted(entry.glob(f"{entry.name}:*")):
            link = interface / "driver"
            if link.is_symlink():
                driver = Path(os.readlink(link)).name
                break
        devices.append(RtlDevice(entry.name, f"{vendor}:{product}", _read(entry / "serial"), driver))
    return devices


def choose_dongle(devices: list[RtlDevice], settings: Settings) -> tuple[RtlDevice | None, str | None, str]:
    """Apply the claim rule. Returns (device, readsb --device value, state)."""
    if settings.device == "off":
        return None, None, "turned off (adsb.device: off)"
    if settings.device:
        for device in devices:
            if device.serial == settings.device:
                return device, settings.device, f"claimed {device.name} by serial (adsb.device)"
        return None, None, f"adsb.device {settings.device!r} is not attached"
    if not devices:
        return None, None, "no RTL device"
    if blah2_uses_rtl(settings.blah2_capture):
        return None, None, f"blah2 uses an RTL radio ({settings.blah2_capture}); not claiming"
    if len(devices) > 1:
        return None, None, f"ambiguous: {len(devices)} RTL devices; not claiming"
    # Exactly one RTL device, so librtlsdr's index 0 is it.
    return devices[0], "0", f"claimed {devices[0].name}"


def readsb_command(
    settings: Settings, binary: str, json_dir: Path, beast_port: int, bind: str, device: str | None = None
) -> list[str]:
    command = [
        binary,
        "--net",
        "--quiet",
        f"--write-json={json_dir}",
        "--write-json-every=1",
        f"--net-bind-address={bind}",
        f"--net-bo-port={beast_port}",
        "--net-connector-delay=5",
    ]
    if settings.location:
        lat, lon = settings.location
        command += [f"--lat={lat}", f"--lon={lon}"]
    if settings.receiver:
        command.append(f"--net-connector={settings.receiver.connector()}")
    # Always explicit: readsb built with RTL-SDR support would otherwise open
    # whatever RTL device it finds, including one we chose not to claim.
    command += ["--device-type=rtlsdr", f"--device={device}"] if device is not None else ["--device-type=none"]
    return command


def loggable(command: list[str]) -> str:
    """The readsb command for the log, with the node's location left out."""
    return " ".join(
        "--lat=..." if a.startswith("--lat=") else "--lon=..." if a.startswith("--lon=") else a for a in command
    )


class Readsb:
    """Keeps one readsb process running, restarting it if it exits. No command: nothing runs."""

    def __init__(self, command: list[str] | None):
        self.command = command
        self.process: subprocess.Popen | None = None
        self.restarts = 0
        self._next_start = 0.0

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def set_command(self, command: list[str] | None) -> None:
        """Switch to a new command (the dongle was claimed or released). Not counted as a restart."""
        if command == self.command:
            return
        self.stop()
        self.command, self.process, self._next_start = command, None, 0.0

    def supervise(self) -> None:
        if self.command is None or self.running():
            return
        if self.process is not None:
            log.warning("readsb exited with %s", self.process.returncode)
            self.process = None
            self.restarts += 1
            self._next_start = time.monotonic() + READSB_RESTART_DELAY_S
        if time.monotonic() >= self._next_start:
            log.info("starting readsb: %s", loggable(self.command))
            try:
                self.process = subprocess.Popen(self.command)
            except OSError as exc:
                log.error("cannot start readsb: %s", exc)
                self._next_start = time.monotonic() + READSB_RESTART_DELAY_S

    def stop(self) -> None:
        if self.running():
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()


# --------------------------------------------------------------------------
# Selection
# --------------------------------------------------------------------------


@dataclass
class UpstreamState:
    base: str
    last_success: float | None = None  # wall time
    last_error: str | None = None
    last_aircraft: int | None = None
    retry_at: float = 0.0  # monotonic; not asked again before this after an HTTP 429

    @property
    def name(self) -> str:
        return urlsplit(self.base).netloc or self.base


@dataclass
class NetworkResult:
    source: str | None  # None when every source answered with no aircraft
    now: float
    aircraft: list[dict] = field(default_factory=list)


class Selector:
    """Chooses one source each tick and publishes it. tick() runs on one background thread."""

    def __init__(
        self,
        settings: Settings,
        json_dir: Path,
        readsb: Readsb | None = None,
        fetch=fetch_v2,
        sysfs: Path | None = None,
        make_command=None,
    ):
        self.settings = settings
        self.json_dir = json_dir
        self.readsb = readsb
        self.fetch = fetch
        # Dongle scanning runs only with both: the USB sysfs directory to scan,
        # and make_command(device) to build readsb's command (None: no readsb).
        self.sysfs = sysfs
        self.make_command = make_command
        self.dongle: RtlDevice | None = None
        self.dongle_state = "not scanned" if sysfs else "scanning off"
        self.rtl_devices: list[RtlDevice] = []
        self._last_scan: float | None = None
        self._restarts_at_claim = 0
        self.upstreams = [UpstreamState(base) for base in settings.upstreams]
        self.network_result: NetworkResult | None = None
        self._last_network_attempt: float | None = None
        self._messages: int | None = None
        self._messages_rose_at: float | None = None
        self._lock = threading.Lock()
        self._aircraft_body = b""
        self._health: dict = {}
        self.tick()

    # -- dongle -----------------------------------------------------------

    def _scan_dongle(self) -> None:
        if self.sysfs is None or self.make_command is None:
            return
        if self._last_scan is not None and time.monotonic() - self._last_scan < DONGLE_SCAN_S:
            return
        self._last_scan = time.monotonic()
        self.rtl_devices = scan_rtl(self.sysfs)
        device, device_arg, state = choose_dongle(self.rtl_devices, self.settings)
        if (device and device.name) != (self.dongle and self.dongle.name):
            log.info("dongle: %s", state)
            if self.readsb is not None:
                self._restarts_at_claim = self.readsb.restarts
        self.dongle, self.dongle_state = device, state
        if self.readsb is not None:
            self.readsb.set_command(self.make_command(device_arg))
        # The TV driver still bound and readsb exiting means auto-detach failed.
        if (
            device is not None
            and device.driver == KERNEL_TV_DRIVER
            and self.readsb is not None
            and self.readsb.restarts > self._restarts_at_claim
        ):
            self.dongle_state = f"blocked by {KERNEL_TV_DRIVER}"

    # -- local ------------------------------------------------------------

    def _local(self) -> tuple[dict | None, str]:
        """Returns (readsb payload, state). A payload is returned only when local is live."""
        s = self.settings
        self._scan_dongle()
        if s.receiver is None and self.dongle is None:
            return None, f"receiver invalid: {s.receiver_error}" if s.receiver_error else "no local receiver"
        if self.readsb is not None:
            self.readsb.supervise()
            if not self.readsb.running():
                return None, "readsb not running"
        try:
            data = json.loads((self.json_dir / "aircraft.json").read_text())
        except (OSError, ValueError):
            return None, "no readsb output yet"
        now = _number(data.get("now")) if isinstance(data, dict) else None
        if now is None or not isinstance(data.get("aircraft"), list):
            return None, "readsb output unreadable"
        if time.time() - now > LOCAL_FRESH_S:
            return None, "readsb output stale"

        # readsb's total message counter rises whenever any input delivers.
        messages = data.get("messages")
        if isinstance(messages, int) and messages != self._messages:
            if self._messages is not None and messages > self._messages:
                self._messages_rose_at = time.monotonic()
            self._messages = messages
        if self._messages_rose_at is None or time.monotonic() - self._messages_rose_at > RECEIVER_SILENT_S:
            return None, "receiver silent"
        return data, "receiver live"

    # -- network ----------------------------------------------------------

    def _network_due(self) -> bool:
        last = self._last_network_attempt
        return last is None or time.monotonic() - last >= NETWORK_INTERVAL_S

    def _refresh_network(self) -> None:
        self._last_network_attempt = time.monotonic()
        all_answered_empty = True
        for upstream in self.upstreams:
            if time.monotonic() < upstream.retry_at:
                all_answered_empty = False  # rate limited: not asked, so not known to be empty
                continue
            try:
                now, aircraft = self.fetch(upstream_url(upstream.base, self.settings.location, self.settings.radius_nm))
            except SourceError as exc:
                upstream.last_error = str(exc)
                if exc.retry_after_s is not None:
                    upstream.retry_at = time.monotonic() + exc.retry_after_s
                log.info("%s: %s", upstream.name, exc)
                all_answered_empty = False
                continue
            upstream.last_success, upstream.last_error, upstream.last_aircraft = time.time(), None, len(aircraft)
            if aircraft:
                self.network_result = NetworkResult(upstream.name, now, aircraft)
                return
        # A quiet sky only when every source answered empty. If any failed or was
        # skipped, keep the previous result, which ages out after NETWORK_MAX_AGE_S.
        if all_answered_empty:
            self.network_result = NetworkResult(None, time.time())

    def _network(self) -> tuple[NetworkResult | None, str]:
        s = self.settings
        if not s.network:
            return None, "network sources are turned off"
        if not s.upstreams:
            return None, "no network sources configured"
        if s.location is None:
            return None, "no receiver location; network sources need one"
        if self._network_due():
            self._refresh_network()
        result = self.network_result
        if result is None or time.time() - result.now > NETWORK_MAX_AGE_S:
            errors = "; ".join(f"{u.name}: {u.last_error}" for u in self.upstreams if u.last_error)
            return None, f"no network source answered ({errors})" if errors else "no network source answered"
        if result.source is None:
            return result, "every network source answered with no aircraft"
        return result, f"{result.source} answered"

    # -- tick and publish -------------------------------------------------

    def tick(self) -> None:
        local, local_state = self._local()
        if local is not None:
            selected, reason = "local", local_state
            now, aircraft, messages = local["now"], local["aircraft"], local.get("messages", 0)
        else:
            result, network_reason = self._network()
            reason = f"{local_state}; {network_reason}"
            messages = 0
            if result is not None and result.source is not None:
                selected, now, aircraft = result.source, result.now, result.aircraft
            else:
                selected, now, aircraft = "none", result.now if result else time.time(), []

        age = round(max(0.0, time.time() - now), 1)
        source = {"selected": selected, "reason": reason, "age_s": age}
        body = json.dumps({"now": now, "messages": messages, "aircraft": aircraft, "source": source}).encode()
        # A quiet sky that every source agrees on is healthy; no source at all is not.
        quiet_sky = selected == "none" and self.network_result is not None and self.network_result.source is None
        health = {
            "version": __version__,
            "ok": selected != "none" or quiet_sky,
            **source,
            "aircraft": len(aircraft),
            "local": {
                "receiver": self.settings.receiver.connector() if self.settings.receiver else None,
                "state": local_state,
                "readsb": {
                    "running": self.readsb.running() if self.readsb else False,
                    "restarts": self.readsb.restarts if self.readsb else 0,
                },
                "dongle": {
                    "state": self.dongle_state,
                    "claimed": self.dongle.name if self.dongle else None,
                    "rtl_devices": [
                        {"usb": d.name, "id": d.usb_id, "serial": d.serial, "driver": d.driver}
                        for d in self.rtl_devices
                    ],
                },
            },
            "network": {
                "enabled": self.settings.network,
                "radius_nm": self.settings.radius_nm,
                "upstreams": [
                    {
                        "source": u.name,
                        "last_success_age_s": round(time.time() - u.last_success, 1) if u.last_success else None,
                        "last_error": u.last_error,
                        "last_aircraft": u.last_aircraft,
                        "retry_in_s": round(max(0.0, u.retry_at - time.monotonic()), 1) or None,
                    }
                    for u in self.upstreams
                ],
            },
            "location_set": self.settings.location is not None,
            "notes": list(self.settings.notes),
        }
        with self._lock:
            self._aircraft_body, self._health = body, health

    def aircraft_body(self) -> bytes:
        with self._lock:
            return self._aircraft_body

    def health(self) -> dict:
        with self._lock:
            return self._health


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------


def make_handler(selector: Selector):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"retina-adsb-node/{__version__}"

        def _send(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self) -> None:
            # Routed on the path alone: tar1090-style clients append ?<time>.
            path = urlsplit(self.path).path
            if path == "/data/aircraft.json":
                self._send(200, selector.aircraft_body())
            elif path == "/health":
                health = selector.health()
                self._send(200 if health.get("ok") else 503, json.dumps(health).encode())
            else:
                self._send(404, b'{"error": "not found"}')

        do_HEAD = do_GET

        def log_message(self, format: str, *args) -> None:
            log.debug("%s %s", self.address_string(), format % args)

    return Handler


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--config", type=Path, default=Path("/config/config.yml"), help="merged retina-node config.yml")
    parser.add_argument("--listen", default="127.0.0.1:8079", help="HTTP host:port")
    parser.add_argument("--json-dir", type=Path, default=Path("/run/readsb"))
    parser.add_argument("--readsb", default="readsb", help="readsb binary")
    parser.add_argument("--beast-port", type=int, default=30005)
    parser.add_argument("--beast-bind", default="127.0.0.1")
    parser.add_argument(
        "--usb-sysfs", type=Path, default=Path("/sys/bus/usb/devices"), help="where to look for dongles"
    )
    parser.add_argument("--check-config", action="store_true", help="print the settings read from --config and exit")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    settings = load_settings(args.config)
    if args.check_config:
        print(
            json.dumps(
                {
                    "receiver": settings.receiver.connector() if settings.receiver else None,
                    "network": settings.network,
                    "upstreams": settings.upstreams,
                    "radius_nm": settings.radius_nm,
                    "location_set": settings.location is not None,
                    "device": settings.device,
                    "blah2_capture": settings.blah2_capture,
                    "blah2_uses_rtl": blah2_uses_rtl(settings.blah2_capture),
                    "notes": settings.notes,
                },
                indent=2,
            )
        )
        return 0
    for note in settings.notes:
        log.warning("config: %s", note)

    def make_command(device: str | None) -> list[str] | None:
        # readsb runs while there is something for it to read: a receiver, a dongle, or both.
        if settings.receiver is None and device is None:
            return None
        return readsb_command(settings, args.readsb, args.json_dir, args.beast_port, args.beast_bind, device)

    readsb = Readsb(None)
    selector = Selector(settings, args.json_dir, readsb, sysfs=args.usb_sysfs, make_command=make_command)

    host, _, port = args.listen.rpartition(":")
    server = ThreadingHTTPServer((host, int(port)), make_handler(selector))
    server.daemon_threads = True

    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(TICK_S):
            try:
                selector.tick()
            except Exception:
                log.exception("tick failed")

    threading.Thread(target=loop, name="selector", daemon=True).start()

    def shutdown(*_: object) -> None:
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    log.info("serving on http://%s:%s", host, port)
    server.serve_forever()
    readsb.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
