"""The aircraft table: which source wins per aircraft, and every position keeping its true time."""

import pytest

from retina_adsb_node.table import LOCAL, LOCAL_MARGIN_S, POSITION_MAX_AGE_S, AircraftTable

NOW = 1_800_000_000.0
NET = "opendata.adsb.fi"
NET2 = "adsb.retina.fm"


def ac(seen_pos, hex_="a1b2c3", **fields):
    return {"hex": hex_, "lat": 51.5, "lon": -0.1, "gs": 400.0, "track": 90.0, "seen_pos": seen_pos, **fields}


def table(*updates):
    t = AircraftTable()
    for source, now, *aircraft in updates:
        t.update(source, now, aircraft, wall=max(NOW, now))
    return t


def winner(t):
    (entry,) = t.entries.values()
    return entry.source


def test_every_source_contributes_the_aircraft_only_it_has():
    t = table((LOCAL, NOW, ac(0.5, "aaaaaa")), (NET, NOW, ac(2, "bbbbbb")))
    assert t.counts() == {LOCAL: 1, NET: 1}


def test_local_wins_when_both_have_an_aircraft():
    assert winner(table((LOCAL, NOW, ac(0.5)), (NET, NOW, ac(2)))) == LOCAL
    assert winner(table((NET, NOW, ac(2)), (LOCAL, NOW, ac(0.5)))) == LOCAL


@pytest.mark.parametrize("local_first", [True, False])
def test_local_holds_inside_the_margin_and_loses_outside_it(local_first):
    for behind, expected in ((LOCAL_MARGIN_S - 0.1, LOCAL), (LOCAL_MARGIN_S + 0.1, NET)):
        updates = [(LOCAL, NOW, ac(1 + behind)), (NET, NOW, ac(1))]
        assert winner(table(*(updates if local_first else reversed(updates)))) == expected


def test_an_entry_blah2_api_can_match_beats_a_fresher_one_it_cannot():
    for unusable in ({"gs": None}, {"track": None}, {"gs": 0}):
        assert winner(table((LOCAL, NOW, ac(0.1, **unusable)), (NET, NOW, ac(8)))) == NET
        assert winner(table((NET, NOW, ac(8)), (LOCAL, NOW, ac(0.1, **unusable)))) == NET


def test_between_network_sources_the_fresher_position_wins():
    assert winner(table((NET, NOW, ac(2)), (NET2, NOW, ac(7)))) == NET
    assert winner(table((NET, NOW - 9, ac(2)), (NET2, NOW, ac(7)))) == NET2


def test_a_fallback_source_does_not_remove_what_it_does_not_have():
    t = table((NET, NOW - 5, ac(2, "aaaaaa"), ac(2, "bbbbbb")), (NET2, NOW, ac(6.9, "aaaaaa")))
    t.prune(NOW)
    assert set(t.entries) == {"aaaaaa", "bbbbbb"}


def test_fields_are_never_mixed():
    t = table((NET, NOW, ac(2, flight="BAW1")), (LOCAL, NOW, ac(0.5)))
    _, (record,) = t.snapshot(NOW)
    assert "flight" not in record


def test_an_older_snapshot_does_not_replace_a_newer_one():
    t = table((NET, NOW, ac(1)), (NET, NOW - 3, ac(1)))
    assert t.entries["a1b2c3"].position_time == NOW - 1


def test_every_position_keeps_its_true_time():
    t = table((LOCAL, NOW, ac(0.5, "aaaaaa", seen=0.2)), (NET, NOW - 4, ac(2, "bbbbbb", seen=1.0)))
    now, aircraft = t.snapshot(NOW - 1)
    assert now == NOW  # the latest snapshot's
    times = {a["hex"]: round(now - a["seen_pos"], 3) for a in aircraft}
    assert times == {"aaaaaa": NOW - 0.5, "bbbbbb": NOW - 6}
    assert {a["hex"]: a["seen"] for a in aircraft} == {"aaaaaa": 0.2, "bbbbbb": 5.0}


def test_a_position_leaves_at_the_match_age():
    t = table((NET, NOW, ac(1)))
    t.prune(NOW + POSITION_MAX_AGE_S - 1.5)
    assert t.entries
    t.prune(NOW + POSITION_MAX_AGE_S)
    assert not t.entries


def test_a_source_clock_running_ahead_gains_nothing():
    t = AircraftTable()
    t.update(LOCAL, NOW, [ac(0.5)], wall=NOW)
    t.update(NET, NOW + 4, [ac(1)], wall=NOW)
    assert winner(t) == LOCAL


def test_positions_from_before_the_clock_was_set_back_are_dropped():
    t = table((NET, NOW, ac(1)))
    t.prune(NOW - 3600)
    assert not t.entries


@pytest.mark.parametrize(
    "bad", [None, {}, {"hex": 5}, {"hex": "a"}, ac(None), ac("2"), ac(1, lat=None), ac(1, lon="0")]
)
def test_records_without_a_usable_position_are_left_out(bad):
    assert not table((NET, NOW, bad)).entries


def test_hex_case_does_not_split_an_aircraft():
    assert len(table((NET, NOW, ac(2, "A1B2C3")), (LOCAL, NOW, ac(1, "a1b2c3"))).entries) == 1
