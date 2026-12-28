# retina-adsb-node

The single source of ADS-B truth on a RETINA node.

It decodes the node's local receivers: a USB RTL-SDR dongle when one is
plugged in, an external receiver the user already has, or both. It merges them
per aircraft with a network source (adsb.fi, or adsb.retina.fm if that fails).
It publishes one `aircraft.json` that blah2-api matches radar
detections against. Its status always says which source is in use, or that
there is none.

The design, and the reason for each rule, is in [docs/DESIGN.md](docs/DESIGN.md).

## Status

**v0.3:** a USB dongle, an external receiver and a network source, merged per
aircraft.

- **v0.1** (released) has the external receiver and the two network sources,
  the same set of sources a node has today.
- **v0.2** adds the dongle. It is claimed only when exactly one RTL2832U is
  attached and blah2 is not using an RTL radio. Tested on a real dongle.
- **v0.2.1** accepts every receiver string the old tar1090 image took (`;`
  lists, readsb's failover form, `silent_fail` and `uuid=`), and handles the
  Beast port being taken or pointed back at itself.
- **v0.2.2** uses adsb.fi as the first network source, in place of adsb.lol.
- **v0.3** merges every live source per aircraft, instead of serving one at a
  time. See [docs/MERGE.md](docs/MERGE.md).

Network aircraft data comes from [adsb.fi](https://adsb.fi). Its open data is
for [personal, non-commercial use](https://github.com/adsbfi/opendata).

## What it serves

| Endpoint | What |
|---|---|
| `GET /data/aircraft.json` | readsb-format aircraft for blah2-api, each with a `src`, plus a `source` block with the counts. Query strings are ignored. |
| `GET /health` | Which sources are in use and why, and the state of every source. HTTP 200 while serving (or while every source agrees the sky is empty), 503 otherwise. |
| TCP 30005 | Beast output from readsb: only what the local receivers heard. Off, with a note in `/health`, if another program on the node already holds the port. |

HTTP listens on `127.0.0.1:8079` by default.

## Configuration

It reads the node's merged `config.yml`, mounted read-only at
`/config/config.yml`. A change takes effect when the container restarts.

```yaml
location:
  rx: { latitude: 51.47, longitude: -0.45 }   # needed for the network sources

adsb:
  receiver: ""      # external receiver "host,port,protocol", e.g. "192.168.1.50,30005,beast_in"
                    # several: separate with ";". readsb's failover form and its
                    # silent_fail and uuid= tokens are accepted too.
  network: true     # use the network sources, alongside any local receiver
  upstreams: ["https://opendata.adsb.fi/api", "https://adsb.retina.fm"]
  radius_nm: 40
  device: ""        # dongle: empty = claim by the rule, "off" = never, or a dongle serial
```

- **Without an `adsb:` block**, today's `tar1090:` settings are read instead.
- **A bad value never stops the container.** It is ignored, and the reason
  appears in `/health` under `notes`.

To print what a config resolves to:

```bash
python -m retina_adsb_node --check-config --config /path/to/config.yml
```

## Running

```bash
docker run --network host -v /data/retina-node/config:/config:ro \
  -v /dev/bus/usb:/dev/bus/usb --device-cgroup-rule='c 189:* rmw' \
  --tmpfs /run/readsb ghcr.io/offworldlabs/retina-adsb-node:<tag>
```

- **Host networking**, so that `127.0.0.1` in a receiver address means the node.
- **The USB mount and device rule** let readsb open a dongle, including one
  plugged in after the container started. Without them the dongle is still
  seen, but readsb cannot open it. Not `--privileged`.
- Options: `--listen`, `--beast-port`, `--beast-bind` (default `127.0.0.1`),
  `--usb-sysfs`, `--verbose`. See `--help`.
- To check a dongle from inside the container: `docker exec <name> rtl_test -t`.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                         # unit tests, including a misbehaving fake upstream
.venv/bin/pre-commit run --all-files     # ruff, formatting, dead code, shared ruff config
```

CI runs both on every push and pull request. Pushing a `v*.*.*` tag builds the
arm64 image, smoke-tests it and publishes it to
`ghcr.io/offworldlabs/retina-adsb-node`.

## License

Copyright (C) 2026 Offworld Labs

This program is free software: you can redistribute it and/or modify it
under the terms of the GNU Affero General Public License as published by
the Free Software Foundation, either version 3 of the License, or (at your
option) any later version.

This program is distributed in the hope that it will be useful, but
WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero
General Public License for more details.

The full licence text is in [LICENSE](LICENSE).
