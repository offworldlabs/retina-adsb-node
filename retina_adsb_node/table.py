"""The aircraft table: the best known position of each aircraft, whichever source it came from."""

from __future__ import annotations

from dataclasses import dataclass

from .settings import _number

LOCAL = "local"

# blah2-api's matcher ignores positions older than this, so the table drops them.
POSITION_MAX_AGE_S = 20.0

# A local entry wins unless the network's position is newer by more than this.
# It stops an aircraft flicking between sources, and is wider than the clock
# difference measured between the network sources and a node (about 1 s).
LOCAL_MARGIN_S = 2.0


@dataclass(frozen=True)
class Entry:
    record: dict  # as the source gave it; fields are never mixed between sources
    source: str
    now: float  # the time of the source's snapshot, which seen and seen_pos count back from
    position_time: float
    matchable: bool


def matchable(record: dict) -> bool:
    """True if blah2-api can project this aircraft to a detection's time: it needs speed and heading."""
    return bool(_number(record.get("gs"))) and _number(record.get("track")) is not None


def _wins(new: Entry, held: Entry) -> bool:
    if new.matchable != held.matchable:
        return new.matchable
    if new.source == LOCAL and held.source != LOCAL:
        return new.position_time >= held.position_time - LOCAL_MARGIN_S
    if held.source == LOCAL and new.source != LOCAL:
        return new.position_time > held.position_time + LOCAL_MARGIN_S
    return new.position_time >= held.position_time


class AircraftTable:
    """Keyed by ICAO hex. Every source updates it; an entry leaves when its position is too old to match."""

    def __init__(self) -> None:
        self.entries: dict[str, Entry] = {}

    def update(self, source: str, now: float, aircraft: list[dict], wall: float) -> None:
        """Offer a source's snapshot. Aircraft without a position are left out: they cannot be truth."""
        now = min(now, wall)  # a source whose clock runs ahead must not look fresher than it is
        for record in aircraft:
            if not isinstance(record, dict) or not isinstance(record.get("hex"), str):
                continue
            seen_pos = _number(record.get("seen_pos"))
            if seen_pos is None or _number(record.get("lat")) is None or _number(record.get("lon")) is None:
                continue
            new = Entry(record, source, now, now - max(0.0, seen_pos), matchable(record))
            key = record["hex"].lower()
            held = self.entries.get(key)
            if held is None or _wins(new, held):
                self.entries[key] = new

    def prune(self, wall: float) -> None:
        """Drop positions that are too old, or in the future because the node's clock was set back."""
        self.entries = {k: e for k, e in self.entries.items() if 0 <= wall - e.position_time <= POSITION_MAX_AGE_S}

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self.entries.values():
            counts[entry.source] = counts.get(entry.source, 0) + 1
        return counts

    def snapshot(self, now: float) -> tuple[float, list[dict]]:
        """Returns (now, aircraft) with one `now`: the latest of `now` and every entry's own.

        seen and seen_pos are moved to count back from it, so now - seen_pos is
        still the time each position was true.
        """
        now = max([now, *(e.now for e in self.entries.values())])
        aircraft = []
        for e in self.entries.values():
            moved = {**e.record, "seen_pos": round(now - e.position_time, 3), "src": e.source}
            seen = _number(e.record.get("seen"))
            if seen is not None:
                moved["seen"] = round(seen + now - e.now, 3)
            aircraft.append(moved)
        return now, aircraft
