"""Network sources: the failure cases the tar1090-node proxy got wrong."""

import time

import pytest
from conftest import AIRCRAFT, v2

from retina_adsb_node.network import (
    RATE_LIMIT_DEFAULT_S,
    RATE_LIMIT_MAX_S,
    SOURCE_TIMEOUT_S,
    SourceError,
    fetch_v2,
    retry_after,
    upstream_now,
    upstream_url,
)
from retina_adsb_node.selector import Selector
from retina_adsb_node.settings import Settings
from retina_adsb_node.table import POSITION_MAX_AGE_S

LOCATION = (51.5, -0.1)


def selector(tmp_path, upstream, *names, **overrides):
    settings = Settings(upstreams=tuple(upstream.base(n) for n in names), location=LOCATION, **overrides)
    return Selector(settings, tmp_path)


def test_url_shape():
    assert upstream_url("https://x", (51.5, -0.1), 40.0) == "https://x/v2/lat/51.5/lon/-0.1/dist/40"


def test_adsb_fi_is_asked_on_its_v3_path():
    url = upstream_url("https://opendata.adsb.fi/api", (51.5, -0.1), 40.0)
    assert url == "https://opendata.adsb.fi/api/v3/lat/51.5/lon/-0.1/dist/40"


def test_upstreams_get_a_rounded_location():
    assert "/lat/51.48/lon/-0.12/" in upstream_url("https://x", (51.476852, -0.123456), 40.0)


def test_fetch_returns_aircraft_and_the_upstreams_own_time(upstream):
    upstream.behaviours["a"] = ("json", v2(AIRCRAFT, now_ms=(time.time() - 4) * 1000))
    now, aircraft = fetch_v2(upstream_url(upstream.base("a"), LOCATION, 40))
    assert aircraft == AIRCRAFT
    assert time.time() - now == pytest.approx(4, abs=0.5)


@pytest.mark.parametrize("offset_s", [120, -3600, None])
def test_implausible_upstream_time_falls_back_to_the_request_time(offset_s):
    requested = 1_000_000.0
    value = None if offset_s is None else (requested + offset_s) * 1000
    assert upstream_now(value, requested) == requested


@pytest.mark.parametrize(
    ("behaviour", "message"),
    [
        (("status", 429), "HTTP 429"),
        (("raw", b"<html>rate limited</html>"), "not JSON"),
        (("raw", b'{"msg": "rate limited"}'), "not a v2 envelope"),
        (("raw", b'{"ac": "nope"}'), "not a v2 envelope"),
    ],
)
def test_unusable_answers_raise(upstream, behaviour, message):
    upstream.behaviours["a"] = behaviour
    with pytest.raises(SourceError, match=message):
        fetch_v2(upstream.base("a") + "/v2")


def test_reset_mid_body_raises_instead_of_hanging(upstream):
    upstream.behaviours["a"] = ("reset",)
    started = time.monotonic()
    with pytest.raises(SourceError):
        fetch_v2(upstream.base("a") + "/v2")
    assert time.monotonic() - started < SOURCE_TIMEOUT_S + 1


def test_a_slow_drip_is_cut_off_by_the_deadline(upstream):
    upstream.behaviours["a"] = ("drip", 0.05)  # ~1000 bytes would take ~50 s
    started = time.monotonic()
    with pytest.raises(SourceError, match="timed out"):
        fetch_v2(upstream.base("a") + "/v2", timeout=0.5)
    assert time.monotonic() - started < 2


def test_an_oversized_answer_is_refused(upstream):
    upstream.behaviours["a"] = ("json", v2(AIRCRAFT * 100))
    with pytest.raises(SourceError, match="too large"):
        fetch_v2(upstream.base("a") + "/v2", max_bytes=1000)


def test_an_empty_first_source_falls_through_to_the_second(tmp_path, upstream):
    upstream.behaviours |= {"a": ("json", v2([])), "b": ("json", v2(AIRCRAFT))}
    health = selector(tmp_path, upstream, "a", "b").health()
    assert health["selected"] == f"127.0.0.1:{upstream.server.server_port}"
    assert health["aircraft"] == 1
    assert upstream.hits["b"] == 1


def test_a_hanging_first_source_does_not_starve_the_second(tmp_path, upstream):
    upstream.behaviours |= {"a": ("hang", 10), "b": ("json", v2(AIRCRAFT))}
    started = time.monotonic()
    health = selector(tmp_path, upstream, "a", "b").health()
    assert health["aircraft"] == 1
    assert time.monotonic() - started < SOURCE_TIMEOUT_S * 2 + 1
    assert health["network"]["upstreams"][0]["last_error"]


def test_every_source_empty_is_a_healthy_quiet_sky(tmp_path, upstream):
    upstream.behaviours |= {"a": ("json", v2([])), "b": ("json", v2([]))}
    health = selector(tmp_path, upstream, "a", "b").health()
    assert health["selected"] == "none"
    assert health["ok"] is True
    assert "no aircraft" in health["reason"]


def test_every_source_failing_is_unhealthy_and_says_why(tmp_path, upstream):
    upstream.behaviours |= {"a": ("status", 503), "b": ("status", 429)}
    health = selector(tmp_path, upstream, "a", "b").health()
    assert health["selected"] == "none"
    assert health["ok"] is False
    assert "HTTP 503" in health["reason"]
    assert "HTTP 429" in health["reason"]


