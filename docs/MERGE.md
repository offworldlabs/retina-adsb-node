# Merging local and network ADS-B per aircraft

Status: **draft for review**, 2026-12-27. This answers open question 9 in
[DESIGN.md](DESIGN.md). When it is agreed and built (as v0.3), its rules
replace DESIGN.md section 2, and this note keeps the reasoning and the
measurements behind them.

## The problem

retina-adsb-node switches whole sources. While a local receiver is live it
serves only what readsb decodes, and it stops asking the network. A local
receiver hears far less than the network:

| Distance from a lab node (2026-12-20) | adsb.lol | Heard by its dongle |
|---|---|---|
| 0-50 km | 5-6 | 4-5 |
| 50-100 km | 11-13 | 1-3 |
| over 100 km | about 130 | 0 |

So a node with a working dongle would give blah2-api about 6 aircraft
instead of about 150. Adding a dongle makes truth worse. The fix is to serve
the union of every live source, choosing per aircraft.

## Measurements behind the rules (2026-12-27)

Sampled from a workstation whose clock was within 1 s of a public time
reference, with the 40 nm query the nodes use:

| | adsb.retina.fm | api.adsb.lol |
|---|---|---|
| Source `now` minus our clock | -0.8 s median (-1.3 to -0.3) | -0.6 s median (-0.8 to -0.4) |
| Position age when received, median | **6.6 s** | **1.0 s** |
| Position age, 90th percentile | 19.6 s | 15.6 s |
| Positions older than 20 s | 9.9% | 8.2% |
| Aircraft with a position, around London | 56 | 100 |
| Around Manchester | 25 | 30 |

Comparing the two in the same moment, over three areas:
- **Every aircraft adsb.retina.fm had, adsb.lol also had.** adsb.lol had 50
  more that adsb.retina.fm did not.
- **For 81 of the 82 aircraft in both, adsb.lol's position was fresher** by
  more than 0.5 s.

What this means:
1. **The sources' clocks agree with ours to about 1 s.** A position's true
   time can be carried from one payload to another by arithmetic on `now`.
2. **Merging adsb.retina.fm with adsb.lol would add nothing**, because the
   former is a subset of the latter. The two stay a fallback chain.
   adsb.retina.fm's value is that it can be polled continuously.
3. **adsb.retina.fm is about 5.5 s staler than adsb.lol and has about half
   the aircraft near London.** That is an adsb-service question (its feed
   comes from ADSBHub's SBS output), not something the node can fix. It is
   raised separately.
4. **A local receiver is fresher than either.** readsb's positions are under
   a second old, so where the dongle hears an aircraft its entry should win.

## Where the merge happens

| Option | For | Against |
|---|---|---|
| **On the node** (chosen) | Works when the cloud is down. The node's own aircraft keep their sub-second age | Each node merges only what it hears |
| On the server: nodes feed their dongle to adsb.retina.fm and read the merged view back | One merge, and every node gains from every dongle | Truth depends on adsb-service, and a round trip is added to the node's own aircraft |

The node-side merge comes first. Feeding dongles to adsb.retina.fm is a
separate, later addition. It would also improve adsb.retina.fm's coverage,
which the measurements show is the weaker source today. It does not replace
the node-side merge.

## The rules

### Which sources contribute

- **Local** contributes while it is live, by the existing rule:
  `aircraft.json` written in the last 5 s, and readsb's message counter rose
  in the last 20 s.
- **The network** contributes its current answer, chosen by the existing
  chain: adsb.retina.fm, then api.adsb.lol, with empty moving on, the 429
  wait, and the last good answer kept until its data is 20 s old.
- **The network is now polled continuously**, every 3 s, whether or not
  local is live. That is one request every 3 s to adsb.retina.fm, which
  allows 2 a second per IP. adsb.lol is still only asked when adsb.retina.fm
  fails or answers empty, so a node's adsb.lol load is unchanged while
  adsb.retina.fm works.

### Choosing per aircraft

Entries are keyed by `hex`, lower-cased, kept as given otherwise (non-ICAO
addresses start with `~`). For a `hex` that more than one source has, one
whole entry is kept. Fields are never mixed between sources. Ranked in this
order:

1. **An entry blah2-api can match beats one it cannot.** Matchable means it
   has `lat`, `lon`, a numeric `seen_pos`, `gs` and `track`.
   `aircraftAtTimestamp()` drops anything without speed and heading, so a
   fresher position it cannot use is worth nothing.
2. **Then the freshest position time**, `now - seen_pos` of its own payload.
3. **Then local**, on a tie.

An aircraft only one source has is always kept.

Example: the dongle hears an aircraft with a position 0.4 s old, and
adsb.retina.fm has it 7 s old. The local entry is kept. An aircraft 150 km
away that the dongle cannot hear comes from the network.

### Keeping each position's true time

blah2-api computes each position's time as `now - seen_pos`, with one `now`
for the whole payload, and projects it to the detection's time. Rules:

- **The merged `now` is the latest `now` of the contributing sources.** It
  is still the time the data was true, never the time it was served.
- **Every entry from a source with an earlier `now` has `seen_pos` and
  `seen` increased by the difference.** So `now - seen_pos` is unchanged for
  every aircraft, and nothing ever gets a negative `seen_pos`.
- **The 20 s match window is left to blah2-api.** An entry whose shifted
  `seen_pos` is over 20 s is passed through, and blah2-api ignores it, as it
  does today.

The sources' clocks were within about 1.3 s of ours, so an error from clock
skew is at most about that. That is far inside the 20 s window, and it is
the same error whole-source switching has today.

### What is published

- **`aircraft.json`:** the merged `now`, readsb's `messages` (0 without
  local), and the merged `aircraft`. Each entry gains `"src"`: `"local"` or
  the network source's host name. blah2-api ignores unknown keys.
