"""Entry point: python -m retina_adsb_node."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from . import __doc__ as PACKAGE_DOC
from .readsb import Readsb, readsb_command
from .selector import Selector
from .server import make_handler
from .settings import blah2_uses_rtl, load_settings

log = logging.getLogger("retina-adsb-node")


TICK_S = 1.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=PACKAGE_DOC.split("\n\n")[0])
    parser.add_argument("--config", type=Path, default=Path("/config/config.yml"), help="merged retina-node config.yml")
    parser.add_argument("--listen", default="127.0.0.1:8079", help="HTTP host:port")
    parser.add_argument("--json-dir", type=Path, default=Path("/run/readsb"))
    parser.add_argument("--readsb", default="readsb", help="readsb binary")
    parser.add_argument("--beast-port", type=int, default=30005)
    parser.add_argument("--beast-bind", default="127.0.0.1")
    parser.add_argument(
        "--usb-sysfs", type=Path, default=Path("/sys/bus/usb/devices"), help="where to look for dongles"
    )
    parser.add_argument("--check-config", action="store_true", help="print the settings read from --config and exit")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    settings = load_settings(args.config)
    if args.check_config:
        print(
            json.dumps(
                {
                    "receiver": settings.receiver.connector() if settings.receiver else None,
                    "network": settings.network,
                    "upstreams": settings.upstreams,
                    "radius_nm": settings.radius_nm,
                    "location_set": settings.location is not None,
                    "device": settings.device,
                    "blah2_capture": settings.blah2_capture,
                    "blah2_uses_rtl": blah2_uses_rtl(settings.blah2_capture),
                    "notes": settings.notes,
                },
                indent=2,
            )
        )
        return 0
    for note in settings.notes:
        log.warning("config: %s", note)

    def make_command(device: str | None) -> list[str] | None:
        # readsb runs while there is something for it to read: a receiver, a dongle, or both.
        if settings.receiver is None and device is None:
            return None
        return readsb_command(settings, args.readsb, args.json_dir, args.beast_port, args.beast_bind, device)

    readsb = Readsb(None)
    selector = Selector(settings, args.json_dir, readsb, sysfs=args.usb_sysfs, make_command=make_command)

    host, _, port = args.listen.rpartition(":")
    server = ThreadingHTTPServer((host, int(port)), make_handler(selector))
    server.daemon_threads = True

    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(TICK_S):
            try:
                selector.tick()
            except Exception:
                log.exception("tick failed")

    threading.Thread(target=loop, name="selector", daemon=True).start()

    def shutdown(*_: object) -> None:
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    log.info("serving on http://%s:%s", host, port)
    server.serve_forever()
    readsb.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
