"""Phase 3, item 8: total deadline and maximum response size for ``OpenAICompatible``.

In 0.3.0, ``timeout`` was a deadline **per** socket operation: a server that sends 5
bytes every 0.4 s held the execution well beyond it (r14), and the response was read
entirely into memory whatever its size.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler

import pytest

from petri_decide import ExecutionError, OpenAICompatible, Task
from quiet_server import QuietThreadingHTTPServer

BODY = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()


def _view():
    return Task("r", "x").view("t", 1)[0]


@pytest.fixture
def server():
    behaviour = {"mode": "normal"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            mode = behaviour["mode"]
            if mode == "slow-headers":
                time.sleep(2.5)
            if mode in ("big", "big-no-length"):
                payload = b'{"choices": [{"message": {"content": "' + b"x" * 300_000 + b'"}}]}'
            else:
                payload = BODY
            self.send_response(200)
            if mode != "big-no-length":
                self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if mode == "drip":
                for i in range(0, len(payload), 5):
                    self.wfile.write(payload[i : i + 5])
                    self.wfile.flush()
                    time.sleep(0.4)
            else:
                self.wfile.write(payload)
            self.close_connection = True

        def log_message(self, *args):
            pass

    httpd = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    ).start()
    yield behaviour, f"http://127.0.0.1:{httpd.server_port}/v1"
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize("mode", ["drip", "slow-headers"])
def test_timeout_is_a_total_deadline(server, mode):
    behaviour, url = server
    behaviour["mode"] = mode
    executor = OpenAICompatible("m", base_url=url, timeout=1.0)
    start = time.perf_counter()
    with pytest.raises(ExecutionError, match=r"total deadline exceeded \(1 s\)"):
        executor(_view())
    # Bound below the server's 2.5 s (slow-headers) and the drip duration, with margin for
    # a loaded machine.
    assert time.perf_counter() - start < 2.3


@pytest.mark.parametrize("mode", ["big", "big-no-length"])
def test_response_size_is_bounded(server, mode):
    behaviour, url = server
    behaviour["mode"] = mode
    executor = OpenAICompatible("m", base_url=url, max_response_bytes=100_000)
    with pytest.raises(ExecutionError, match="response too large"):
        executor(_view())


def test_normal_response_still_works(server):
    _, url = server
    assert OpenAICompatible("m", base_url=url, timeout=5.0)(_view()) == "ok"


def test_invalid_limits_are_refused():
    with pytest.raises(ValueError, match="timeout"):
        OpenAICompatible("m", timeout=0)
    with pytest.raises(ValueError, match="max_response_bytes"):
        OpenAICompatible("m", max_response_bytes=0)


@pytest.mark.parametrize(
    "error",
    [TimeoutError("timed out"), urllib.error.URLError(TimeoutError("t"))],
)
def test_a_socket_timeout_racing_the_deadline_gives_the_deadline_message(error):
    # The socket timeout (same value) can fire just before join() returns: before 0.5.0
    # this surfaced as "unreachable server" about one time in ten under load.
    def opener(request, timeout=None):
        raise error

    executor = OpenAICompatible("m", base_url="http://127.0.0.1:9/v1", timeout=1.0)
    executor._opener = opener
    with pytest.raises(ExecutionError, match=r"total deadline exceeded \(1 s\)"):
        executor(_view())
