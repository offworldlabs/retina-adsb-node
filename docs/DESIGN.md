# retina-adsb-node: one source of ADS-B truth per node

Status: **draft for review**, 2026-12-27. v0.1 (the external receiver and the
network sources) is released and tested. v0.2 adds the USB dongle, tested on
a real dongle. v0.2.1 accepts every receiver string the old tar1090 image took.
v0.2.2 uses adsb.fi in place of adsb.lol. v0.3 merges every live source per
aircraft; the reasons are in [MERGE.md](MERGE.md).

## The problem

A node needs a source of aircraft positions that blah2-api can match radar
detections against. When it has none, it must say so.

That is all this project does. Every design choice below is judged against
"is this the simplest thing that solves that problem?"

## Why change the current path

Today blah2-api fetches truth from the tar1090 map container
(`localhost:8078/data/aircraft.json`). A Node proxy patched into that
container chooses between local readsb and two network sources. A
three-reviewer audit of the production code (retina-node v0.4.9.0,
tar1090-node v0.3.0, blah2 v0.9.0) found:

- **An empty answer counts as success.** If the first network source answers
  with no aircraft, the second is never asked. The node then has no truth and
  nothing reports it.
- **A hanging first source uses up the whole time budget.** The second source
  is never tried.
- **A connection reset mid-response can wedge the proxy until it restarts.**
- **Local data always wins if it lists any aircraft at all.** That holds even
  when the data is minutes old, and it is labelled as fresh.
- **The radar depends on a map container.** That container is a 1.1 GB,
  13-service receiver appliance whose nginx config is patched with `sed` at
  startup.

Patching that path would keep its shape, which is wrong for a fleet where a
local USB receiver is the standard hardware.

## Design

```
                       ┌─────────── retina-adsb-node ───────────┐
 USB RTL-SDR ─────────►│ readsb: decodes every local receiver   │── HTTP /data/aircraft.json ──► blah2-api
 external receiver ───►│   (dongle and/or external feed)        │── HTTP /health
                       │                                        │── Beast :30005 ──► tar1090 (stock image)
 adsb.fi ─────────────►│ aircraft table: the best position of   │
 adsb.retina.fm ──────►│   each aircraft, with honest status    │
                       └────────────────────────────────────────┘
```

- **retina-adsb-node** is the only producer of ADS-B truth on a node.
- **blah2-api** consumes `aircraft.json`. The format is unchanged, so it
  needs no code change.
- **tar1090** runs the stock `sdr-enthusiasts/docker-tar1090` image and reads
  this container. **The map shows the merged aircraft**, the same ones blah2-api
  matches against, so it is not empty on a node without a receiver (decided
  2026-12-27). How it reads them is part of the tar1090 work (open question 6).
- **tar1090-node is retired**: the fork, the proxy and the nginx patching.

### Two kinds of source

- **Local receivers** are raw ADS-B messages decoded on the node, with real
  receipt times. There are two:
  - **The USB dongle**, the fleet standard, claimed automatically.
  - **An external receiver** the user already has, possibly better than the
    dongle: a FlightAware box, their own readsb, or another node's dongle.
    It is set with one setting.
- **Network sources** are someone else's processed data: adsb.fi, then
  adsb.retina.fm.

**Both local receivers feed one readsb**, which decodes messages from either
or both, as a decoder with several antennas does. A node that has only one of
the two, or loses one, carries on with the other without any switching.

**Local** (whatever readsb is decoding) **and the network are merged per
aircraft** (section 2).

## retina-adsb-node

Two processes in one container:
- **readsb**, which runs while at least one local receiver is available.
- **The selector**, a small Python package (`retina_adsb_node/`). It starts and
  stops readsb, keeps the aircraft table (`table.py`) and serves the outputs. One module per
  concern: `settings`, `network`, `dongle`, `readsb`, `selector`, `server`,
  and `__main__` for the entry point (`python -m retina_adsb_node`).

The container uses **host networking**, as blah2-api does. That way a
receiver address of `127.0.0.1` means the node itself, not the inside of the
container. It also makes LAN publishing in stage 3 a matter of the bind
address.

