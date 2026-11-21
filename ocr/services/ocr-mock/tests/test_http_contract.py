"""HTTP contract exercised unchanged against the selected engine.

These assertions establish protocol compatibility, not recognition quality.
"""

from __future__ import annotations

import hashlib
import json
import unittest
from unittest.mock import patch

from http_support import OCRHTTPTestCase
from http_support import server
from ocr_corpus import CORPUS, content


class OCRHTTPContractTests(OCRHTTPTestCase):
    def test_health_and_openapi_contract_are_available(self) -> None:
        status, _, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body),
            {
                "status": "ok",
                "ready": True,
                "engine": server.engine.nome_do_motor(),
                "engine_version": server.engine.versao_do_motor(),
                "contract_version": "1",
            },
        )
        status, _, body = self.request("GET", "/openapi.json")
        self.assertEqual(status, 200)
        spec = json.loads(body)
        self.assertEqual(spec["openapi"], "3.1.0")
        self.assertIn("/v1/ocr-jobs", spec["paths"])
        self.assertIn("/v1/ocr-jobs/{operation_id}/artifacts/{id}", spec["paths"])
        health = spec["paths"]["/health"]["get"]
        self.assertEqual(health["security"], [])
        self.assertIn("503", health["responses"])
        schema = health["responses"]["200"]["content"]["application/json"]["schema"]
        payload = json.loads(self.request("GET", "/health")[2])
        self.assertEqual(set(payload), set(schema["required"]))
        self.assertEqual(
            schema["properties"]["ready"], {"type": "boolean", "const": True}
        )
        self.assertEqual(
            schema["properties"]["contract_version"], {"type": "string", "const": "1"}
        )
        schemas = spec["components"]["schemas"]
        self.assertEqual(schemas["OcrResult"]["properties"]["page_count"]["minimum"], 1)
        self.assertEqual(
            schemas["OcrResult"]["properties"]["error"]["$ref"],
            "#/components/schemas/JobError",
        )
        self.assertIn(
            "LANGUAGE_UNAVAILABLE", schemas["Error"]["properties"]["code"]["enum"]
        )
        self.assertEqual(
            set(schemas["JobError"]["required"]),
            {"code", "message", "retryable", "request_id", "correlation_id"},
        )

    def test_success_returns_job_and_valid_pdf_artifact(self) -> None:
        for entry in CORPUS:
            with self.subTest(fixture=entry["id"]):
                self.check_artifact(entry)

    def check_artifact(self, entry):
        status, headers, body = self.post_job(
            key=entry["id"],
            payload=content(entry),
            mime=entry["mime"],
            options_override={"filename": entry["file"], "language": entry["language"]},
        )
        self.assertEqual(status, 202)
        self.assertEqual(headers.get_content_type(), "application/json")
        accepted = json.loads(body)
        self.assertEqual(accepted["contract_version"], "1")
        self.assertIn("expires_at", accepted)
        operation_id = accepted["operation_id"]

        result = self.esperar_terminal(operation_id)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["operation_id"], operation_id)
        self.assertEqual(result["contract_version"], "1")
        self.assertEqual(result["engine"], server.engine.nome_do_motor())
        self.assertEqual(result["engine_version"], server.engine.versao_do_motor())
        self.assertEqual(result["expires_at"], accepted["expires_at"])
        self.assertEqual(
            result["page_count"],
            1 if server.engine.ENGINE == "mock" else entry["pages"],
        )
        self.assertIsInstance(result["text"], str)
        if server.engine.ENGINE == "mock":
            self.assertEqual(result["text"], "OCR mock result")
        self.assertEqual(len(result["artifacts"]), 1)
        artifact = result["artifacts"][0]
        self.assertEqual(artifact["expires_at"], accepted["expires_at"])
        self.assertEqual(artifact["media_type"], "application/pdf")
        self.assertEqual(artifact["id"], "archive-pdf")
        status, headers, payload = self.request(
            "GET",
            f"/v1/ocr-jobs/{operation_id}/artifacts/{artifact['id']}",
            headers={"Authorization": "Bearer test-only-token"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "application/pdf")
        self.assertEqual(headers.get("Digest"), f"sha-256={artifact['sha256']}")
        self.assertTrue(payload.startswith(b"%PDF-"))
        self.assertIn(b"%%EOF", payload[-32:])
        self.assertEqual(len(payload), artifact["size_bytes"])
        self.assertEqual(int(headers["Content-Length"]), len(payload))
        self.assertEqual(hashlib.sha256(payload).hexdigest(), artifact["sha256"])

    def test_no_archive_keeps_processing_information_but_does_not_retain_pdf(self):
        status, _, body = self.post_job(produce_archive=False)
        self.assertEqual(status, 202)
        operation_id = json.loads(body)["operation_id"]
        result = self.esperar_terminal(operation_id)
        self.assertIsInstance(result["text"], str)
        self.assertEqual(result["page_count"], 1)
        self.assertEqual(result["artifacts"], [])
        self.assertNotIn("pdf", self.httpd.runtime.jobs[operation_id])
        status, _, _ = self.request(
            "GET",
            f"/v1/ocr-jobs/{operation_id}/artifacts/archive-pdf",
            headers={"Authorization": "Bearer test-only-token"},
        )
        self.assertEqual(status, 404)

    def test_unauthorized_requests_are_rejected(self) -> None:
        content_type, body = self.multipart(b"doc", self.options())
        status, _, _ = self.request(
            "POST",
            "/v1/ocr-jobs",
            body=body,
            headers={"Content-Type": content_type, "Content-Length": str(len(body))},
        )
        self.assertEqual(status, 401)

    def test_unsupported_mode_is_a_contract_error(self) -> None:
        status, _, body = self.post_job(mode="FORCE")
        self.assertEqual(status, 400)
        erro = json.loads(body)
        self.assertEqual(erro["code"], "INVALID_OPTIONS")
        self.assertIs(erro["retryable"], False)
        self.assertTrue(erro["request_id"])
        self.assertNotIn("FORCE", erro["message"])
        self.assertEqual(erro["error"], "unsupported_mode")

    def test_idempotency_replays_same_operation_and_rejects_changed_payload(
        self,
    ) -> None:
        first = json.loads(self.post_job()[2])["operation_id"]
        second_status, _, second_body = self.post_job()
        self.assertEqual(second_status, 202)
        self.assertEqual(json.loads(second_body)["operation_id"], first)
        conflict_status, _, conflict_body = self.post_job(
            payload=server.PDF_ARTIFACT + b"\n"
        )
        self.assertEqual(conflict_status, 409)
        self.assertEqual(json.loads(conflict_body)["code"], "IDEMPOTENCY_CONFLICT")
        self.esperar_terminal(first)

    def test_unsupported_mime_uses_415_from_the_contract(self) -> None:
        status, _, body = self.post_job(mime="image/tiff")
        self.assertEqual(status, 415)
        self.assertEqual(json.loads(body)["code"], "UNSUPPORTED_MEDIA")

    def assert_error(self, response, status, code):
        actual, headers, body = response
        self.assertEqual(actual, status)
        self.assertEqual(headers.get_content_type(), "application/json")
        error = json.loads(body)
        self.assertEqual(
            set(error),
            {"code", "message", "retryable", "request_id", "correlation_id", "error"},
        )
        self.assertEqual(error["code"], code)
        self.assertIs(error["retryable"], False)
        self.assertTrue(error["request_id"])
        self.assertIsInstance(error["message"], str)
        return error

    def test_empty_and_mime_mismatch_are_synchronous_rejections(self):
        self.assert_error(self.post_job(payload=b""), 400, "INPUT_INVALID")
        self.assert_error(
            self.post_job(options_override={"mime_type": "image/png"}),
            415,
            "UNSUPPORTED_MEDIA",
        )
        for filename in ("../outside.pdf", "..\\outside.pdf", "/outside.pdf"):
            with self.subTest(filename=filename):
                self.assert_error(
                    self.post_job(options_override={"filename": filename}),
                    400,
                    "INPUT_INVALID",
                )
        self.assertFalse(self.httpd.runtime.jobs)
        self.assertFalse(self.httpd.runtime.idempotency)

    def test_malformed_multipart_is_rejected_without_creating_jobs(self):
        content_type, body = self.multipart(server.PDF_ARTIFACT, self.options())
        cases = [
            ("application/json", b"{}"),
            ("multipart/form-data; boundary=missing", b"not multipart"),
            (content_type, body[: body.rfind(b"\r\n--")]),
            (content_type, body.replace(b'name="options"', b'name="other"')),
            (
                content_type,
                body.replace(b'{"contract_version"', b'{INVALID"contract_version"'),
            ),
        ]
        for mime, payload in cases:
            with self.subTest(content_type=mime, size=len(payload)):
                self.assert_error(
                    self.request(
                        "POST",
                        "/v1/ocr-jobs",
                        body=payload,
                        headers={
                            "Authorization": "Bearer test-only-token",
                            "Content-Type": mime,
                            "Idempotency-Key": "malformed",
                            "X-Correlation-ID": "corr-1",
                        },
                    ),
                    400,
                    "INPUT_INVALID" if b"INVALID" not in payload else "INVALID_OPTIONS",
                )
                self.assertFalse(self.httpd.runtime.jobs)
                self.assertFalse(self.httpd.runtime.idempotency)

    def test_document_limit_is_inclusive(self):
        payload = content(next(entry for entry in CORPUS if entry["id"] == "digital"))
        with patch.object(server, "MAX_DOCUMENT_BYTES", len(payload)):
            status, _, body = self.post_job(payload=payload)
            self.assertEqual(status, 202)
            self.assertEqual(
                self.esperar_terminal(json.loads(body)["operation_id"])["status"],
                "completed",
            )
            for excess in (1,):
                with self.subTest(excess=excess):
                    self.assert_error(
                        self.post_job(payload=payload + b" " * excess, key="large"),
                        413,
                        "RESOURCE_LIMIT",
                    )
            mime, body = self.multipart(payload, self.options())
            self.assert_error(
                self.request(
                    "POST",
                    "/v1/ocr-jobs",
                    body=body,
                    headers={
                        "Authorization": "Bearer test-only-token",
                        "Content-Type": mime,
                        "Content-Length": str(len(payload) + 65537),
                        "Idempotency-Key": "large",
                    },
                ),
                413,
                "RESOURCE_LIMIT",
            )
            self.assertEqual(len(self.httpd.runtime.jobs), 1)

    def test_changed_options_conflict_with_same_key(self):
        first = json.loads(self.post_job()[2])
        self.esperar_terminal(first["operation_id"])
        self.assert_error(
            self.post_job(produce_archive=False), 409, "IDEMPOTENCY_CONFLICT"
        )
        self.assertEqual(len(self.httpd.runtime.jobs), 1)


if __name__ == "__main__":
    unittest.main()
