"""Entry point: python -m retina_adsb_node."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import socket
import threading
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path

from . import __doc__ as PACKAGE_DOC
from .readsb import Readsb, readsb_command
from .selector import Selector, in_background
from .server import make_handler
from .settings import Settings, blah2_uses_rtl, load_settings, without_self_loops

log = logging.getLogger("retina-adsb-node")


TICK_S = 1.0


def port_free(bind: str, port: int) -> bool:
    """True if we can listen on bind:port. Checked once at startup, before our readsb holds it."""
    family = socket.AF_INET6 if ":" in bind else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((bind, port))
        except OSError:
            return False
    return True


def plan_beast(settings: Settings, bind: str, port: int) -> tuple[Settings, int | None, str | None]:
    """Decide Beast output at startup. Returns (settings, readsb's Beast port or None, host:port for /health).

    Host networking makes the Beast port the node's own. If another program on
    the node holds it, run without Beast output rather than without truth, and a
    loopback receiver on that port is that program, not a loop.
    """
    if port_free(bind, port):
        return without_self_loops(settings, port, bind), port, f"{bind}:{port}"
    note = f"Beast output off: {bind}:{port} is in use by another program"
    return replace(settings, notes=settings.notes + (note,)), None, None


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
                    "receivers": [r.connector() for r in settings.receivers],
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
    settings, beast_port, beast_out = plan_beast(settings, args.beast_bind, args.beast_port)
    for note in settings.notes:
        log.warning("config: %s", note)

    def make_command(device: str | None) -> list[str] | None:
        # readsb runs while there is something for it to read: a receiver, a dongle, or both.
        if not settings.receivers and device is None:
            return None
        return readsb_command(settings, args.readsb, args.json_dir, beast_port, args.beast_bind, device)

    readsb = Readsb(None)
    selector = Selector(
        settings,
        args.json_dir,
        readsb,
        sysfs=args.usb_sysfs,
        make_command=make_command,
        beast_out=beast_out,
        run_network=in_background,
    )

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
