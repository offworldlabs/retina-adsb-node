"""The USB dongle: finding it in sysfs, the claim rule, and switching readsb when it comes and goes."""

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from retina_adsb_node import selector as selector_module
from retina_adsb_node.dongle import KERNEL_TV_DRIVER, RtlDevice, choose_dongle, scan_rtl
from retina_adsb_node.readsb import Readsb, readsb_command
from retina_adsb_node.selector import Selector
from retina_adsb_node.settings import Receiver, Settings, blah2_uses_rtl, settings_from_config

RECEIVER = Receiver("192.168.1.50", 30005, "beast_in")


def plug(sysfs: Path, name: str, vendor="0bda", product="2838", serial="00000001", driver: str | None = None):
    """Add a USB device to a fake /sys/bus/usb/devices. As in real sysfs, its interfaces are subdirectories."""
    device = sysfs / name
    device.mkdir(parents=True)
    (device / "idVendor").write_text(vendor + "\n")
    (device / "idProduct").write_text(product + "\n")
    if serial is not None:
        (device / "serial").write_text(serial + "\n")
    interface = device / f"{name}:1.0"
    interface.mkdir()
    if driver:
        target = sysfs.parent / "drivers" / driver
        target.mkdir(parents=True, exist_ok=True)
        os.symlink(target, interface / "driver")


def unplug(sysfs: Path, name: str):
    shutil.rmtree(sysfs / name)


@pytest.fixture
def sysfs(tmp_path):
    root = tmp_path / "sys" / "devices"
    root.mkdir(parents=True)
    plug(root, "usb1", vendor="1d6b", product="0002", serial=None)  # a root hub
    plug(root, "3-1", vendor="1df7", product="3020")  # the SDRplay RSPduo
    return root


class FakeReadsb:
    def __init__(self):
        self.command = None
        self.commands = []
        self.restarts = 0

    def set_command(self, command):
        if command != self.command:
            self.command = command
            self.commands.append(command)

    def supervise(self):
        pass

    def running(self):
        return self.command is not None


def make_command(settings):
    def build(device):
        if not settings.receivers and device is None:
            return None
        return readsb_command(settings, "readsb", Path("/run/readsb"), 30005, "127.0.0.1", device)

    return build


def dongle_selector(tmp_path, sysfs, settings, monkeypatch):
    monkeypatch.setattr(selector_module, "DONGLE_SCAN_S", 0)
    readsb = FakeReadsb()
    json_dir = tmp_path / "json"
    json_dir.mkdir()
    s = Selector(settings, json_dir, readsb, sysfs=sysfs, make_command=make_command(settings))
    return s, readsb, json_dir


# -- scanning ---------------------------------------------------------------


def test_scan_finds_only_rtl_dongles(sysfs):
    plug(sysfs, "1-2", product="2832", serial="ABC", driver=KERNEL_TV_DRIVER)
    plug(sysfs, "1-3", serial=None)
    assert scan_rtl(sysfs) == [
        RtlDevice("1-2", "0bda:2832", "ABC", KERNEL_TV_DRIVER),
        RtlDevice("1-3", "0bda:2838", None, None),
    ]


def test_scan_of_a_missing_sysfs_finds_nothing(tmp_path):
    assert scan_rtl(tmp_path / "absent") == []


# -- the claim rule ---------------------------------------------------------

ONE = [RtlDevice("1-2", "0bda:2838", "00000001", None)]
TWO = ONE + [RtlDevice("1-3", "0bda:2838", "00000002", None)]


def test_no_rtl_device_claims_nothing():
    assert choose_dongle([], Settings()) == (None, None, "no RTL device")


def test_exactly_one_rtl_device_is_claimed_as_index_0():
    device, arg, state = choose_dongle(ONE, Settings(blah2_capture="RspDuo"))
    assert (device, arg, state) == (ONE[0], "0", "claimed 1-2")


def test_two_rtl_devices_are_ambiguous():
    device, arg, state = choose_dongle(TWO, Settings())
    assert device is None and arg is None
    assert state.startswith("ambiguous")


@pytest.mark.parametrize("capture", ["Kraken", "kraken", "RtlSdr"])
def test_blah2_on_an_rtl_radio_blocks_the_claim(capture):
    device, _, state = choose_dongle(ONE, Settings(blah2_capture=capture))
    assert device is None
    assert "blah2 uses an RTL radio" in state


@pytest.mark.parametrize(("capture", "rtl"), [("Kraken", True), ("RspDuo", False), ("HackRF", False), (None, False)])
def test_blah2_uses_rtl(capture, rtl):
    assert blah2_uses_rtl(capture) is rtl


def test_device_off_never_claims():
    device, _, state = choose_dongle(ONE, Settings(device="off"))
    assert device is None
    assert "off" in state


def test_device_serial_claims_that_dongle_even_among_several():
    device, arg, _ = choose_dongle(TWO, Settings(device="00000002", blah2_capture="Kraken"))
    assert device == TWO[1]
    assert arg == "00000002"


def test_device_serial_not_attached_claims_nothing():
    device, _, state = choose_dongle(ONE, Settings(device="XYZ"))
    assert device is None
    assert "not attached" in state


