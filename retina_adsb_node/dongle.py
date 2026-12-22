"""The USB dongle: find RTL2832U devices in sysfs and apply the claim rule (docs/DESIGN.md, section 1)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .settings import Settings, blah2_uses_rtl

# USB ids of RTL2832U dongles, the fleet-standard ADS-B receiver.
RTL_USB_IDS = frozenset({("0bda", "2832"), ("0bda", "2838")})

# The kernel's TV-tuner driver binds these dongles; librtlsdr detaches it.
KERNEL_TV_DRIVER = "dvb_usb_rtl28xxu"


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
