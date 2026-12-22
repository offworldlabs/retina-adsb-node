"""HTTP: serve aircraft.json and /health from memory."""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

from . import __version__
from .selector import Selector

log = logging.getLogger("retina-adsb-node")


def make_handler(selector: Selector):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"retina-adsb-node/{__version__}"

        def _send(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self) -> None:
            # Routed on the path alone: tar1090-style clients append ?<time>.
            path = urlsplit(self.path).path
            if path == "/data/aircraft.json":
                self._send(200, selector.aircraft_body())
            elif path == "/health":
                health = selector.health()
                self._send(200 if health.get("ok") else 503, json.dumps(health).encode())
            else:
                self._send(404, b'{"error": "not found"}')

        do_HEAD = do_GET

        def log_message(self, format: str, *args) -> None:
            log.debug("%s %s", self.address_string(), format % args)

    return Handler
