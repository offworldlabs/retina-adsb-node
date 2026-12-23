"""Receiver strings in every form the old tar1090 image took, and the Beast port on the node."""

import socket
from pathlib import Path

import pytest

from retina_adsb_node.__main__ import plan_beast, port_free
from retina_adsb_node.readsb import readsb_command
from retina_adsb_node.selector import Selector
from retina_adsb_node.settings import Receiver, Settings, parse_receivers, settings_from_config, without_self_loops

LAN = Receiver("192.168.1.50", 30005, "beast_in")


def connectors(command: list[str]) -> list[str]:
    return [a.split("=", 1)[1] for a in command if a.startswith("--net-connector=")]


# -- lists ------------------------------------------------------------------


def test_a_semicolon_list_gives_one_connector_per_entry():
    s = settings_from_config({"adsb": {"receiver": "192.168.1.50,30005,beast_in; 10.0.0.9,30003,sbs_in"}})
    assert s.receivers == (LAN, Receiver("10.0.0.9", 30003, "sbs_in"))
    command = readsb_command(s, "readsb", Path("/run/readsb"), 30005, "127.0.0.1")
    assert connectors(command) == ["192.168.1.50,30005,beast_in", "10.0.0.9,30003,sbs_in"]


def test_the_legacy_setting_takes_a_list_too():
    s = settings_from_config({"tar1090": {"adsb_source": "a,30005,beast_in;b,30005,beast_in"}})
    assert [r.host for r in s.receivers] == ["a", "b"]


def test_empty_entries_and_repeats_are_dropped():
    receivers, errors = parse_receivers(";192.168.1.50,30005,beast_in;;192.168.1.50,30005,beast_in;")
    assert receivers == (LAN,)
    assert errors == ()


def test_one_bad_entry_does_not_lose_the_good_ones():
    s = settings_from_config({"adsb": {"receiver": "192.168.1.50,30005,beast_in;nonsense"}})
    assert s.receivers == (LAN,)
    assert s.receiver_error is None
    assert any("entry 2" in n for n in s.notes)


def test_all_bad_entries_is_a_receiver_error():
    s = settings_from_config({"adsb": {"receiver": "nonsense;also,bad"}})
    assert s.receivers == ()
    assert "entry 1" in s.receiver_error and "entry 2" in s.receiver_error


# -- readsb's longer forms --------------------------------------------------


def test_the_failover_form_is_kept_whole():
    (r,), errors = parse_receivers("192.168.1.50,30005,beast_in,192.168.1.51,30006")
    assert errors == ()
    assert r.failover == ("192.168.1.51", 30006)
    assert r.connector() == "192.168.1.50,30005,beast_in,192.168.1.51,30006"


def test_silent_fail_and_uuid_are_accepted_anywhere():
    (r,), errors = parse_receivers("silent_fail,192.168.1.50,30005,uuid=0a1b-2c,beast_in")
    assert errors == ()
    assert (r.host, r.port, r.protocol) == ("192.168.1.50", 30005, "beast_in")
    assert r.connector() == "192.168.1.50,30005,beast_in,silent_fail,uuid=0a1b-2c"


@pytest.mark.parametrize("protocol", ["sbs_in_mlat", "sbs_in_prio"])
def test_readsbs_other_sbs_inputs_are_accepted(protocol):
    (r,), _ = parse_receivers(f"192.168.1.50,30003,{protocol}")
    assert r.protocol == protocol


@pytest.mark.parametrize(
    "value",
    [
        "host,30005,beast_in,backup",
        "host,30005,beast_in,backup,0",
        "host,30005,beast_in,backup,port",
        "host,30005,beast_in,,30006",
        "host,30005,beast_in,backup,30006,extra",
        "host,30005,beast_in,uuid=",
        "host,30005,beast_in,uuid=a b",
        "host,30005,gpsd_in",
    ],
)
def test_bad_long_forms_are_rejected(value):
    receivers, errors = parse_receivers(value)
    assert receivers == ()
    assert errors


# -- the Beast port, our own output -----------------------------------------


@pytest.mark.parametrize(
    "receiver",
    [
        "127.0.0.1,30005,beast_in",
        "127.0.1.1,30005,beast_in",
        "localhost,30005,beast_in",
        "LOCALHOST,30005,beast_in",
        "::1,30005,beast_in",
        "[::1],30005,beast_in",
        "0.0.0.0,30005,beast_in",
        "192.168.1.50,30005,beast_in,127.0.0.1,30005",
    ],
)
def test_a_receiver_on_our_own_beast_output_is_dropped(receiver):
    s = without_self_loops(settings_from_config({"adsb": {"receiver": receiver}}), 30005, "127.0.0.1")
    assert s.receivers == ()
    assert "own Beast output" in s.receiver_error
    assert any("own Beast output" in n for n in s.notes)


@pytest.mark.parametrize("receiver", ["127.0.0.1,30004,beast_in", "192.168.1.50,30005,beast_in"])
def test_other_ports_and_hosts_are_kept(receiver):
    before = settings_from_config({"adsb": {"receiver": receiver}})
    assert without_self_loops(before, 30005, "127.0.0.1") is before


def test_a_specific_bind_address_counts_as_our_own():
    s = settings_from_config({"adsb": {"receiver": "192.168.1.9,30005,beast_in;192.168.1.50,30005,beast_in"}})
    s = without_self_loops(s, 30005, "192.168.1.9")
    assert s.receivers == (LAN,)
    assert s.receiver_error is None


def test_without_beast_output_readsb_binds_nothing():
    command = readsb_command(Settings(receivers=(LAN,)), "readsb", Path("/run/readsb"), None, "127.0.0.1")
    assert not any(a.startswith(("--net-bo-port", "--net-bind-address")) for a in command)
    assert connectors(command) == [LAN.connector()]


@pytest.fixture
def held_port():
    """A port on 127.0.0.1 that another program is listening on."""
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        yield other.getsockname()[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_port_free(held_port):
    assert not port_free("127.0.0.1", held_port)
    assert port_free("127.0.0.1", free_port())


def test_a_free_port_is_served_and_loops_are_dropped():
    port = free_port()
    s = settings_from_config({"adsb": {"receiver": f"127.0.0.1,{port},beast_in;192.168.1.50,30005,beast_in"}})
    s, beast_port, beast_out = plan_beast(s, "127.0.0.1", port)
    assert (beast_port, beast_out) == (port, f"127.0.0.1:{port}")
    assert s.receivers == (LAN,)


def test_a_held_port_turns_beast_off_and_its_owner_is_a_receiver(held_port):
    s = settings_from_config({"adsb": {"receiver": f"127.0.0.1,{held_port},beast_in"}})
    s, beast_port, beast_out = plan_beast(s, "127.0.0.1", held_port)
    assert (beast_port, beast_out) == (None, None)
    assert s.receivers == (Receiver("127.0.0.1", held_port, "beast_in"),)
    assert any("Beast output off" in n for n in s.notes)


def test_health_lists_receivers_and_beast_output(tmp_path):
    settings = Settings(receivers=(LAN, Receiver("10.0.0.9", 30003, "sbs_in")), upstreams=())
    s = Selector(settings, tmp_path, beast_out="127.0.0.1:30005")
    local = s.health()["local"]
    assert local["receivers"] == ["192.168.1.50,30005,beast_in", "10.0.0.9,30003,sbs_in"]
    assert local["beast_out"] == "127.0.0.1:30005"
