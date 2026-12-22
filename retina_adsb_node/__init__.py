"""retina-adsb-node: the single source of ADS-B truth on a RETINA node.

Runs readsb on the node's local receivers (a user's own receiver and the USB
dongle), falls back to network sources when no local receiver is live, and
serves one aircraft.json for blah2-api plus a /health report. The rules, and the reasons behind each one, are in
docs/DESIGN.md.

Invariants a future editor must keep:
- Consumers are answered from memory. Nothing on a request path waits on the
  network or on readsb.
- `now` in the served payload is the time the data was true, never the time it
  was fetched or served. blah2-api computes each position's time as
  now - seen_pos.
- A source that answers empty, garbage or nothing moves selection on to the
  next one. Empty is only reported when every network source answered empty.
- The dongle is claimed only when the choice is unambiguous: exactly one RTL
  device, and blah2 not using an RTL radio. readsb runs with
  --device-type=none otherwise, so it never opens a radio we did not claim.
"""

__version__ = "0.2.0"
