"""Settings: read the merged config.yml into Settings. Bad values become notes, never errors."""

from __future__ import annotations

import ipaddress
import logging
import math
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

log = logging.getLogger("retina-adsb-node")


DEFAULT_UPSTREAMS = ("https://opendata.adsb.fi/api", "https://adsb.retina.fm")
# What retina-node shipped as tar1090.adsb_upstreams. Nodes hold a saved copy of
# it that nobody chose, so it means "the defaults".
OLD_SHIPPED_UPSTREAMS = "https://adsb.retina.fm,https://api.adsb.lol"
DEFAULT_RADIUS_NM = 40.0
MAX_RADIUS_NM = 250.0

# readsb --net-connector input protocols. Output protocols would make readsb
# send data to the "receiver" instead of reading from it.
INPUT_PROTOCOLS = frozenset(
    {
        "beast_in",
        "raw_in",
        "sbs_in",
        "sbs_in_mlat",
        "sbs_in_prio",
        "sbs_in_jaero",
        "uat_in",
        "planefinder_in",
        "asterix_in",
    }
)


@dataclass(frozen=True)
class Receiver:
    """One readsb --net-connector: host,port,protocol[,failover-host,failover-port] plus readsb's flag tokens."""

    host: str
    port: int
    protocol: str
    failover: tuple[str, int] | None = None
    flags: tuple[str, ...] = ()  # "silent_fail" and "uuid=..." in the order given

    def connector(self) -> str:
        parts = [self.host, str(self.port), self.protocol]
        if self.failover:
            parts += [self.failover[0], str(self.failover[1])]
        return ",".join(parts + list(self.flags))

    def addresses(self) -> tuple[tuple[str, int], ...]:
        return ((self.host, self.port),) + ((self.failover,) if self.failover else ())


@dataclass(frozen=True)
class Settings:
    receivers: tuple[Receiver, ...] = ()
    receiver_error: str | None = None  # every entry was invalid; partly invalid lists only add notes
    network: bool = True
    upstreams: tuple[str, ...] = DEFAULT_UPSTREAMS
    radius_nm: float = DEFAULT_RADIUS_NM
    location: tuple[float, float] | None = None
    # adsb.device: None claims by the rule, "off" never claims, anything else is
    # the serial number of the one dongle to claim.
    device: str | None = None
    blah2_capture: str | None = None  # blah2's capture.device.type
    notes: tuple[str, ...] = ()


def _bad_text(value: str) -> bool:
    return not value or any(c.isspace() or not c.isprintable() or c in "\"';," for c in value)


def _port(value: str) -> int | None:
    return int(value) if value.isdigit() and 1 <= int(value) <= 65535 else None


def parse_receiver(value: str) -> tuple[Receiver | None, str | None]:
    """Parse one entry the way readsb's --net-connector reads it. Returns (receiver, None) or (None, error)."""
    flags, fields = [], []
    for token in (t.strip() for t in value.split(",")):
        # readsb accepts these two anywhere in the list.
        if token == "silent_fail" or token.startswith("uuid="):
            if token.startswith("uuid=") and _bad_text(token[5:]):
                return None, "uuid= needs a value without spaces, quotes or commas"
            flags.append(token)
        else:
            fields.append(token)
    if len(fields) not in (3, 5):
        return None, "must be host,port,protocol or host,port,protocol,failover-host,failover-port"
    host, port, protocol = fields[:3]
    if _bad_text(host):
        return None, "host is empty or contains spaces, quotes or control characters"
    if _port(port) is None:
        return None, "port must be a number from 1 to 65535"
    if protocol not in INPUT_PROTOCOLS:
        return None, f"protocol must be one of {', '.join(sorted(INPUT_PROTOCOLS))}"
    failover = None
    if len(fields) == 5:
        if _bad_text(fields[3]):
            return None, "failover host is empty or contains spaces, quotes or control characters"
        if _port(fields[4]) is None:
            return None, "failover port must be a number from 1 to 65535"
        failover = (fields[3], _port(fields[4]))
    return Receiver(host, _port(port), protocol, failover, tuple(flags)), None


def parse_receivers(value: object) -> tuple[tuple[Receiver, ...], tuple[str, ...]]:
    """Parse a receiver setting: one entry, or several separated by ';' as the old tar1090 image took them.

    Returns (receivers, errors). Invalid entries are left out and each gets an error; empty is ((), ()).
    """
    if value is None or value == "":
        return (), ()
    if not isinstance(value, str):
        return (), ("must be a string host,port,protocol",)
    entries = [e.strip() for e in value.split(";") if e.strip()]
    receivers, errors = [], []
    for number, entry in enumerate(entries, 1):
        receiver, error = parse_receiver(entry)
        if receiver is None:
            errors.append(f"entry {number}: {error}" if len(entries) > 1 else error)
        elif receiver not in receivers:
            receivers.append(receiver)
    return tuple(receivers), tuple(errors)


def _loopback(host: str, bind: str) -> bool:
    if host.lower() in ("localhost", "ip6-localhost", "ip6-loopback") or host == bind:
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def without_self_loops(settings: Settings, beast_port: int, beast_bind: str) -> Settings:
    """Drop receivers that would read our own Beast output back in. Only call while we serve Beast on that port."""
    kept, notes = [], list(settings.notes)
    for receiver in settings.receivers:
        if any(port == beast_port and _loopback(host, beast_bind) for host, port in receiver.addresses()):
            notes.append(f"receiver {receiver.connector()} ignored: it is this container's own Beast output")
        else:
            kept.append(receiver)
    if len(kept) == len(settings.receivers):
        return settings
    error = settings.receiver_error or (None if kept else "it is this container's own Beast output")
    return replace(settings, receivers=tuple(kept), receiver_error=error, notes=tuple(notes))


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
        saved = legacy.get("adsb_upstreams", DEFAULT_UPSTREAMS)
        values = {
            "receiver": legacy.get("adsb_source"),
            "network": legacy.get("adsblol_fallback", True),
            "upstreams": DEFAULT_UPSTREAMS if saved == OLD_SHIPPED_UPSTREAMS else saved,
            "radius": legacy.get("adsblol_radius", DEFAULT_RADIUS_NM),
            "device": None,
        }
        notes.append("no adsb: block; using the legacy tar1090: settings")

    receivers, receiver_errors = parse_receivers(values["receiver"])
    notes += [f"receiver ignored: {error}" for error in receiver_errors]
    receiver_error = "; ".join(receiver_errors) if receiver_errors and not receivers else None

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
        receivers=receivers,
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
