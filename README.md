# retina-adsb-node

The single source of ADS-B truth on a RETINA node.

It decodes the node's local receivers: a USB RTL-SDR dongle when one is
plugged in, an external receiver the user already has, or both. It falls back
to network sources (adsb.retina.fm, then api.adsb.lol) when no local receiver
is live. It publishes one `aircraft.json` that blah2-api matches radar
detections against. Its status always says which source is in use, or that
there is none.

The tar1090 map reads this container's Beast output and shows only what the
local receivers hear.

The design, and the reason for each rule, is in [docs/DESIGN.md](docs/DESIGN.md).

## Status

**v0.1:** an external receiver plus the two network sources. That is the same
set of sources a node has today. The USB dongle comes next.

## What it serves

| Endpoint | What |
|---|---|
| `GET /data/aircraft.json` | readsb-format aircraft for blah2-api, plus a `source` block saying where they came from. Query strings are ignored. |
| `GET /health` | Which source is in use and why, and the state of every source. HTTP 200 while serving (or while every source agrees the sky is empty), 503 otherwise. |
| TCP 30005 | Beast output from readsb: only what the local receivers heard. |

HTTP listens on `127.0.0.1:8079` by default.

## Configuration

It reads the node's merged `config.yml`, mounted read-only at
`/config/config.yml`. A change takes effect when the container restarts.

```yaml
location:
  rx: { latitude: 51.47, longitude: -0.45 }   # needed for the network sources

adsb:
  receiver: ""      # external receiver "host,port,protocol", e.g. "192.168.1.50,30005,beast_in"
  network: true     # use the network sources when no local receiver is live
  upstreams: ["https://adsb.retina.fm", "https://api.adsb.lol"]
  radius_nm: 40
```

- **Without an `adsb:` block**, today's `tar1090:` settings are read instead.
- **A bad value never stops the container.** It is ignored, and the reason
  appears in `/health` under `notes`.

To print what a config resolves to:

```bash
python retina_adsb_node.py --check-config --config /path/to/config.yml
```

## Running

```bash
docker run --network host -v /data/retina-node/config/config.yml:/config/config.yml:ro \
  --tmpfs /run/readsb ghcr.io/offworldlabs/retina-adsb-node:<tag>
```

Use host networking, so that `127.0.0.1` in a receiver address means the node.
Options: `--listen`, `--beast-port`, `--beast-bind` (default `127.0.0.1`),
`--verbose`. See `--help`.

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
