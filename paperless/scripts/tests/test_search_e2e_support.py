"""Corpus and real loopback proxy mechanics; no OCR/SEARCH success is inferred."""
# ruff: noqa: INP001

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SUPPORT = Path(__file__).resolve().parents[2] / "tests/integration/support"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class SearchE2ESupportTests(unittest.TestCase):
    def test_corpus_is_small_deterministic_parseable_and_scan_has_no_text_layer(self):
        import pikepdf

        with mock.patch.dict(sys.modules):
            load("ocr_e2e_runtime")
            load("ocr_e2e_worker")
            load("ocr_e2e_real_worker")
            corpus = load("search_e2e_common")
        text = corpus.text_pdf("BIBLIOTECA DOCUMENTO CENTRAL capstonesynthetic")
        scan = corpus.scanned_pdf("a" * 32)
        self.assertEqual(
            text,
            corpus.text_pdf("BIBLIOTECA DOCUMENTO CENTRAL capstonesynthetic"),
        )
        self.assertEqual(scan, corpus.scanned_pdf("a" * 32))
        self.assertNotEqual(scan, corpus.scanned_pdf("b" * 32))
        for payload in (text, scan):
            self.assertLess(len(payload), 100_000)
            with pikepdf.Pdf.open(io.BytesIO(payload)) as pdf:
                self.assertEqual(len(pdf.pages), 1)
                self.assertEqual(pdf.check_pdf_syntax(), [])
        with pikepdf.Pdf.open(io.BytesIO(text)) as pdf:
            self.assertIn(b"BIBLIOTECA", pdf.pages[0].Contents.read_bytes())
            self.assertIn("/Font", pdf.pages[0].Resources)
        with pikepdf.Pdf.open(io.BytesIO(scan)) as pdf:
            self.assertNotIn("/Font", pdf.pages[0].Resources)
            self.assertNotIn(b"BT", pdf.pages[0].Contents.read_bytes())
            image = pdf.pages[0].Resources.XObject.Im0
            self.assertEqual(str(image.Subtype), "/Image")
            self.assertEqual((image.Width, image.Height), (2400, 1100))
        self.assertNotIn(b"BIBLIOTECA", scan)

    def test_poll_has_an_explicit_deadline_and_returns_only_when_condition_is_met(self):
        with mock.patch.dict(sys.modules):
            runtime = load("ocr_e2e_runtime")
            load("ocr_e2e_worker")
            load("ocr_e2e_real_worker")
            common = load("search_e2e_common")
        with mock.patch.object(common.time, "sleep"):
            self.assertEqual(
                common.poll(mock.Mock(side_effect=[None, "ack"]), "NO_ACK", timeout=1),
                "ack",
            )
        with (
            mock.patch.object(common.time, "monotonic", side_effect=[0, 0.1, 0.2, 1.1]),
            mock.patch.object(common.time, "sleep"),
            self.assertRaisesRegex(runtime.CheckFailed, "NO_ACK"),
        ):
            common.poll(lambda: False, "NO_ACK", timeout=1)

    def test_fault_proxy_forwards_real_bytes_and_failures_do_not_fabricate_results(
        self,
    ):
        with mock.patch.dict(sys.modules):
            proxy = load("search_fault_proxy")
        observed = []

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                observed.append(
                    (
                        body,
                        self.headers.get("Authorization"),
                        self.headers.get("X-Request-ID"),
                    ),
                )
                self.send_response(207)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        gateway = ThreadingHTTPServer(("127.0.0.1", 0), proxy.Proxy)
        threads = [
            threading.Thread(target=server.serve_forever, daemon=True)
            for server in (upstream, gateway)
        ]
        connection_type = http.client.HTTPConnection
        for thread in threads:
            thread.start()

        def request(method, path, payload, *, control=False):
            connection = connection_type("127.0.0.1", gateway.server_port, timeout=3)
            try:
                connection.request(
                    method,
                    path,
                    body=payload,
                    headers={
                        "Authorization": "Bearer upstream-test-token",
                        "X-Request-ID": "test-request-id",
                        **({"X-E2E-Control": "control-test-token"} if control else {}),
                    },
                )
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()

        def connect_upstream(host, port, **kwargs):
            self.assertEqual((host, port), ("search-service", 8000))
            return connection_type("127.0.0.1", upstream.server_port, **kwargs)

        try:
            with (
                mock.patch.dict(os.environ, E2E_CONTROL_TOKEN="control-test-token"),
                mock.patch.object(
                    proxy.http.client,
                    "HTTPConnection",
                    side_effect=connect_upstream,
                ),
            ):
                self.assertEqual(
                    request("POST", "/internal/v1/search", b'{"synthetic":true}'),
                    (207, b'{"synthetic":true}'),
                )
                self.assertEqual(
                    observed[0],
                    (
                        b'{"synthetic":true}',
                        "Bearer upstream-test-token",
                        "test-request-id",
                    ),
                )
                self.assertEqual(
                    request("PUT", "/__fault", b'{"mode":"error"}')[0],
                    403,
                )
                for mode, expected in (("unavailable", 503), ("error", 500)):
                    self.assertEqual(
                        request(
                            "PUT",
                            "/__fault",
                            json.dumps({"mode": mode}).encode(),
                            control=True,
                        )[0],
                        204,
                    )
                    self.assertEqual(
                        request("POST", "/internal/v1/search", b"{}"),
                        (expected, b""),
                    )
                self.assertEqual(len(observed), 1)
                self.assertEqual(
                    request("PUT", "/__fault", b'{"mode":"credential"}', control=True)[
                        0
                    ],
                    204,
                )
                self.assertEqual(request("POST", "/internal/v1/search", b"{}")[0], 207)
                self.assertEqual(observed[-1][1], "Bearer invalid-test-credential")
        finally:
            for server in (gateway, upstream):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
