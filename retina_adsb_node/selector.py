"""Selection: feed every live source into the aircraft table and keep the payload and health report ready to serve."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .dongle import KERNEL_TV_DRIVER, RtlDevice, choose_dongle, scan_rtl
from .network import SourceError, fetch_v2, upstream_url
from .readsb import Readsb
from .settings import Settings, _number
from .table import LOCAL, POSITION_MAX_AGE_S, AircraftTable

log = logging.getLogger("retina-adsb-node")


LOCAL_FRESH_S = 5.0  # readsb rewrites aircraft.json every second

# No new messages for this long and the receiver counts as silent. Kept equal to
# blah2-api's match age: past it, a silent receiver's positions are useless.
RECEIVER_SILENT_S = 20.0
NETWORK_INTERVAL_S = 3.0
DONGLE_SCAN_S = 5.0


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


def in_background(job) -> None:
    threading.Thread(target=job, name="network", daemon=True).start()


class Selector:
    """Merges the live sources each tick and publishes the result. tick() runs on one background thread.

    The network is refreshed through run_network: in_background in production, so
    a slow or missing network never holds up the local receivers. The default
    runs it inline, which keeps tests deterministic.
    """

    def __init__(
        self,
        settings: Settings,
        json_dir: Path,
        readsb: Readsb | None = None,
        fetch=fetch_v2,
        sysfs: Path | None = None,
        make_command=None,
        beast_out: str | None = None,
        run_network=lambda job: job(),
    ):
        self.settings = settings
        self.beast_out = beast_out  # host:port readsb serves Beast on, None when off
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
        self.table = AircraftTable()
        self.run_network = run_network
        self._network_running = False
        self.network_result: NetworkResult | None = None
        self._merged_result: NetworkResult | None = None  # the last one put in the table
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
        if not s.receivers and self.dongle is None:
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
        # skipped, keep the previous result, which ages out after POSITION_MAX_AGE_S.
        if all_answered_empty:
            self.network_result = NetworkResult(None, time.time())

    def _network_job(self) -> None:
        try:
            self._refresh_network()
        except Exception:
            log.exception("network refresh failed")
        finally:
            self._network_running = False

    def _network(self) -> tuple[NetworkResult | None, str]:
        s = self.settings
        if not s.network:
            return None, "network sources are turned off"
        if not s.upstreams:
            return None, "no network sources configured"
        if s.location is None:
            return None, "no receiver location; network sources need one"
        if not self._network_running and self._network_due():
            self._network_running = True
            self.run_network(self._network_job)
        result = self.network_result
        if result is None or time.time() - result.now > POSITION_MAX_AGE_S:
            errors = "; ".join(f"{u.name}: {u.last_error}" for u in self.upstreams if u.last_error)
            return None, f"no network source answered ({errors})" if errors else "no network source answered"
        if result.source is None:
            return result, "every network source answered with no aircraft"
        return result, f"{result.source} answered"

    # -- tick and publish -------------------------------------------------

    def tick(self) -> None:
        local, local_state = self._local()
        result, network_reason = self._network()
        wall = time.time()
        live_nows = []
        if local is not None:
            self.table.update(LOCAL, local["now"], local["aircraft"], wall)
            live_nows.append(min(local["now"], wall))
        if result is not None:
            if result is not self._merged_result and result.source is not None:
                self.table.update(result.source, result.now, result.aircraft, wall)
            self._merged_result = result
            live_nows.append(min(result.now, wall))
        self.table.prune(wall)

        counts = self.table.counts()
        if local is not None:
            counts.setdefault(LOCAL, 0)
        names = [n for n in dict.fromkeys([LOCAL, *(u.name for u in self.upstreams)]) if n in counts]
        selected = "+".join(names) or "none"
        now, aircraft = self.table.snapshot(max(live_nows, default=0.0))
        if not live_nows and not aircraft:
            now = wall
        messages = local.get("messages", 0) if local is not None else 0
        reason = f"{local_state}; {network_reason}"

        source = {
            "selected": selected,
            "counts": {n: counts[n] for n in names},
            "reason": reason,
            "age_s": round(max(0.0, time.time() - now), 1),
        }
        body = json.dumps({"now": now, "messages": messages, "aircraft": aircraft, "source": source}).encode()
        health = {
            "version": __version__,
            # An empty sky is healthy when the network agrees it is empty; having no source at all is not.
            "ok": selected != "none" or result is not None,
            **source,
            "aircraft": len(aircraft),
            "local": {
                "receivers": [r.connector() for r in self.settings.receivers],
                "beast_out": self.beast_out,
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
