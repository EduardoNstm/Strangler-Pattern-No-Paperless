"""Autoteste do plugin de observabilidade. Não precisa de Docker.

Fora de ``testpaths``; rode com ``pytest test_observability.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

import pytest

import observability


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        status = 404 if self.path.startswith("/api/documents/999") else 200
        body = b"<html><body>ok</body></html>"
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture()
def local_url():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _mine(request) -> list[dict]:
    return [c for c in observability._calls if c["test"] == request.node.nodeid]


def test_endpoint_drops_query_and_collapses_ids() -> None:
    url = "http://h:1/api/documents/42/?query=segredo&token=abc"
    assert observability.endpoint("get", url) == "GET /api/documents/{id}/"


def test_probe_target_never_exposes_arguments() -> None:
    cmd = ["docker", "compose", "--env-file", ".env", "-f", "c.yml", "exec", "-T",
           "paperless", "python3", "manage.py", "shell", "-c", "set_password('S3nha')"]
    assert observability._probe_target(cmd) == "compose exec paperless python3"
    cmd = ["docker", "compose", "exec", "-T", "-e", "TOKEN=s3gredo", "-e", "NOME",
           "paperless", "python", "-"]
    assert observability._probe_target(cmd) == "compose exec paperless python"


def test_summary_counts_errors_and_percentiles() -> None:
    calls = [
        {"kind": "http_api", "target": "GET /x", "status": s, "duration_ms": d}
        for s, d in [(200, 10), (200, 20), (404, 30), (500, 40), (None, 50)]
    ]
    (row,) = observability.summarize(calls)
    assert (row["count"], row["errors"], row["http_4xx"]) == (5, 2, 1)
    assert (row["p50_ms"], row["p95_ms"], row["max_ms"]) == (30, 50, 50)


def test_subprocess_is_timed_and_logged(request) -> None:
    subprocess.run([sys.executable, "-c", "import sys; sys.exit(3)"], check=False)

    (call,) = _mine(request)
    assert (call["kind"], call["status"]) == ("probe", 3)
    assert observability.is_error(call) and call["duration_ms"] > 0

    lines = observability.LOG_FILE.read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[-1])
    assert event["event"] == "probe" and event["test"] == request.node.nodeid
    assert event["run_id"] == observability.RUN_ID


def test_playwright_browser_and_api_calls_are_timed(request, local_url) -> None:
    pytest.importorskip("playwright")
    try:
        page = request.getfixturevalue("page")
    except Exception as exc:  # browser binary or system libraries missing
        pytest.skip(f"Chromium indisponível: {type(exc).__name__}")

    page.goto(f"{local_url}/documents?query=segredo")
    assert page.request.get(f"{local_url}/api/documents/999/").status == 404
    page.context.close()  # flush pending requestfinished events

    calls = {(c["kind"], c["target"]): c for c in _mine(request)}
    browser = calls[("http_browser", "GET /documents")]
    api = calls[("http_api", "GET /api/documents/{id}/")]
    assert browser["status"] == 200 and browser["duration_ms"] >= 0
    assert "ttfb_ms" in browser
    assert api["status"] == 404 and not observability.is_error(api)
    assert "segredo" not in json.dumps(list(calls.values()))
