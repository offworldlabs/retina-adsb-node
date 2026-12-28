# Why aircraft are merged in a table

Built in v0.3 (2026-12-27). The rules are in [DESIGN.md](DESIGN.md) section 2.
This note keeps the reasons and measurements behind them.

## The problem

Up to v0.2 the node served one whole source at a time. A live dongle hid the
network, and it hears far less:

| Distance from a lab node (2026-12-20) | adsb.lol | Heard by its dongle |
|---|---|---|
| 0-50 km | 5-6 | 4-5 |
| 50-100 km | 11-13 | 1-3 |
| over 100 km | about 130 | 0 |

The far aircraft matter less than the totals suggest. In a 4.5 minute sample
on another lab node (2026-12-27), about three quarters of the detections that
matched adsb.fi were within 50 km. The rest were mostly at 50-62 km, where the
dongle is patchy. So the dongle is an addition, not a replacement.

## Measurements

Side by side, the 40 nm query around London (2026-12-27):

| | adsb.fi | adsb.lol | adsb.retina.fm |
|---|---|---|---|
| Aircraft with a position | 94 | 93 | 53 |
| Position age when received, median | 2.0 s | 1.2 s | 6.8 s |
| Limit without a key | 1 request a second | 500 a day | 2 a second |

- **The sources' clocks were within 1.3 s of ours**, so a position's true time
  can be carried between payloads by arithmetic on `now`.
- **adsb.retina.fm had almost nothing adsb.fi lacked** (at most one aircraft),
  so the network sources stay a fallback chain rather than all being polled.

## Choices

- **A table, not a merge of whole snapshots.** When adsb.fi refuses a request,
  the next source answers for 10 s with about two thirds of the aircraft.
  Merging snapshots would drop the rest and bring them back. In the table they
  stay until their positions are too old to match.
- **A 2 s margin for local.** Local positions are normally the fresher ones.
  The margin stops an aircraft flicking between sources and is wider than the
  clock difference above.
- **Whole entries, never mixed fields.** Simpler, and ADS-B sends velocity
  alongside position, so a local entry without it is rare and short-lived.
- **The network on its own thread.** It is now polled while a dongle is live.
  With no internet, each round of timeouts would otherwise hold up the
  dongle's updates.
- **On the node, not on a server.** It works without internet, and the node's
  own aircraft get no extra delay.

## Live test (2026-12-27)

On a lab node beside production, with a simulated dongle: six real aircraft
from adsb.fi and one invented one, sent as Mode S frames at their current
positions.

| | Internet up | Both network sources unreachable |
|---|---|---|
| Dongle live, 30 s | 27+ aircraft; all 7 the dongle heard came from it, 1.1 s old | the dongle's 7, updated every second |
| Dongle unplugged | all 7 stayed, moving to adsb.fi as their local positions aged | the 7 stayed until too old |
| 27 s after | 28 aircraft from adsb.fi; the invented one gone | none, and `/health` says why |

No aircraft was ever listed twice. Local positions were within 4 m of the true
track, so the time arithmetic holds.

**Not yet tested:** a real dongle with the merge, and blah2-api's match rate
on a dongle node.
