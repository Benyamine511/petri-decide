"""Fake OpenAI-compatible server (local): records every request received."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler

from quiet_server import QuietThreadingHTTPServer


class FakeOpenAI:
    """``/v1/chat/completions``: 401 if the key is not in ``valid_keys`` (if given),
    otherwise ``status`` (200 by default) with the ``content`` response, after ``delay``
    seconds."""

    def __init__(self, *, valid_keys=None, status=200, content="ok", delay=0.0):
        self.delay = delay
        self.valid_keys = valid_keys
        self.status = status
        self.content = content
        self.requests: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                auth = self.headers.get("Authorization")
                fake.requests.append({"path": self.path, "auth": auth, "body": body})
                if fake.delay:
                    time.sleep(fake.delay)
                key = (auth or "").removeprefix("Bearer ")
                if fake.valid_keys is not None and key not in fake.valid_keys:
                    status, payload = 401, {"error": {"message": "invalid api key"}}
                elif fake.status != 200:
                    status, payload = fake.status, {"error": {"message": "erreur serveur"}}
                else:
                    status, payload = (
                        200,
                        {
                            "id": "x",
                            "object": "chat.completion",
                            "created": 0,
                            "model": body.get("model", "m"),
                            "choices": [
                                {
                                    "index": 0,
                                    "finish_reason": "stop",
                                    "message": {"role": "assistant", "content": fake.content},
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 1,
                                "completion_tokens": 1,
                                "total_tokens": 2,
                            },
                        },
                    )
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    @property
    def auths(self):
        return [r["auth"] for r in self.requests]
