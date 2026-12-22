"""Settings: read the merged config.yml into Settings. Bad values become notes, never errors."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

import yaml

log = logging.getLogger("retina-adsb-node")


DEFAULT_UPSTREAMS = ("https://adsb.retina.fm", "https://api.adsb.lol")
DEFAULT_RADIUS_NM = 40.0
MAX_RADIUS_NM = 250.0

# readsb --net-connector input protocols. Output protocols would make readsb
# send data to the "receiver" instead of reading from it.
INPUT_PROTOCOLS = frozenset({"beast_in", "raw_in", "sbs_in", "sbs_in_jaero", "uat_in", "planefinder_in", "asterix_in"})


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
