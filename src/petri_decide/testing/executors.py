"""Contract of the model executors, against a local OpenAI-compatible server."""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, ClassVar

from ..errors import ExecutionError
from ..execution.builtin import Executor
from ..execution.egress import sends_to_llm
from ..execution.task import Task
from ..routing.labels import describe_component
from ._base import CANARY, SYNTHETIC_REQUEST, Contract, check, check_equal

__all__ = ["LLMExecutorContract", "LocalModelServer"]

API_KEY = f"sk-synthetic-{CANARY}-key"
"""Synthetic API key sent to the local server: it must never appear in an error."""


class LocalModelServer:
    """Local OpenAI-compatible ``/v1/chat/completions`` server (loopback only), scripted.

    Args:
        status: HTTP status of the answers (200: a chat completion).
        content: text of the model answer.
        delay: seconds before answering (deadline checks).
        raw: body sent as is instead of a chat completion (malformed answers).
        padding: bytes added to the answer content (size bound checks).
    """

    def __init__(
        self,
        *,
        status: int = 200,
        content: str = "synthetic answer",
        delay: float = 0.0,
        raw: bytes | None = None,
        padding: int = 0,
    ) -> None:
        self.status, self.content, self.delay = status, content, delay
        self.raw, self.padding = raw, padding
        self.requests: list[dict[str, Any]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                server.requests.append(
                    {"path": self.path, "auth": self.headers.get("Authorization"), "body": body}
                )
                if server.delay:
                    time.sleep(server.delay)
                payload = server._answer(body)
                try:
                    self.send_response(server.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    pass  # the client gave up (deadline): nothing to answer

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._http.daemon_threads = True
        self._thread = threading.Thread(target=self._http.serve_forever, daemon=True)

    def _answer(self, body: dict[str, Any]) -> bytes:
        if self.raw is not None:
            return self.raw
        if self.status != 200:
            return json.dumps({"error": {"message": "synthetic server error"}}).encode()
        content = self.content + "x" * self.padding
        return json.dumps(
            {
                "id": "synthetic",
                "object": "chat.completion",
                "created": 0,
                "model": body.get("model", "synthetic"),
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        ).encode()

    @property
    def url(self) -> str:
        """Base URL of the server, with ``/v1``."""
        return f"http://127.0.0.1:{self._http.server_address[1]}/v1"

    def __enter__(self) -> LocalModelServer:
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._http.shutdown()
        self._http.server_close()


def _closed_port_url() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"


class LLMExecutorContract(Contract):
    """Contract of an executor that sends to a model over the OpenAI-compatible API.

    Implement :meth:`make_executor` to point your executor at ``base_url`` (a local
    server run by the contract). The checks cover: one execution = one request and one
    counted call, the deadline, error mapping to ``ExecutionError`` without the key or the
    prompt in the message, no hidden retry, malformed and oversized answers, and the
    settings read by the production-strict profile. Set ``bounds_response_size = False``
    for an executor that cannot bound the size of an answer (the check is then skipped,
    visibly).
    """

    model: ClassVar[str] = "synthetic-model-2024-01-01"
    bounds_response_size: ClassVar[bool] = True

    def make_executor(
        self,
        base_url: str,
        *,
        model: str,
        api_key: str,
        timeout: float,
        max_tokens: int,
        max_response_bytes: int,
    ) -> Executor:
        """The executor to check, pointed at ``base_url`` with these settings."""
        raise NotImplementedError("make_executor(base_url, ...) returns the executor to check")

    def _executor(self, base_url: str, *, timeout: float = 10.0) -> Executor:
        return self.make_executor(
            base_url,
            model=self.model,
            api_key=API_KEY,
            timeout=timeout,
            max_tokens=64,
            max_response_bytes=64 * 1024,
        )

    @staticmethod
    def _view() -> Any:
        return Task("conformance-run", SYNTHETIC_REQUEST).view("run_llm", 1)

    def _fails(self, executor: Executor) -> ExecutionError:
        view, _ = self._view()
        try:
            executor(view)
        except ExecutionError as error:
            text = f"{error} {error!r}"
            check(API_KEY not in text and CANARY not in text, text)
            return error
        raise AssertionError("the execution did not fail with an ExecutionError")

    def test_declares_that_it_sends_to_a_model(self) -> None:
        check(
            sends_to_llm(self._executor("http://127.0.0.1:9/v1")),
            'sends_to_llm(self._executor("http://127.0.0.1:9/v1"))',
        )

    def test_the_settings_of_the_strict_profile_are_readable(self) -> None:
        from ..profiles import _executor_findings

        check_equal(_executor_findings({"model": self._executor("http://127.0.0.1:9/v1")}), [])

    def test_no_secret_in_repr_or_description(self) -> None:
        executor = self._executor("http://127.0.0.1:9/v1")
        check(API_KEY not in repr(executor), "API_KEY not in repr(executor)")
        check(
            API_KEY not in json.dumps(describe_component(executor), default=str),
            "API_KEY not in json.dumps(describe_component(executor), default=str)",
        )

    def test_one_execution_is_one_request_and_one_counted_call(self) -> None:
        with LocalModelServer() as server:
            view, counter = self._view()
            output = self._executor(server.url)(view)
        check("synthetic answer" in str(output), '"synthetic answer" in str(output)')
        check(
            counter.used == 1 and len(server.requests) == 1,
            "counter.used == 1 and len(server.requests) == 1",
        )
        body = server.requests[0]["body"]
        check(64 in (body.get("max_tokens"), body.get("max_completion_tokens")), body)
        check_equal(server.requests[0]["auth"], f"Bearer {API_KEY}")

    def test_the_deadline_is_honoured(self) -> None:
        with LocalModelServer(delay=5.0) as server:
            executor = self._executor(server.url, timeout=0.5)
            started = time.monotonic()
            self._fails(executor)
            check(time.monotonic() - started < 3.0, "time.monotonic() - started < 3.0")

    def test_server_errors_are_execution_errors_without_hidden_retry(self) -> None:
        for status in (400, 401, 429, 500, 503):
            with LocalModelServer(status=status) as server:
                self._fails(self._executor(server.url))
            check(len(server.requests) == 1, (status, len(server.requests)))

    def test_a_malformed_answer_is_an_execution_error(self) -> None:
        with LocalModelServer(raw=b"not json at all") as server:
            self._fails(self._executor(server.url))

    def test_an_oversized_answer_is_refused(self) -> None:
        if not self.bounds_response_size:
            self.skip("executor declared without a response size bound")
        with LocalModelServer(padding=256 * 1024) as server:
            self._fails(self._executor(server.url))

    def test_an_unreachable_server_is_an_execution_error(self) -> None:
        self._fails(self._executor(_closed_port_url(), timeout=2.0))