def test_one_source_empty_and_one_failing_is_not_a_quiet_sky(tmp_path, upstream):
    upstream.behaviours |= {"a": ("json", v2([])), "b": ("status", 500)}
    health = selector(tmp_path, upstream, "a", "b").health()
    assert health["selected"] == "none"
    assert health["ok"] is False


def test_one_source_empty_and_one_failing_keeps_the_last_good_answer(tmp_path, upstream):
    # Seen live: an empty first upstream plus a 429 from the second replaced a
    # 2 s old answer from the second with an empty sky.
    upstream.behaviours |= {"a": ("json", v2([])), "b": ("json", v2(AIRCRAFT))}
    s = selector(tmp_path, upstream, "a", "b")
    assert s.health()["aircraft"] == 1
    upstream.behaviours["b"] = ("status", 500)
    s._last_network_attempt = None
    s.tick()
    assert s.health()["aircraft"] == 1
    assert s.health()["ok"] is True


def test_a_rate_limited_source_is_left_alone_for_its_retry_after(tmp_path, upstream):
    upstream.behaviours |= {"a": ("json", v2([])), "b": ("status", 429, {"Retry-After": "30"})}
    s = selector(tmp_path, upstream, "a", "b")
    for _ in range(3):
        s._last_network_attempt = None
        s.tick()
    assert upstream.hits["a"] == 4  # one refresh on start, then three more
    assert upstream.hits["b"] == 1
    b = s.health()["network"]["upstreams"][1]
    assert b["last_error"] == "HTTP 429"
    assert 25 < b["retry_in_s"] <= 30


def test_a_rate_limited_source_is_asked_again_after_its_retry_after(tmp_path, upstream):
    upstream.behaviours["a"] = ("status", 429, {"Retry-After": "0"})
    s = selector(tmp_path, upstream, "a")
    upstream.behaviours["a"] = ("json", v2(AIRCRAFT))
    s._last_network_attempt = None
    s.tick()
    assert upstream.hits["a"] == 2
    assert s.health()["aircraft"] == 1


def test_fetch_reports_how_long_a_429_asks_to_wait(upstream):
    upstream.behaviours["a"] = ("status", 429, {"Retry-After": "3"})
    with pytest.raises(SourceError) as error:
        fetch_v2(upstream.base("a") + "/v2/x")
    assert error.value.retry_after_s == 3


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        ("3", 3),
        (None, RATE_LIMIT_DEFAULT_S),
        ("Wed, 21 Oct 2026 07:28:00 GMT", RATE_LIMIT_DEFAULT_S),
        ("-1", RATE_LIMIT_DEFAULT_S),
        ("nan", RATE_LIMIT_DEFAULT_S),
        ("86400", RATE_LIMIT_MAX_S),
    ],
)
def test_retry_after_parsing(header, seconds):
    assert retry_after(header) == seconds


def test_last_good_answer_is_served_until_it_is_too_old(tmp_path, upstream, monkeypatch):
    upstream.behaviours["a"] = ("json", v2(AIRCRAFT))
    s = selector(tmp_path, upstream, "a")
    upstream.behaviours["a"] = ("status", 500)
    s._last_network_attempt = None
    s.tick()
    assert s.health()["aircraft"] == 1  # still fresh enough
    later = time.time() + POSITION_MAX_AGE_S + 1
    monkeypatch.setattr(time, "time", lambda: later)
    s._last_network_attempt = None
    s.tick()
    assert s.health()["aircraft"] == 0
    assert s.health()["ok"] is False


def test_refresh_is_throttled(tmp_path, upstream):
    upstream.behaviours["a"] = ("json", v2(AIRCRAFT))
    s = selector(tmp_path, upstream, "a")
    for _ in range(5):
        s.tick()
    assert upstream.hits["a"] == 1


def test_failing_sources_are_throttled_too(tmp_path, upstream):
    upstream.behaviours["a"] = ("status", 500)
    s = selector(tmp_path, upstream, "a")
    for _ in range(5):
        s.tick()
    assert upstream.hits["a"] == 1


def test_no_location_means_no_network_request(tmp_path, upstream):
    upstream.behaviours["a"] = ("json", v2(AIRCRAFT))
    s = Selector(Settings(upstreams=(upstream.base("a"),)), tmp_path)
    assert s.health()["selected"] == "none"
    assert "no receiver location" in s.health()["reason"]
    assert upstream.hits["a"] == 0


def test_network_off_means_no_network_request(tmp_path, upstream):
    upstream.behaviours["a"] = ("json", v2(AIRCRAFT))
    s = selector(tmp_path, upstream, "a", network=False)
    assert "turned off" in s.health()["reason"]
    assert upstream.hits["a"] == 0


def test_served_payload_keeps_the_upstream_time(tmp_path, upstream):
    import json

    true_time = time.time() - 3
    upstream.behaviours["a"] = ("json", v2(AIRCRAFT, now_ms=true_time * 1000))
    payload = json.loads(selector(tmp_path, upstream, "a").aircraft_body())
    assert payload["now"] == pytest.approx(true_time, abs=0.01)
    source = f"127.0.0.1:{upstream.server.server_port}"
    assert payload["aircraft"] == [{**AIRCRAFT[0], "src": source}]
    assert payload["source"]["counts"] == {source: 1}
    assert payload["source"]["age_s"] == pytest.approx(3, abs=0.5)
