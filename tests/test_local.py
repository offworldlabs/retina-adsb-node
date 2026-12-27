"""Local receivers: readsb output is used while it is fresh and an input is delivering."""

import json
import time
from pathlib import Path

from conftest import AIRCRAFT, v2

from retina_adsb_node import selector as selector_module
from retina_adsb_node.readsb import loggable, readsb_command
from retina_adsb_node.selector import Selector, in_background
from retina_adsb_node.settings import Receiver, Settings
from retina_adsb_node.table import POSITION_MAX_AGE_S

RECEIVER = Receiver("192.168.1.50", 30005, "beast_in")


def write_readsb(json_dir: Path, messages: int, age_s: float = 0.0, aircraft=AIRCRAFT):
    payload = {"now": time.time() - age_s, "messages": messages, "aircraft": aircraft}
    (json_dir / "aircraft.json").write_text(json.dumps(payload))


def local_selector(tmp_path, upstream=None, **overrides):
    upstreams = (upstream.base("net"),) if upstream else ()
    settings = Settings(receivers=(RECEIVER,), upstreams=upstreams, location=(51.5, -0.1), **overrides)
    return Selector(settings, tmp_path)


def test_a_live_receiver_and_the_network_are_both_served(tmp_path, upstream):
    far = {**AIRCRAFT[0], "hex": "ffffff"}
    upstream.behaviours["net"] = ("json", v2([far]))
    write_readsb(tmp_path, messages=100)
    s = local_selector(tmp_path, upstream)
    write_readsb(tmp_path, messages=150)
    s.tick()
    payload = json.loads(s.aircraft_body())
    network = s.upstreams[0].name
    assert {a["hex"]: a["src"] for a in payload["aircraft"]} == {"a1b2c3": "local", "ffffff": network}
    assert payload["source"]["selected"] == f"local+{network}"
    assert payload["source"]["counts"] == {"local": 1, network: 1}
    assert payload["messages"] == 150


def test_stale_readsb_output_adds_nothing(tmp_path, upstream):
    upstream.behaviours["net"] = ("json", v2([{**AIRCRAFT[0], "hex": "ffffff"}]))
    write_readsb(tmp_path, messages=100)
    s = local_selector(tmp_path, upstream)
    write_readsb(tmp_path, messages=150, age_s=8)
    s.tick()
    health = s.health()
    assert "local" not in health["counts"]
    assert health["local"]["state"] == "readsb output stale"
    assert health["aircraft"] == 1


def test_a_silent_receiver_stops_updating_the_table(tmp_path, monkeypatch):
    monkeypatch.setattr(selector_module, "RECEIVER_SILENT_S", 0.2)
    write_readsb(tmp_path, messages=100)
    s = local_selector(tmp_path)
    write_readsb(tmp_path, messages=150)
    s.tick()
    assert s.health()["counts"] == {"local": 1}
    time.sleep(0.3)
    write_readsb(tmp_path, messages=150, aircraft=[{**AIRCRAFT[0], "hex": "ffffff"}])  # fresh file, no new messages
    s.tick()
    assert s.health()["local"]["state"] == "receiver silent"
    assert [a["hex"] for a in json.loads(s.aircraft_body())["aircraft"]] == ["a1b2c3"]  # kept until 20 s old


def test_a_live_receiver_with_an_empty_sky_is_healthy(tmp_path):
    write_readsb(tmp_path, messages=100, aircraft=[])
    s = local_selector(tmp_path)
    write_readsb(tmp_path, messages=150, aircraft=[])
    s.tick()
    assert s.health()["selected"] == "local"
    assert s.health()["ok"] is True


def test_a_hanging_network_does_not_hold_up_local(tmp_path, upstream):
    upstream.behaviours["net"] = ("hang", 1.0)
    write_readsb(tmp_path, messages=100)
    settings = Settings(receivers=(RECEIVER,), upstreams=(upstream.base("net"),), location=(51.5, -0.1))
    started = time.monotonic()
    s = Selector(settings, tmp_path, run_network=in_background)
    for messages in range(150, 155):
        write_readsb(tmp_path, messages=messages)
        s.tick()
    assert time.monotonic() - started < 0.5
    assert s.health()["counts"] == {"local": 1}
    assert upstream.hits["net"] == 1  # one request at a time, however many ticks


def test_no_readsb_output_yet(tmp_path):
    s = local_selector(tmp_path)
    assert s.health()["local"]["state"] == "no readsb output yet"


def test_no_receiver_configured(tmp_path):
    s = Selector(Settings(upstreams=()), tmp_path)
    assert s.health()["local"]["state"] == "no local receiver"


def test_an_invalid_receiver_is_reported(tmp_path):
    s = Selector(Settings(receiver_error="port must be a number from 1 to 65535", upstreams=()), tmp_path)
    assert s.health()["local"]["state"].startswith("receiver invalid")


def test_readsb_command():
    settings = Settings(receivers=(RECEIVER,), location=(51.5, -0.1))
    command = readsb_command(settings, "readsb", Path("/run/readsb"), 30005, "127.0.0.1")
    assert command[0] == "readsb"
    assert "--net" in command
    assert "--net-connector=192.168.1.50,30005,beast_in" in command
    assert "--write-json=/run/readsb" in command
    assert "--net-bo-port=30005" in command
    assert "--net-bind-address=127.0.0.1" in command
    assert "--lat=51.5" in command
    assert "--lon=-0.1" in command


def test_the_logged_command_leaves_out_the_location():
    settings = Settings(receivers=(RECEIVER,), location=(51.5, -0.1))
    logged = loggable(readsb_command(settings, "readsb", Path("/run/readsb"), 30005, "127.0.0.1"))
    assert "51.5" not in logged
    assert "-0.1" not in logged
    assert "--lat=..." in logged
    assert "--net-connector=192.168.1.50,30005,beast_in" in logged


def test_silence_matches_blah2_apis_match_age():
    assert selector_module.RECEIVER_SILENT_S <= POSITION_MAX_AGE_S