### 1. Claiming the dongle

Every 5 s the selector lists USB devices from `/sys/bus/usb/devices` and
claims the dongle only when the choice is unambiguous:

1. **Exactly one RTL2832U** (`0bda:2832` or `0bda:2838`) is attached.
2. **blah2 is not using an RTL-based radio.** The selector reads the capture
   device type from blah2's `config.yml`, which is mounted read-only. This
   protects a KrakenSDR, which shows up as five RTL devices.

blah2's capture type counts as RTL-based when it is `Kraken` or contains
"rtl" (blah2's other types are `RspDuo`, `Usrp`, `HackRF` and `Pluto`).

If both hold, readsb is (re)started with the device. If either stops holding
(the dongle is unplugged, or a second RTL device appears), readsb is
restarted without it, or stopped if there is no external receiver, and the
status says why. A restart for a claim change is not counted as a readsb
restart.

- **readsb is told which device to open, every time.** With the dongle claimed
  it runs with `--device-type=rtlsdr --device=0` (exactly one RTL device is
  attached, so librtlsdr's index 0 is it). Otherwise it runs with
  `--device-type=none`. readsb built with RTL-SDR support would otherwise open
  whatever RTL device it finds, including one the rule chose not to claim.
- **Liveness is the same rule as for an external receiver:** readsb's message
  counter must have risen in the last 20 s. A dongle with a dead antenna and a
  dongle under an empty sky both go quiet, and both hand over to the network.
- **If the kernel's TV driver is still bound to the dongle and readsb has
  exited since the claim**, auto-detach failed and the state says
  `blocked by dvb_usb_rtl28xxu`.
- **Override for unusual nodes:** an optional `adsb.device` setting. Unset (or
  `auto`) applies the rule; `off` never claims; any other value is the serial
  number of the one dongle to claim, which skips both checks. readsb treats
  an all-digit value that does not start with 0 as a device index when that
  index exists, so serial `1` with two dongles attached would open index 1.
  Serials with letters, or starting with 0 like the common factory serial
  `00000001`, are matched as serials.
- **No dongle provisioning:** no serials or per-node setup.

USB access is through `/dev/bus/usb` plus a device rule
(`device_cgroup_rules: ['c 189:* rmw']`), not `privileged`.

### 1b. An external receiver

`adsb.receiver: "host,port,protocol"` is the same format as today's
`tar1090.adsb_source`, for example `192.168.1.50,30005,beast_in`. It is
passed to readsb as `--net-connector`, and readsb reconnects on its own if
the receiver drops.

It accepts every form the old tar1090 image passed to readsb, so a hand-edited
setting that works today keeps working:
- **Several receivers**, separated by `;`. Each becomes its own
  `--net-connector`. A bad entry is left out with a note; the others are kept.
- **readsb's failover form**, `host,port,protocol,failover-host,failover-port`.
- **readsb's flag tokens** `silent_fail` and `uuid=<value>`, anywhere in the
  entry.

The protocol must be one of readsb's inputs (`beast_in`, `raw_in`, `sbs_in`,
`sbs_in_mlat`, `sbs_in_prio`, `sbs_in_jaero`, `uat_in`, `planefinder_in`,
`asterix_in`). An output protocol would make readsb send to the "receiver".

**The Beast port is the node's own** on host networking. At startup the
container checks whether it can listen on it:
- **Free:** readsb serves Beast there. A receiver that points at that port on
  a loopback address (or on `--beast-bind`), directly or as its failover,
  would read our own output back in, so it is left out with a note.
- **Held by another program** (a user's own decoder on the node): readsb runs
  without Beast output rather than failing to start, and a loopback receiver
  on that port is kept, because it is that program. `/health` notes it.

The check runs once, at startup. A program that takes the port later gets the
usual port conflict.

It needs no detection: it is configured, or it is not. It counts as live while
readsb's total message counter (`messages` in its `aircraft.json`) keeps
rising. If the counter stops rising for 20 s, the receiver is `silent`. That
is blah2-api's match age: past it, the receiver's last positions are useless to
blah2-api, so it stops updating the table. A working receiver in a very quiet
sky may go silent and come back, which is harmless.

### 2. The aircraft table

The node keeps one table: the best known position of each aircraft, keyed by
ICAO hex. Every live source updates it, and blah2-api gets the whole table.

| Source | Updates the table | When |
|---|---|---|
| Local (dongle and/or external receiver) | every second | readsb is running, its `aircraft.json` was written in the last 5 s, and its message counter rose in the last 20 s |
| Network: opendata.adsb.fi, then adsb.retina.fm | every 3 s, whether or not local is live | the first one to answer with aircraft |

Which entry wins, when two sources have the same aircraft:
1. **One blah2-api can match beats one it cannot.** It needs speed and heading
   to project an aircraft to a detection's time.
2. **Local wins unless the network's position is more than 2 s newer.**
3. **Between network sources, the newer position wins.**

Rules:
- **Fields are never mixed.** A whole entry comes from one source.
- **An aircraft without a position is left out.** It cannot be truth.
- **An aircraft leaves when its position is 20 s old**, the oldest blah2-api
  will match. So a source can fail for a few seconds without its aircraft
  vanishing.
- **A source's clock running ahead of ours is capped at our time**, so it
  cannot look fresher than it is.
- **The network is refreshed on its own thread**, one request at a time, and
  requests to this container are answered from memory. A slow or missing
  network holds up neither local updates nor blah2-api.
- **`adsb.network: false` stops every third-party request.**
- **Each network source gets its own 1.5 s timeout**, an overall deadline that
  bounds the whole read, and an 8 MiB size cap. A source that answers empty,
  with an error, with something other than a v2 envelope, or not at all,
  moves on to the next one.
- **Empty is only reported as empty if every network source answered empty.**
  That is a real quiet sky, and it is reported with source `none`. If one
  answered empty and another failed, that is not a quiet sky: the failing one
  may have aircraft. (v0.1.0 got this wrong, and a shadow run caught it: an
  empty adsb.retina.fm plus a rate-limited adsb.lol replaced a 2 s old adsb.lol
  answer with an empty sky.)
- **A rate-limited source (HTTP 429) is not asked again until its
  `Retry-After`** (seconds form; 10 s without one; never more than 10 minutes).
  adsb.fi allows 1 request a second per IP and sends no `Retry-After`, so a
  429 from it means 10 s on the next source.
- **adsb.fi comes first** (2026-12-27). In five areas it had 1.5 to 1.7 times
  adsb.retina.fm's aircraft, with positions 1-3 s old against 4-10 s. It
  replaced adsb.lol, which allows 500 requests a day per IP without a key. Its
  position path is `/api/v3/`, with the same v2 envelope. Its terms are
  personal, non-commercial use, with a credit and link wherever its data shows.
- **Network sources get the node's location rounded to 2 decimals** (about
  1 km). The query radius is far larger, and the exact site is not theirs.
- Network sources need a receiver location (`location.rx`). Without one they
  are skipped and the status says so.

### 3. What it publishes

**`GET /data/aircraft.json`** (routed on the path; query strings are ignored).
This is readsb's format, which blah2-api already reads:

```json
{
  "now": 1797674543.0,
  "messages": 182734,
  "aircraft": [ { "hex": "a1b2c3", "lat": 0, "lon": 0, "seen_pos": 0.4, "src": "local", "...": "..." } ],
  "source": {
    "selected": "local+opendata.adsb.fi", "counts": { "local": 6, "opendata.adsb.fi": 23 },
    "age_s": 0.6, "reason": "receiver live; opendata.adsb.fi answered"
  }
}
```

- **`now`** is the latest snapshot time of the sources in the table, in
  seconds. A snapshot's time is readsb's own `now`, or the upstream's `now`
  converted from ms when that is plausible (no more than 5 s ahead or 60 s
  behind the request), otherwise the time of the request. **It is never the
  time the data was served.**
- **`aircraft`** holds each entry as its source gave it: readsb's own objects,
  or the v2 `ac` objects, which use the same field names. Only these change:
  - **`seen_pos` and `seen`** are moved to count back from the merged `now`.
    blah2-api computes position time as `now - seen_pos`, so every position
    keeps its true time.
  - **`src`** is added: `local`, or the network source's host name.
- **`source`** is new. `selected` is the sources with aircraft in the table,
  joined with `+`, or `none`. `counts` says how many came from each. A live
  receiver hearing nothing is still listed, with 0. blah2-api ignores unknown
  keys today and can read this later to tell a broken feed from an empty sky.

**`GET /health`** reports the same `source` fields, plus:
- `ok`: true while there are aircraft or a live receiver, or while every network source agrees
  the sky is empty. The HTTP status is 200 when `ok`, 503 otherwise.
- `local`: the receiver addresses (`receivers`, a list), `beast_out` (the
  `host:port` readsb serves Beast on, or null when the port was taken), its state (`no local receiver`,
  `receiver invalid: ...`, `readsb not running`, `no readsb output yet`,
  `readsb output stale`, `receiver silent`, `receiver live`), and readsb's
  running state and restart count. Under `dongle`: its state (`no RTL device`,
  `claimed <usb>`, `ambiguous: N RTL devices; not claiming`,
  `blah2 uses an RTL radio (<type>); not claiming`,
  `blocked by dvb_usb_rtl28xxu`, `turned off (adsb.device: off)`,
  `adsb.device '<serial>' is not attached`), which USB device is claimed, and
  every RTL device seen, with its id, serial and kernel driver.
- `network`: each upstream's last success, last error and last aircraft count,
  and `retry_in_s` while it is rate-limited.
- `notes`: any config value that was ignored, and why.

**Beast on TCP 30005** is readsb's own output, available while readsb runs and
the port was free at startup (see 1b). It carries only what the local
receivers heard. Until stage 3 it is bound so
that tar1090 can reach it but the LAN cannot (see open question 6).

### 4. Configuration

A new `adsb:` block in `default.yml`. It is a new block, so no node's
`user.yml` holds a frozen copy and the defaults reach every node.

```yaml
adsb:
  receiver: ""      # external receiver "host,port,protocol", ";" between several; empty = none
  network: true     # use the network sources, alongside any local receiver
  upstreams: ["https://opendata.adsb.fi/api", "https://adsb.retina.fm"]
  radius_nm: 40     # clamped to 250
  device: ""        # empty or "auto": the claim rule; "off": never claim; else a dongle serial
```

`adsb.receiver` is migrated from `tar1090.adsb_source` when that is
non-empty. Empty is the shipped default, so a non-empty value is always a
real user choice and safe to carry over.

**Until a node's config has an `adsb:` block**, the container reads today's
`tar1090:` settings instead (`adsb_source`, `adsblol_fallback`,
`adsblol_radius`, `adsb_upstreams`). That way a shadow run and the first
release behave as the node is configured now, with one exception: an
`adsb_upstreams` equal to the old shipped list (adsb.retina.fm, api.adsb.lol)
is a saved default, not a choice, so it means today's defaults. Once the block exists, the old
keys are ignored.

**Bad values never stop the container.** A value of the wrong type or format
is ignored, the default is used, and the reason appears in `/health` under
`notes`. Types are not coerced: the string `"false"` is not taken as false,
and a coordinate given as a string is not a coordinate.

- **The container reads the merged `config.yml` directly**, mounted
  read-only, as blah2-api does. It does not use environment variables or
  `.env`. That avoids the whole compose `.env` class of bugs: unescaped
  values, and changes that only apply on container recreate. A config change
  takes effect on a container restart.
- **blah2's capture type comes from `capture.device.type`** in the same file.
- **The receiver location comes from `location.rx`.** No second copy is kept.
  The container's own log line for the readsb command leaves the location
  out. readsb still prints it once when it starts, which we cannot turn off.

### 5. Image

- **readsb** built from source in a multi-stage Dockerfile, pinned to the
  version adsb-service already uses (v3.16.16, `d9a4c62`), so the org runs one
  readsb.
- **readsb is built with `RTLSDR=yes`**, against **librtlsdr v2.0.3**
  (`797f814`, osmocom) built from source with `-DDETACH_KERNEL_DRIVER=ON`, so
  readsb can take the dongle from the kernel's TV driver on nodes without the
  owl-os block (see below). CI checks both: readsb reports `ENABLE_RTLSDR`, and
  librtlsdr contains its detach code. `rtl_test` is kept in the image for
  diagnosing a dongle on a node.
- **USB access** (set in retina-node's compose file): `/dev/bus/usb` mounted,
  plus `device_cgroup_rules: ['c 189:* rmw']`, so a dongle plugged in later is
  usable without a restart. Not `privileged`. The scan reads
  `/sys/bus/usb/devices`, which every container can read.
- **The selector** in Python, matching retina-gui, retina-tracker and
  retina-telemetry. Its only dependency is PyYAML, to read `config.yml`.

## Changes elsewhere

| Repo | Change |
|---|---|
| retina-node | Add the `retina-adsb-node` service. Switch `tar1090` to the stock image, showing the merged aircraft (open question 6). Add the `adsb:` block. Add a merger migration that rewrites `truth.adsb.tar1090` from exactly `localhost:8078` (the shipped default, never a user choice) to the new address, following `migrate_adsb_truth_server()`. Migrate a non-empty `tar1090.adsb_source` to `adsb.receiver`. Drop the `tar1090.adsblol_*`, `adsb_upstreams` and `adsb_source` keys and their `.env` generation. |
| blah2-arm | None required. Separately recommended: stop dropping detection frames during a fetch (audit finding, independent of this design). Later: read `source`. |
| owl-os | Add `/etc/modprobe.d/blacklist-rtl-sdr.conf` blocking `dvb_usb_rtl28xxu`, `rtl2832`, `rtl2832_sdr` and `rtl2830`. **Never block `videodev`/`videobuf2_*`**, which the Pi's camera pipeline and HEVC decoder use. Until an image carries this, librtlsdr's auto-detach covers it. |
| retina-gui | Rename the "tar1090" config section to "ADS-B" and point it at `adsb:`. The map card stays. |
| tar1090-node | Archive after the release that stops using it. |

The `truth.adsb.tar1090` key keeps its misleading name. Renaming it would need
a blah2-arm change for no functional gain.

## What happens when things go wrong

| Situation | Truth for blah2-api | Map | Status says |
|---|---|---|---|
| Dongle working | dongle and network, merged | the same | `local+opendata.adsb.fi`, with counts |
| Dongle and external receiver both working | both (decoded together) and network, merged | the same | as above |
| Dongle unplugged, or a receiver drops | its aircraft move to the network's positions as theirs age | the same | `no RTL device` or `receiver silent` |
| No internet, dongle working | the dongle's aircraft | the same | `local`, and each network error |
| No dongle and no external receiver | network | the same | `no RTL device` |
| Two RTL devices | network | the same | `ambiguous: 2 RTL devices; not claiming` |
| blah2 uses an RTL radio (KrakenSDR) | network | the same | `blah2 uses an RTL radio (Kraken); not claiming` |
| Kernel driver holds the dongle and detach fails | network | the same | `blocked by dvb_usb_rtl28xxu` |
| readsb stops writing | as a receiver dropping | the same | `readsb output stale` |
| First upstream empty, hanging or failing | second upstream | the same | which source failed, and why |
| First upstream empty, second rate-limited | aircraft already in the table, until 20 s old | the same | `HTTP 429` and `retry_in_s` |
| Every upstream fails, no receiver | the table empties within 20 s | the same | `none` plus the errors |
| No receiver location | local only | the same | `no location` |
| Receiver set to our own Beast port, e.g. `127.0.0.1,30005,beast_in` | as if unset | the same | a note: `it is this container's own Beast output` |
| Another program holds the Beast port | unchanged | unchanged | `beast_out: null`, a note: `Beast output off` |

## Not in scope

These are deliberately left out to keep this simple:
- MLAT, feeding ADSBHub or adsb.lol, gRPC, and fusion per field group (the
  adsb-service target design).
- Sharing the dongle with LAN peers automatically. That is stage 3. Another
  node's Beast port is already usable by hand as an `adsb.receiver`, so stage 3
  only adds publishing on the LAN and, if wanted, discovery.
- Provisioning dongles: serials, EEPROM writes, per-node setup.

## Open questions

1. **Dead antenna vs empty sky.** v0.2 applies the 20 s silence rule to the
   dongle too, so the network carries on alone, which is the safe outcome.
   Whether a dead antenna also needs its own alarm (a dongle silent for hours
   while the network shows aircraft nearby) waits for measurement.
2. **Gain.** v0.2 uses readsb's default for the dongle. A fixed value or
   adaptive gain waits for the measurement below.
3. **Port for the HTTP output.** Proposal: `127.0.0.1:8079` on the host, so
   blah2-api, on the host network, reaches it at `localhost:8079`.
4. **The adsb2dd container.** Only blah2-api's diagnostic endpoint uses it.
   Remove it in the same release, or leave it alone.
5. **Nodes with a non-default radius.** Carry over `tar1090.adsblol_radius`
   when it differs from the shipped 40, or let `radius_nm` start at 40
   everywhere.
6. **How tar1090 gets its aircraft.** The map shows the merged aircraft, so
   it needs this container's `aircraft.json` rather than only its Beast output.
   Either way, retina-adsb-node is on the host
   network and tar1090 is on the compose bridge. Options:
   - bind readsb's Beast output to the Docker bridge address, and give tar1090
     `extra_hosts: host.docker.internal:host-gateway`; or
   - move tar1090 to host networking too.
7. **Receivers that only send SBS.** readsb cannot rebuild Beast messages from
   decoded SBS text, so with an `sbs_in` receiver the Beast output is nearly
   empty (seen in testing). Truth is unaffected, because it comes from
   `aircraft.json`, and so does the map. LAN sharing (step 6) reads the Beast
   output, so it would have nothing to share for those users.
8. **adsb.lol's daily allowance.** Closed: the cap of 500 requests a day is
   enforced, so adsb.fi replaced adsb.lol (section 2).

9. **Whole-source switching hides the network's aircraft.** Closed in v0.3 by
   the aircraft table (section 2). See [MERGE.md](MERGE.md).

## Build order

1. **v0.1, parity with today.** readsb with the external receiver only (no
   device), plus the two network sources, the selector, the outputs, the
   health endpoint, tests and CI. Any node that uses `tar1090.adsb_source`
   today keeps its receiver at cutover. Most of the review's bugs are fixed by
   construction.
2. **Shadow run on lab nodes.** The container runs beside the current stack
   with nothing reading it. Compare its output with tar1090's and with
   adsb.lol directly.
3. **Cutover.** A retina-node release adds the service and migrates
   `truth.adsb.tar1090` and `tar1090.adsb_source`. tar1090 is left as it is.
4. **The dongle.** The claim rule, USB access and auto-detach. Built in v0.2
   and tested on a lab node's real dongle (2026-12-20) with the kernel driver
   in place:
   - **Claim and detach:** the claim rule chose it, auto-detach took it from
     the TV driver inside an unprivileged container, and readsb was serving it
     as `local` within about 15 s.
   - **Crash recovery:** after readsb was killed, it reopened the dongle within
     6 s.
   - **Reception:** 10-50 messages a second, 4-9 aircraft with positions,
     median range about 40 km.
   - **Still untested on hardware:** plugging and unplugging (only against a
     fake sysfs), and the `blocked` state.
5. **tar1090 goes back to the stock image**, showing the merged aircraft.
   tar1090-node is retired.
6. **Stage 3: LAN publishing.**

The blah2-api frame-drop fix is independent and can land at any point.
