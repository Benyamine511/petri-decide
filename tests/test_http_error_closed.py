"""Tests review T-RW (0.5.1): an HTTP error response is closed by ``OpenAICompatible``.

In 0.5.0, the ``HTTPError`` raised by ``urlopen`` kept its socket open until garbage
collection (``ResourceWarning: unclosed <socket.socket>`` for every 4xx/5xx answer).
"""

from __future__ import annotations

import io
import urllib.error
from email.message import Message

import pytest

from petri_decide import ExecutionError, OpenAICompatible, Task


def _view():
    return Task("r", "question").view("t", 1)[0]


@pytest.mark.parametrize("status", [401, 404, 500])
def test_http_error_body_is_closed(status):
    bodies = []

    def opener(request, timeout=None):
        body = io.BytesIO(b'{"error": {"message": "no"}}')
        bodies.append(body)
        raise urllib.error.HTTPError(request.full_url, status, "error", Message(), body)

    executor = OpenAICompatible("m", base_url="http://127.0.0.1:9/v1", opener=opener)
    with pytest.raises(ExecutionError, match=f"HTTP {status}"):
        executor(_view())
    assert bodies and all(body.closed for body in bodies)
