"""HTTP: routed on the path, answered from memory."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from retina_adsb_node.server import make_handler


class StubSelector:
    def __init__(self, ok=True):
        self.ok = ok

    def aircraft_body(self):
        return json.dumps({"now": 1.0, "aircraft": [], "source": {"selected": "none"}}).encode()

    def health(self):
        return {"ok": self.ok, "selected": "none"}


@pytest.fixture
def serve():
    servers = []

    def start(stub):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(stub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def get(url, method="GET"):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=2) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def test_aircraft_json(serve):
    status, body, headers = get(serve(StubSelector()) + "/data/aircraft.json")
    assert status == 200
    assert json.loads(body)["now"] == 1.0
    assert headers["Cache-Control"] == "no-store"


def test_a_cache_busting_query_string_still_works(serve):
    # tar1090's frontend appends ?<time> after a few unchanged polls.
    status, _, _ = get(serve(StubSelector()) + "/data/aircraft.json?1797671015")
    assert status == 200


def test_head_has_no_body(serve):
    status, body, _ = get(serve(StubSelector()) + "/data/aircraft.json", method="HEAD")
    assert status == 200
    assert body == b""


@pytest.mark.parametrize(("ok", "expected"), [(True, 200), (False, 503)])
def test_health_status(serve, ok, expected):
    status, body, _ = get(serve(StubSelector(ok)) + "/health")
    assert status == expected
    assert json.loads(body)["ok"] is ok


def test_unknown_path(serve):
    status, _, _ = get(serve(StubSelector()) + "/nope")
    assert status == 404
