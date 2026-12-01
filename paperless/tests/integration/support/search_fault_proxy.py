"""Isolated HTTP fault injection. Successful traffic always reaches real SEARCH."""
# ruff: noqa: INP001

import http.client
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

MODE = "healthy"
LOCK = threading.Lock()
EVENTS = []


class Proxy(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # Never log tokens, query strings or document bodies.
        pass

    def respond(self, status, body=b"", headers=None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            if name.lower() not in {
                "content-length",
                "connection",
                "transfer-encoding",
            }:
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def handle_request(self):
        global MODE
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.path == "/__ready":
            self.respond(200)
            return
        if self.path in {"/__fault", "/__stats"}:
            if self.headers.get("X-E2E-Control") != os.environ["E2E_CONTROL_TOKEN"]:
                self.respond(403)
                return
            if self.path == "/__stats":
                with LOCK:
                    snapshot = list(EVENTS)
                self.respond(
                    200,
                    json.dumps(snapshot).encode(),
                    {"Content-Type": "application/json"},
                )
                return
            mode = json.loads(body).get("mode")
            if mode not in {"healthy", "unavailable", "timeout", "credential", "error"}:
                self.respond(400)
                return
            with LOCK:
                MODE = mode
            self.respond(204)
            return
        with LOCK:
            mode = MODE
            EVENTS.append(
                {
                    "operation": self.command,
                    "path": self.path.split("?")[0],
                    "request_id": self.headers.get("X-Request-ID"),
                    "mode": mode,
                },
            )
            del EVENTS[:-2000]
        if mode in {"unavailable", "error"}:
            self.respond(503 if mode == "unavailable" else 500)
            return
        if mode == "timeout":
            time.sleep(8)  # Deliberate injected I/O timeout, not test synchronization.
            self.respond(504)
            return
        headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() not in {"host", "connection"}
        }
        if mode == "credential":
            headers["Authorization"] = "Bearer invalid-test-credential"
        connection = http.client.HTTPConnection("search-service", 8000, timeout=10)
        try:
            connection.request(self.command, self.path, body=body, headers=headers)
            response = connection.getresponse()
            self.respond(response.status, response.read(), dict(response.getheaders()))
        except OSError:
            self.respond(503)
        finally:
            connection.close()

    do_GET = handle_request
    do_PUT = handle_request
    do_POST = handle_request
    do_DELETE = handle_request


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Proxy).serve_forever()
