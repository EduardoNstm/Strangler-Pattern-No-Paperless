"""Focused unit tests: real ACL/HTTPX, simulated Paperless imports and transport.

Runs without a Paperless checkout or native OCR tools. Import stand-ins are
scoped to a private module; the normal Paperless integration tests are separate.
"""

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[3]
PREFIX = "PAPERLESS_OCR_ACL_"


def load_parser():
    modules = {
        name: ModuleType(name)
        for name in (
            "celery",
            "django",
            "django.conf",
            "documents",
            "documents.parsers",
            "paperless",
            "paperless.config",
            "paperless.parsers",
            "paperless.parsers.utils",
        )
    }
    modules["celery"].current_task = None
    modules["django.conf"].settings = SimpleNamespace()
    modules["documents.parsers"].ParseError = RuntimeError

    def unused(*args, **kwargs):
        raise AssertionError("Native Paperless helpers are outside these unit tests")

    modules["documents.parsers"].make_thumbnail_from_pdf = unused
    modules["paperless.config"].OcrConfig = unused
    modules["paperless.parsers.utils"].extract_pdf_metadata = unused
    modules["paperless.parsers.utils"].get_page_count_for_pdf = unused
    package = ModuleType("_ocr_acl_limits_under_test")
    package.__path__ = [str(ROOT / "packages/paperless-ocr-acl/src/paperless_ocr_acl")]
    modules[package.__name__] = package
    spec = importlib.util.spec_from_file_location(
        "_ocr_acl_limits_under_test.parser",
        ROOT / "packages/paperless-ocr-acl/src/paperless_ocr_acl/parser.py",
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict("sys.modules", modules):
        spec.loader.exec_module(module)
        module._client_module = sys.modules[module.RemoteOCRClient.__module__]
        module._comparison_module = sys.modules[module.request_data.__module__]
        module._circuit_module = sys.modules[module._client_module.endpoint_circuit.__module__]
    return module


acl = load_parser()


class BodyStream(httpx.AsyncByteStream):
    def __init__(self, *parts):
        self.parts = parts
        self.pulled = 0
        self.closed = False

    async def __aiter__(self):
        for part in self.parts:
            self.pulled += 1
            yield part

    async def aclose(self):
        self.closed = True


class ACLLimitsTests(unittest.TestCase):
    def setUp(self):
        acl._circuit_module._REGISTRY.clear()
        directory = tempfile.TemporaryDirectory(prefix="ocr-acl-limits-")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        acl.settings.SCRATCH_DIR = self.base
        fixtures = ROOT / "services/ocr-mock/tests/fixtures"
        self.source = self.base / "input.pdf"
        self.source.write_bytes((fixtures / "digital.pdf").read_bytes())
        self.output = (fixtures / "mixed.pdf").read_bytes()
        self.assertGreater(len(self.output), self.source.stat().st_size)
        self.requests = []
        self.responses = []
        self.handler = None
        self.expiry = "2099-01-01T00:00:00Z"
        self.acceptance = {
            "contract_version": "1",
            "operation_id": "limits-test",
            "status": "accepted",
            "expires_at": self.expiry,
        }
        self.result = dict(
            self.acceptance,
            status="completed",
            text="ação café",
            page_count=2,
            artifacts=[
                {
                    "id": "archive-pdf",
                    "media_type": "application/pdf",
                    "size_bytes": len(self.output),
                    "sha256": hashlib.sha256(self.output).hexdigest(),
                    "expires_at": self.expiry,
                }
            ],
        )
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    PREFIX + "ENDPOINT": "http://ocr.test",
                    PREFIX + "API_TOKEN": "test-token",
                    PREFIX + "TIMEOUT_SECONDS": "5",
                    PREFIX + "REQUEST_TIMEOUT_SECONDS": "5",
                    PREFIX + "MAX_RETRIES": "2",
                    PREFIX + "MAX_DOCUMENT_BYTES": str(self.source.stat().st_size),
                    PREFIX + "MAX_ARTIFACT_BYTES": str(len(self.output)),
                    PREFIX + "MAX_RESPONSE_BYTES": "1048576",
                },
            )
        )
        self.enterContext(
            patch.object(
                acl,
                "OcrConfig",
                return_value=SimpleNamespace(
                    mode="auto",
                    output_type="pdf",
                    language="eng",
                    pages=None,
                    clean="none",
                    deskew=False,
                    rotate=False,
                    image_dpi=None,
                    max_image_pixel=None,
                    user_args=None,
                ),
            )
        )
        original_client = httpx.AsyncClient

        def make_client(**kwargs):
            self.client = original_client(
                transport=httpx.MockTransport(self.respond), **kwargs
            )
            return self.client

        self.enterContext(
            patch.object(acl.httpx, "AsyncClient", side_effect=make_client)
        )

    def respond(self, request):
        self.requests.append(request)
        self.assertEqual(request.headers["Accept-Encoding"], "identity")
        response = self.handler(request) if self.handler else None
        if response is None:
            if request.method == "POST":
                response = httpx.Response(202, json=self.acceptance)
            elif "/artifacts/" in request.url.path:
                response = self.artifact_response(content=self.output)
            else:
                response = httpx.Response(200, json=self.result)
        self.responses.append(response)
        return response

    def artifact_response(self, *, stream=None, content=None, headers=None):
        return httpx.Response(
            200,
            stream=stream,
            content=content,
            headers={
                "Content-Type": "application/pdf",
                "Content-Length": str(len(self.output)),
                "Digest": "sha-256=" + self.result["artifacts"][0]["sha256"],
                **(headers or {}),
            },
        )

    def assert_failure(self, expected_code):
        original = self.source.read_bytes()
        with acl.ACLDocumentParser() as parser:
            with self.assertRaises(acl.OCRACLParseError) as caught:
                parser.parse(self.source, "application/pdf")
            self.assertEqual(caught.exception.code, expected_code)
            self.assertEqual(list(parser.tempdir.iterdir()), [])
            self.assertIsNone(parser.archive_path)
            self.assertEqual(parser.text, "")
            self.assertIsNone(parser.page_count)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertTrue(all(response.is_closed for response in self.responses))
        if self.requests:
            self.assertTrue(self.client.is_closed)

    def test_cancelled_status_is_a_typed_error_without_retry_artifact_or_fallback(self):
        for diagnostic in (None, {"code": "CANCELLED"}, {"code": "INTERNAL"}):
            with self.subTest(diagnostic=diagnostic):
                self.requests.clear()
                self.responses.clear()
                self.result.update(status="cancelled", error=diagnostic)
                self.assert_failure("cancelled")
                self.assertEqual([request.method for request in self.requests], ["POST", "GET"])

    def test_recovery_errors_map_to_typed_terminal_errors(self):
        for code in ("INTERRUPTED", "STORAGE_ERROR"):
            with self.subTest(code=code):
                self.requests.clear()
                self.responses.clear()
                self.result.update(status="failed", error={"code": code, "retryable": True})
                self.assert_failure(code.lower())
                self.assertEqual([request.method for request in self.requests], ["POST", "GET"])

    def test_valid_artifact_larger_than_input_is_accepted_at_output_limit(self):
        with acl.ACLDocumentParser() as parser:
            parser.parse(self.source, "application/pdf")
            self.assertEqual(parser.archive_path.read_bytes(), self.output)
            self.assertEqual(parser.text, "ação café")
            self.assertEqual(
                [p.name for p in parser.tempdir.iterdir()], ["archive.pdf"]
            )
        self.assertTrue(self.client.is_closed)

    def test_input_limit_still_rejects_before_network(self):
        os.environ[PREFIX + "MAX_DOCUMENT_BYTES"] = str(self.source.stat().st_size - 1)
        self.assert_failure("document_too_large")
        self.assertEqual(self.requests, [])

    def test_advertised_output_over_limit_is_rejected_before_download(self):
        os.environ[PREFIX + "MAX_ARTIFACT_BYTES"] = str(len(self.output) - 1)
        os.environ[PREFIX + "MAX_DOCUMENT_BYTES"] = str(len(self.output) * 2)
        self.assert_failure("artifact_too_large")
        self.assertEqual(len(self.requests), 2)

    def test_stream_stops_at_first_chunk_above_output_limit(self):
        stream = BodyStream(self.output[:10], self.output[10:] + b"x", b"must not read")
        self.handler = lambda request: (
            self.artifact_response(stream=stream)
            if "/artifacts/" in request.url.path
            else None
        )
        self.assert_failure("artifact_too_large")
        self.assertEqual(stream.pulled, 2)
        self.assertTrue(stream.closed)
        self.assertEqual(len(self.requests), 3)

    def test_actual_output_cannot_exceed_announced_size_below_configured_limit(self):
        os.environ[PREFIX + "MAX_ARTIFACT_BYTES"] = str(len(self.output) + 10)
        stream = BodyStream(self.output, b"x", b"must not read")
        self.handler = lambda request: (
            self.artifact_response(stream=stream)
            if "/artifacts/" in request.url.path
            else None
        )
        self.assert_failure("invalid_artifact")
        self.assertEqual(stream.pulled, 2)
        self.assertTrue(stream.closed)

    def test_artifact_integrity_checks_remain_independent_of_input_limit(self):
        for corruption in ("sha256", "digest", "mime", "signature", "short"):
            with self.subTest(corruption=corruption):
                self.result["artifacts"][0]["sha256"] = hashlib.sha256(
                    self.output
                ).hexdigest()
                payload = self.output
                headers = {}
                if corruption == "sha256":
                    payload = payload[:-1] + b"X"
                elif corruption == "digest":
                    headers["Digest"] = "sha-256=" + "0" * 64
                elif corruption == "mime":
                    headers["Content-Type"] = "text/plain"
                elif corruption == "signature":
                    payload = b"WRONG" + payload[5:]
                    self.result["artifacts"][0]["sha256"] = hashlib.sha256(
                        payload
                    ).hexdigest()
                else:
                    payload = payload[:-1]
                stream = BodyStream(payload[:10], payload[10:])
                self.handler = lambda request, stream=stream, headers=headers: (
                    self.artifact_response(stream=stream, headers=headers)
                    if "/artifacts/" in request.url.path
                    else None
                )
                before = len(self.requests)
                self.assert_failure("invalid_artifact")
                self.assertEqual(len(self.requests) - before, 3)
                self.assertTrue(stream.closed)

    def test_artifact_headers_are_checked_before_pulling_the_body(self):
        for value, code in (
            (str(len(self.output) + 1), "artifact_too_large"),
            (str(len(self.output) - 1), "invalid_artifact"),
            ("-1", "invalid_artifact"),
            ("bad", "invalid_artifact"),
        ):
            with self.subTest(content_length=value):
                stream = BodyStream(self.output, b"must not read")
                self.handler = lambda request, stream=stream, value=value: (
                    self.artifact_response(
                        stream=stream, headers={"Content-Length": value}
                    )
                    if "/artifacts/" in request.url.path
                    else None
                )
                self.assert_failure(code)
                self.assertEqual(stream.pulled, 0)
                self.assertTrue(stream.closed)

    def test_json_at_exact_byte_limit_preserves_unicode(self):
        payload = json.dumps(self.result, ensure_ascii=False).encode("utf-8")
        os.environ[PREFIX + "MAX_RESPONSE_BYTES"] = str(len(payload))
        stream = BodyStream(payload[:11], payload[11:])
        self.handler = lambda request: (
            httpx.Response(
                200, stream=stream, headers={"Content-Length": str(len(payload))}
            )
            if request.method == "GET" and "/artifacts/" not in request.url.path
            else None
        )
        with acl.ACLDocumentParser() as parser:
            parser.parse(self.source, "application/pdf")
            self.assertEqual(parser.text, self.result["text"])
        self.assertTrue(stream.closed)

    def test_oversized_json_and_text_bodies_stop_without_retry(self):
        for stage in ("submit", "poll", "submit_error", "artifact_error"):
            for headers in (
                {},
                {"Content-Length": "1"},
                {"Content-Length": "2048"},
                {"Content-Length": "9" * 5000},
            ):
                with self.subTest(stage=stage, headers=tuple(headers.values())):
                    os.environ[PREFIX + "MAX_RESPONSE_BYTES"] = "1024"
                    stream = BodyStream(b"x" * 1024, b"x", b"must not read")

                    def respond(request, stage=stage, stream=stream, headers=headers):
                        match = (
                            request.method == "POST"
                            if stage.startswith("submit")
                            else request.method == "GET"
                            and (
                                ("/artifacts/" in request.url.path)
                                == (stage == "artifact_error")
                            )
                        )
                        if match:
                            status = (
                                400
                                if stage.endswith("error")
                                else 202
                                if stage == "submit"
                                else 200
                            )
                            return httpx.Response(
                                status,
                                stream=stream,
                                headers={"Content-Type": "text/plain", **headers},
                            )

                    self.handler = respond
                    before = len(self.requests)
                    self.assert_failure("response_too_large")
                    self.assertEqual(
                        stream.pulled,
                        0 if len(headers.get("Content-Length", "")) > 3 else 2,
                    )
                    self.assertTrue(stream.closed)
                    self.assertEqual(
                        len(self.requests) - before,
                        1
                        if stage.startswith("submit")
                        else 3
                        if stage == "artifact_error"
                        else 2,
                    )

    def test_compressed_bodies_are_rejected_before_decoding(self):
        for stage in ("submit", "artifact"):
            for encoding in ("gzip", "deflate", "br"):
                with self.subTest(stage=stage, encoding=encoding):
                    stream = BodyStream(b"compressed body must not be read")

                    def respond(request, stage=stage, stream=stream, encoding=encoding):
                        if stage == "submit" and request.method == "POST":
                            return httpx.Response(
                                202,
                                stream=stream,
                                headers={"Content-Encoding": encoding},
                            )
                        if stage == "artifact" and "/artifacts/" in request.url.path:
                            return self.artifact_response(
                                stream=stream, headers={"Content-Encoding": encoding}
                            )

                    self.handler = respond
                    self.assert_failure(
                        "invalid_response" if stage == "submit" else "invalid_artifact"
                    )
                    self.assertEqual(stream.pulled, 0)
                    self.assertTrue(stream.closed)

    def test_json_content_length_must_match_actual_body(self):
        for value in ("1", "-1", "bad", "2, 2", "100"):
            with self.subTest(value=value):
                stream = BodyStream(b"{}")
                self.handler = lambda request, stream=stream, value=value: (
                    httpx.Response(
                        202, stream=stream, headers={"Content-Length": value}
                    )
                )
                self.assert_failure("invalid_response")
                self.assertTrue(stream.closed)

    def test_limits_have_finite_independent_defaults_and_accept_overrides(self):
        names = ("MAX_DOCUMENT_BYTES", "MAX_ARTIFACT_BYTES", "MAX_RESPONSE_BYTES")
        for name in names:
            os.environ.pop(PREFIX + name)
        config = acl.OCRACLConfig()
        self.assertEqual(
            (
                config.max_document_bytes,
                config.max_artifact_bytes,
                config.max_response_bytes,
            ),
            (10 * 1024**2, 50 * 1024**2, 10 * 1024**2),
        )
        for name, value in zip(names, (123, 456, 789)):
            os.environ[PREFIX + name] = str(value)
        config = acl.OCRACLConfig()
        self.assertEqual(
            (
                config.max_document_bytes,
                config.max_artifact_bytes,
                config.max_response_bytes,
            ),
            (123, 456, 789),
        )

    def test_byte_limits_reject_invalid_configuration_before_network(self):
        for name in ("MAX_DOCUMENT_BYTES", "MAX_ARTIFACT_BYTES", "MAX_RESPONSE_BYTES"):
            for value in ("0", "-1", "1.5", "nan", "inf", "bad", ""):
                with (
                    self.subTest(name=name, value=value),
                    patch.dict(os.environ, {PREFIX + name: value}),
                ):
                    self.assert_failure("configuration_error")
                    self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
