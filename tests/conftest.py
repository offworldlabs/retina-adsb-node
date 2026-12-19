"""A fake adsb.lol-style upstream that can misbehave on demand."""

import json
import socket
import struct
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


def v2(aircraft, now_ms=None):
    """An adsb.lol v2 envelope."""
    return {
        "ac": aircraft,
        "msg": "No error",
        "now": now_ms if now_ms is not None else time.time() * 1000,
        "total": len(aircraft),
    }


AIRCRAFT = [{"hex": "a1b2c3", "lat": 51.5, "lon": -0.1, "seen_pos": 0.4, "alt_baro": 30000}]


class FakeUpstream:
    """Serves /<name>/v2/... with a behaviour chosen per name.

    Behaviours: ("json", dict), ("status", code[, headers]), ("hang", seconds),
    ("reset",), ("drip", seconds_per_byte), ("raw", bytes).
    """

    def __init__(self):
        self.behaviours = {}
        self.hits = Counter()
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path.strip("/").split("/")[0]
                upstream.hits[name] += 1
                kind, *args = upstream.behaviours.get(name, ("status", 404))
                if kind == "hang":
                    time.sleep(args[0])
                    return
                if kind == "status":
                    self.send_response(args[0])
                    for header, value in (args[1] if len(args) > 1 else {}).items():
                        self.send_header(header, value)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps(args[0]).encode() if kind == "json" else b'{"ac": [], "now": 0}' * 50
                if kind == "raw":
                    body = args[0]
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if kind == "reset":
                    self.wfile.write(body[:10])
                    self.wfile.flush()
                    # SO_LINGER 0 makes close() send a RST mid-body.
                    self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    self.connection.close()
                    return
                if kind == "drip":
                    for byte in body:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        time.sleep(args[0])
                    return
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def base(self, name):
        return f"http://127.0.0.1:{self.server.server_port}/{name}"


@pytest.fixture
def upstream():
    fake = FakeUpstream()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()
