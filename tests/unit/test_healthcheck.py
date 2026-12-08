from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from fleetuw.healthcheck import main, probe


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200 if self.path == "/ok" else 503)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_probe_true_on_200(server: str) -> None:
    assert probe(f"{server}/ok") is True


def test_probe_false_on_503(server: str) -> None:
    assert probe(f"{server}/bad") is False


def test_probe_false_when_unreachable() -> None:
    assert probe("http://127.0.0.1:1/healthz", timeout=0.5) is False


def test_main_exit_codes(server: str) -> None:
    assert main([f"{server}/ok"]) == 0
    assert main([f"{server}/bad"]) == 1


def test_main_rejects_non_http_urls() -> None:
    assert main(["file:///etc/passwd"]) == 2
