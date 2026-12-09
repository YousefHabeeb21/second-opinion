"""/healthz on HEALTH_PORT: 200 while the loop is running and flushes succeed, 503 otherwise."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class Health:
    def __init__(self, commit_seconds: int) -> None:
        self.started = time.monotonic()
        self.last_loop = time.monotonic()
        self.last_flush_ok = time.monotonic()
        self.stale_after = max(3 * commit_seconds, 60)
        self.info: dict[str, Any] = {}

    def healthy(self) -> bool:
        now = time.monotonic()
        return now - self.last_loop < 30 and now - self.last_flush_ok < self.stale_after


def serve(health: Health, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/healthz":
                self.send_error(404)
                return
            ok = health.healthy()
            body = json.dumps({"healthy": ok, **health.info}).encode()
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:  # keep access logs out of the JSON log stream
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
