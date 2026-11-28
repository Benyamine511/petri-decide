"""Local HTTP servers of the tests that stay quiet when a client hangs up (Tests T-NOISE).

The deadline and size tests cut the connection on purpose: the standard server then
prints a ``BrokenPipeError`` / ``ConnectionResetError`` traceback on stderr, which
pollutes the output of a green suite. Any other error is still printed.
"""

from __future__ import annotations

import sys
from http.server import HTTPServer
from socketserver import ThreadingMixIn
from typing import Any

__all__ = ["QuietHTTPServer", "QuietThreadingHTTPServer"]

_HANG_UPS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class QuietHTTPServer(HTTPServer):
    """``HTTPServer`` that ignores the disconnections of its clients."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], _HANG_UPS):
            return
        super().handle_error(request, client_address)


class QuietThreadingHTTPServer(ThreadingMixIn, QuietHTTPServer):
    """``ThreadingHTTPServer`` that ignores the disconnections of its clients."""

    daemon_threads = True
