from __future__ import annotations

import hmac
import json
import logging
import os
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

SERVICE_NAME = os.getenv("SERVICE_NAME", "template")
PORT = int(os.getenv("SERVICE_PORT", "8080"))
TOKEN = os.getenv("SERVICE_DEV_TOKEN", "")
logger = logging.getLogger(SERVICE_NAME)


def _json_bytes(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


class ServiceHandler(BaseHTTPRequestHandler):
    server_version = f"{SERVICE_NAME}/1.0"
    sys_version = ""

    def log_message(self, fmt: str, *args: object) -> None:
        logger.info("%s %s", self.command, self.path)

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        presented = self.headers.get("Authorization", "")
        expected = f"Bearer {TOKEN}"
        return bool(TOKEN) and hmac.compare_digest(presented, expected)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "service": SERVICE_NAME})
            return
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        self._send_json(404, {"error": "not_found"})


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if not TOKEN:
        logger.warning("SERVICE_DEV_TOKEN vazio: todas as rotas autenticadas respondem 401")
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), ServiceHandler)
    logger.info("%s escutando em 0.0.0.0:%s", SERVICE_NAME, PORT)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
