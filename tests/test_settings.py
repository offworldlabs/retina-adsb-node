"""Reading config.yml: never raise, never coerce a wrong type into a wrong value."""

import pytest

from retina_adsb_node.settings import (
    DEFAULT_RADIUS_NM,
    DEFAULT_UPSTREAMS,
    MAX_RADIUS_NM,
    Receiver,
    load_settings,
    parse_receivers,
    settings_from_config,
)

SITED = {"location": {"rx": {"latitude": 51.5, "longitude": -0.1, "altitude": 30}}}


def test_empty_adsb_block_gives_defaults():
    s = settings_from_config({**SITED, "adsb": {}})
    assert s.receivers == ()
    assert s.network is True
    assert s.upstreams == DEFAULT_UPSTREAMS
    assert s.radius_nm == DEFAULT_RADIUS_NM
    assert s.location == (51.5, -0.1)
    assert s.notes == ()


def test_adsb_block_values_are_used():
    s = settings_from_config(
        {
            **SITED,
            "adsb": {
                "receiver": "192.168.1.50,30005,beast_in",
                "network": False,
                "upstreams": ["https://a.example/", "https://b.example"],
                "radius_nm": 80,
            },
        }
    )
    assert s.receivers == (Receiver("192.168.1.50", 30005, "beast_in"),)
    assert s.network is False
    assert s.upstreams == ("https://a.example", "https://b.example")
    assert s.radius_nm == 80


def test_without_an_adsb_block_the_legacy_tar1090_settings_are_read():
    s = settings_from_config(
        {
            **SITED,
            "tar1090": {
                "adsb_source": "10.0.0.2,30005,beast_in",
                "adsblol_fallback": True,
                "adsblol_radius": 120,
                "adsb_upstreams": "https://adsb.retina.fm,https://api.adsb.lol",
            },
        }
    )
    assert s.receivers == (Receiver("10.0.0.2", 30005, "beast_in"),)
    assert s.radius_nm == 120
    # The old shipped list is a saved default, not a choice, so it becomes today's.
    assert s.upstreams == DEFAULT_UPSTREAMS
    assert any("legacy" in n for n in s.notes)


def test_a_legacy_upstream_list_someone_chose_is_kept():
    s = settings_from_config({"tar1090": {"adsb_upstreams": "https://api.adsb.lol"}})
    assert s.upstreams == ("https://api.adsb.lol",)


def test_the_adsb_block_wins_over_legacy_settings():
    s = settings_from_config({"adsb": {}, "tar1090": {"adsb_source": "10.0.0.2,30005,beast_in"}})
    assert s.receivers == ()


@pytest.mark.parametrize(
    "value",
    [
        "host,30005",
        "host,30005,beast_in,extra",
        "host,0,beast_in",
        "host,70000,beast_in",
        "host,port,beast_in",
        "host,30005,beast_out",
        ",30005,beast_in",
        "bad host,30005,beast_in",
        "host\nSKIP=true,30005,beast_in",
        'ho"st,30005,beast_in',
        30005,
    ],
)
def test_bad_receivers_are_rejected(value):
    receivers, errors = parse_receivers(value)
    assert receivers == ()
    assert errors


def test_empty_receiver_is_not_an_error():
    assert parse_receivers("") == ((), ())
    assert parse_receivers(None) == ((), ())


def test_a_bad_receiver_becomes_a_note_not_a_crash():
    s = settings_from_config({"adsb": {"receiver": "nonsense"}})
    assert s.receivers == ()
    assert s.receiver_error
    assert any("receiver ignored" in n for n in s.notes)


@pytest.mark.parametrize(
    "rx",
    [
        {"latitude": "51.5", "longitude": "-0.1"},
        {"latitude": "", "longitude": ""},
        {"latitude": True, "longitude": -0.1},
        {"latitude": None, "longitude": -0.1},
        {"latitude": 91, "longitude": -0.1},
        {"latitude": 51.5, "longitude": float("nan")},
        "here",
    ],
)
def test_a_location_must_be_two_real_numbers(rx):
    assert settings_from_config({"location": {"rx": rx}, "adsb": {}}).location is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("40", DEFAULT_RADIUS_NM), (0, DEFAULT_RADIUS_NM), (None, DEFAULT_RADIUS_NM), (400, MAX_RADIUS_NM), (12.5, 12.5)],
)
def test_radius(value, expected):
    assert settings_from_config({"adsb": {"radius_nm": value}}).radius_nm == expected


def test_network_flag_must_be_a_real_boolean():
    # bool("false") is True: a string is refused, not coerced.
    s = settings_from_config({"adsb": {"network": "false"}})
    assert s.network is True
    assert any("network" in n for n in s.notes)


def test_non_http_upstreams_are_dropped():
    s = settings_from_config({"adsb": {"upstreams": ["ftp://x", "https://ok.example", " ", 5]}})
    assert s.upstreams == ("https://ok.example",)
    assert any("ftp://x" in n for n in s.notes)


@pytest.mark.parametrize(
    "config", [None, "x", [], {"adsb": None}, {"tar1090": None}, {"location": "x"}, {"location": {"rx": None}}]
)
def test_malformed_config_never_raises(config):
    settings_from_config(config)


def test_unreadable_config_file_gives_defaults_and_a_note(tmp_path):
    s = load_settings(tmp_path / "missing.yml")
    assert s.receivers == ()
    assert s.notes


def test_config_file_is_read(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("adsb:\n  receiver: 127.0.0.1,30005,beast_in\n")
    assert load_settings(path).receivers == (Receiver("127.0.0.1", 30005, "beast_in"),)