# -- settings and the readsb command ----------------------------------------


def test_settings_read_the_device_and_blah2s_capture_type():
    settings = settings_from_config({"adsb": {"device": "off"}, "capture": {"device": {"type": "RspDuo"}}})
    assert settings.device == "off"
    assert settings.blah2_capture == "RspDuo"


@pytest.mark.parametrize("value", ["", "auto", None])
def test_device_unset_means_the_rule(value):
    assert settings_from_config({"adsb": {"device": value}}).device is None


def test_a_bad_device_value_is_a_note():
    settings = settings_from_config({"adsb": {"device": "a b"}})
    assert settings.device is None
    assert any("device" in note for note in settings.notes)


def test_readsb_opens_the_claimed_dongle_and_no_other():
    with_dongle = readsb_command(Settings(), "readsb", Path("/run/readsb"), 30005, "127.0.0.1", "0")
    assert with_dongle[-2:] == ["--device-type=rtlsdr", "--device=0"]
    without = readsb_command(Settings(receivers=(RECEIVER,)), "readsb", Path("/run/readsb"), 30005, "127.0.0.1")
    assert "--device-type=none" in without
    assert not any(arg.startswith("--device=") for arg in without)


# -- the selector -----------------------------------------------------------


def write_readsb(json_dir: Path, messages: int):
    payload = {"now": time.time(), "messages": messages, "aircraft": [{"hex": "a1b2c3", "lat": 51.5, "lon": -0.1}]}
    (json_dir / "aircraft.json").write_text(json.dumps(payload))


def test_plugging_in_the_dongle_restarts_readsb_with_it_and_unplugging_without(tmp_path, sysfs, monkeypatch):
    settings = Settings(receivers=(RECEIVER,), upstreams=())
    s, readsb, _ = dongle_selector(tmp_path, sysfs, settings, monkeypatch)
    assert "--device-type=none" in readsb.command
    assert s.health()["local"]["dongle"]["state"] == "no RTL device"

    plug(sysfs, "1-2")
    s.tick()
    assert readsb.command[-2:] == ["--device-type=rtlsdr", "--device=0"]
    assert "--net-connector=192.168.1.50,30005,beast_in" in readsb.command  # both inputs, one readsb
    assert s.health()["local"]["dongle"]["claimed"] == "1-2"

    unplug(sysfs, "1-2")
    s.tick()
    assert "--device-type=none" in readsb.command
    assert "--net-connector=192.168.1.50,30005,beast_in" in readsb.command
    assert len(readsb.commands) == 3


def test_a_node_with_only_a_dongle_runs_readsb_only_while_it_is_attached(tmp_path, sysfs, monkeypatch):
    settings = Settings(upstreams=())
    s, readsb, json_dir = dongle_selector(tmp_path, sysfs, settings, monkeypatch)
    assert readsb.command is None
    assert s.health()["local"]["state"] == "no local receiver"

    plug(sysfs, "1-2")
    write_readsb(json_dir, 100)
    s.tick()
    write_readsb(json_dir, 150)
    s.tick()
    assert readsb.command is not None
    assert s.health()["selected"] == "local"

    unplug(sysfs, "1-2")
    s.tick()
    assert readsb.command is None
    assert s.health()["selected"] != "local"


def test_a_second_rtl_device_releases_the_dongle(tmp_path, sysfs, monkeypatch):
    plug(sysfs, "1-2")
    s, readsb, _ = dongle_selector(tmp_path, sysfs, Settings(upstreams=()), monkeypatch)
    assert s.dongle is not None
    plug(sysfs, "1-3", serial="00000002")
    s.tick()
    assert s.dongle is None
    assert readsb.command is None
    assert s.health()["local"]["dongle"]["state"].startswith("ambiguous")


def test_the_tv_driver_holding_the_dongle_while_readsb_fails_is_reported(tmp_path, sysfs, monkeypatch):
    plug(sysfs, "1-2", driver=KERNEL_TV_DRIVER)
    s, readsb, _ = dongle_selector(tmp_path, sysfs, Settings(upstreams=()), monkeypatch)
    assert s.health()["local"]["dongle"]["state"] == "claimed 1-2"
    readsb.restarts += 1  # readsb could not open the device and exited
    s.tick()
    assert s.health()["local"]["dongle"]["state"] == f"blocked by {KERNEL_TV_DRIVER}"


def test_scanning_is_throttled(tmp_path, sysfs, monkeypatch):
    s, readsb, _ = dongle_selector(tmp_path, sysfs, Settings(upstreams=()), monkeypatch)
    monkeypatch.setattr(selector_module, "DONGLE_SCAN_S", 60)
    plug(sysfs, "1-2")
    s.tick()
    assert s.dongle is None  # not rescanned yet


# -- readsb switching commands ----------------------------------------------


def test_a_new_command_replaces_the_process_without_counting_a_restart():
    readsb = Readsb(["sleep", "30"])
    readsb.supervise()
    first = readsb.process
    readsb.set_command(["sleep", "31"])
    assert first.poll() is not None  # the old process was stopped
    readsb.supervise()
    assert readsb.running()
    assert readsb.restarts == 0
    readsb.set_command(None)
    readsb.supervise()
    assert not readsb.running()