- **The `source` block:** `selected` becomes the contributing sources joined
  with `+` (for example `local+adsb.retina.fm`), or `local`, or a host name,
  or `none`. A new `counts` object gives the number of aircraft taken from
  each source, so `/health` and telemetry can show what the dongle adds.
- **`/health`:** `ok` is true while any source contributes, or while every
  network source agrees the sky is empty and local is silent. Otherwise the
  same as today.
- **The map is unchanged.** tar1090 reads readsb's Beast output, so it still
  shows only what the local receivers heard.

## What happens when things go wrong

| Situation | Truth for blah2-api | `selected` |
|---|---|---|
| Local live, adsb.retina.fm up | union; local wins where it hears an aircraft | `local+adsb.retina.fm` |
| Local live, adsb.retina.fm down, adsb.lol answering | union with adsb.lol | `local+api.adsb.lol` |
| Local live, every network source failing | local, plus the last good network answer until it is 20 s old, then local alone | `local+...`, then `local` |
| Local silent or absent | the network alone: **the same as today** | the host name |
| Local live, network turned off (`adsb.network: false`) | local alone: **the same as today** | `local` |
| A source's clock is off by a few seconds | positions shifted by that error | (unchanged) |
| The dongle decodes a bad position | readsb's own filters apply, and it competes with the network entry on freshness | (unchanged) |

Without a local receiver, the result is exactly today's. That is the fleet
apart from nodes with a dongle or a working receiver.

## How we will know it worked

1. **Before release, a shadow run on a node with a working local receiver.**
   Compute the merged payload beside the whole-source one and record, per
   minute:
   - aircraft served, and aircraft blah2-api could match (with speed,
     heading, and a position under 20 s old);
   - how many entries came from each source;
   - the median position age of the served aircraft.

   Expected: at least as many matchable aircraft as the network alone,
   because a lost aircraft can only come from the network. The aircraft the
   dongle hears get a position several seconds fresher.
2. **After the retina-node integration, blah2-api's match rate** on a
   dongle node: detections tagged with an aircraft per frame, before and
   after.

## What changes in the code

- `selector.py`: poll the network every tick interval regardless of local,
  and replace the local-or-network choice with a pure
  `merge(local, network) -> (now, aircraft, counts)`. The fetch chain, 429
  handling and last-good rules are untouched.
- The `source` block gains `counts`, and the aircraft gain `src`.
- Tests for each ranking rule, the `now` shift (including a network `now`
  later than local), a `hex` in both sources, and every row of the table
  above.
- DESIGN.md: section 2 rewritten from this note, `/health` and the failure
  table updated, open question 9 closed, and "Not in scope" updated.

## Decisions for review

1. **Node-side merge now, server-side contribution later.** Recommended above.
2. **adsb.lol stays a fallback, not a merge partner.** The measurements show
   adsb.retina.fm adds nothing to adsb.lol, so a merge partner would only
   help with an adsb.lol key. Its free feeder key allows 7,200 requests a day
   (one every 12 s), but anything fed to adsb.lol is released as public data,
   which is a policy decision.
3. **adsb.retina.fm's quality.** It is about 5.5 s staler and has about half
   the aircraft near London. Is improving it (lower latency from ADSBHub,
   more sources, or nodes feeding their dongles to it) part of this work, or
   a separate adsb-service item?
4. **Where to run the shadow run.** It needs a working local receiver. The
   options are a lab node's dongle, or a short run on a customer node with a
   receiver, as before.
