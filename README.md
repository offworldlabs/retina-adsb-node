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

## Status

Design stage. No code yet. Read the design in [docs/DESIGN.md](docs/DESIGN.md).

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
