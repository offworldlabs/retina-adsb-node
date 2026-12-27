"""Network sources: fetch a v2-format answer with a deadline, a size cap and 429 backoff."""

from __future__ import annotations

import http.client
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__
from .settings import _number

USER_AGENT = f"retina-adsb-node/{__version__} (+https://github.com/offworldlabs/retina-adsb-node)"
SOURCE_TIMEOUT_S = 1.5
MAX_BODY_BYTES = 8 * 1024 * 1024
UPSTREAM_FUTURE_SKEW_S = 5.0
UPSTREAM_PAST_SKEW_S = 60.0

# A rate-limited upstream (HTTP 429) is left alone for its Retry-After, or this
# long without one, and never longer than the cap.
RATE_LIMIT_DEFAULT_S = 10.0
RATE_LIMIT_MAX_S = 600.0


class SourceError(Exception):
    """A network source did not give a usable answer."""

    def __init__(self, message: str, retry_after_s: float | None = None):
        super().__init__(message)
        self.retry_after_s = retry_after_s  # set for HTTP 429: wait this long before asking again


def retry_after(value: str | None) -> float:
    """Seconds to wait after an HTTP 429, from its Retry-After header (seconds form only)."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return RATE_LIMIT_DEFAULT_S
    if not math.isfinite(seconds) or seconds < 0:
        return RATE_LIMIT_DEFAULT_S
    return min(seconds, RATE_LIMIT_MAX_S)


# adsb.fi serves the v2 envelope from a v3 position path; its v2 one is deprecated.
ADSB_FI_HOST = "opendata.adsb.fi"

# Upstreams are third parties, so they get the node's position to about 1 km.
LOCATION_DECIMALS = 2


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def upstream_url(base: str, location: tuple[float, float], radius_nm: float) -> str:
    lat, lon = (round(value, LOCATION_DECIMALS) for value in location)
    version = "v3" if urllib.parse.urlsplit(base).hostname == ADSB_FI_HOST else "v2"
    return f"{base}/{version}/lat/{_fmt(lat)}/lon/{_fmt(lon)}/dist/{_fmt(radius_nm)}"


def upstream_now(value: object, requested_at: float) -> float:
    """The time an upstream's snapshot was true, in seconds.

    The v2 envelope's `now` (ms) is what its seen_pos values are measured from.
    It is used when it is plausible; otherwise the request time is the best
    bound available.
    """
    ms = _number(value)
    if ms is not None:
        now = ms / 1000.0
        if requested_at - UPSTREAM_PAST_SKEW_S <= now <= requested_at + UPSTREAM_FUTURE_SKEW_S:
            return now
    return requested_at


def fetch_v2(url: str, timeout: float = SOURCE_TIMEOUT_S, max_bytes: int = MAX_BODY_BYTES) -> tuple[float, list[dict]]:
    """Fetch a v2-format response. Returns (now, aircraft) or raises SourceError.

    The read has an overall deadline and a size cap, so a slow-dripping or
    endless upstream fails rather than holding the refresh.
    """
    requested_at = time.time()
    deadline = time.monotonic() + timeout
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    body = bytearray()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            while chunk := response.read1(65536):
                body += chunk
                if len(body) > max_bytes:
                    raise SourceError("response too large")
                if time.monotonic() > deadline:
                    raise SourceError("timed out reading the response")
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise SourceError("HTTP 429", retry_after(exc.headers.get("Retry-After"))) from None
        raise SourceError(f"HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise SourceError(f"{reason}") from None

    try:
        data = json.loads(body)
    except ValueError:
        raise SourceError("response is not JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("ac"), list):
        raise SourceError("response is not a v2 envelope")
    aircraft = [a for a in data["ac"] if isinstance(a, dict) and isinstance(a.get("hex"), str)]
    return upstream_now(data.get("now"), requested_at), aircraft
