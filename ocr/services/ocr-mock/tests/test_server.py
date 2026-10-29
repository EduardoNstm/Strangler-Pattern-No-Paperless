from __future__ import annotations

import http.client
import json
import struct
import threading
import time
import unittest
import uuid
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402


def png_rgba(largura: int, altura: int) -> bytes:
    """PNG branco com canal alfa, que é o que sai de um print de tela."""
    linhas = b"".join(b"\x00" + b"\xff\xff\xff\xff" * largura for _ in range(altura))
    cabecalho = struct.pack(">IIBBBBB", largura, altura, 8, 6, 0, 0, 0)

    def bloco(tipo: bytes, dados: bytes) -> bytes:
        return (
            struct.pack(">I", len(dados))
            + tipo
            + dados
            + struct.pack(">I", zlib.crc32(tipo + dados))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + bloco(b"IHDR", cabecalho)
        + bloco(b"IDAT", zlib.compress(linhas))
        + bloco(b"IEND", b"")
    )


class OCRMockContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.old_token = server.TOKEN
        server.TOKEN = "test-only-token"
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.OCRMockHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.host, cls.port = cls.httpd.server_address

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)
        server.TOKEN = cls.old_token

    def setUp(self) -> None:
        with server.LOCK:
            server.JOBS.clear()
            server.IDEMPOTENCY.clear()

    def request(self, method: str, path: str, **kwargs: object):
        connection = http.client.HTTPConnection(self.host, self.port, timeout=2)
        connection.request(method, path, **kwargs)
        response = connection.getresponse()
        body = response.read()
        headers = response.headers
        connection.close()
        return response.status, headers, body

    def multipart(
        self,
        payload: bytes,
        options: dict[str, object],
        mime: str = "application/pdf",
    ) -> tuple[str, bytes]:
        boundary = f"test-{uuid.uuid4()}"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"sample.pdf\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode() + payload + (
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"options\"\r\n"
            "Content-Type: application/json\r\n\r\n"
        ).encode() + json.dumps(options).encode() + f"\r\n--{boundary}--\r\n".encode()
        return f"multipart/form-data; boundary={boundary}", body

    def options(self, *, produce_archive: bool = True) -> dict[str, object]:
        return {
            "contract_version": "1",
            "mime_type": "application/pdf",
            "filename": "sample.pdf",
            "produce_archive": produce_archive,
            "ocr_mode": "AUTO",
            "language": "eng",
            "correlation_id": "corr-1",
            "task_id": "task-1",
        }

    def post_job(
        self,
        *,
        key: str = "idem-1",
        payload: bytes = server.PDF_ARTIFACT,
        mode: str = "AUTO",
        mime: str = "application/pdf",
    ):
        options = self.options()
        options["ocr_mode"] = mode
        options["mime_type"] = mime
        content_type, body = self.multipart(payload, options, mime)
        return self.request(
            "POST",
            "/v1/ocr-jobs",
            body=body,
            headers={
                "Authorization": "Bearer test-only-token",
                "Content-Type": content_type,
                "Content-Length": str(len(body)),
                "Idempotency-Key": key,
                "X-Correlation-ID": "corr-1",
            },
        )

    def test_health_and_openapi_contract_are_available(self) -> None:
        status, _, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok"})
        status, _, body = self.request("GET", "/openapi.json")
        self.assertEqual(status, 200)
        spec = json.loads(body)
        self.assertEqual(spec["openapi"], "3.1.0")
        self.assertIn("/v1/ocr-jobs", spec["paths"])
        self.assertIn("/v1/ocr-jobs/{operation_id}/artifacts/{id}", spec["paths"])

    def esperar_terminal(self, operation_id: str, limite: float = 60.0) -> dict:
        """Consulta ate o job sair de running, como manda o contrato assincrono."""
        fim = time.monotonic() + limite
        while time.monotonic() < fim:
            status, _, body = self.request(
                "GET",
                f"/v1/ocr-jobs/{operation_id}",
                headers={"Authorization": "Bearer test-only-token"},
            )
            self.assertEqual(status, 200)
            resultado = json.loads(body)
            if resultado["status"] not in {"accepted", "queued", "running"}:
                return resultado
            time.sleep(0.1)
        self.fail(f"job {operation_id} nao atingiu estado terminal em {limite}s")

    def test_success_returns_job_and_valid_pdf_artifact(self) -> None:
        status, _, body = self.post_job()
        self.assertEqual(status, 202)
        accepted = json.loads(body)
        self.assertEqual(accepted["contract_version"], "1")
        self.assertIn("expires_at", accepted)
        operation_id = accepted["operation_id"]

        result = self.esperar_terminal(operation_id)
        self.assertEqual(result["status"], "completed")
        artifact = result["artifacts"][0]
        self.assertIn("expires_at", artifact)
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

    def test_idempotency_replays_same_operation_and_rejects_changed_payload(self) -> None:
        first = json.loads(self.post_job()[2])["operation_id"]
        second_status, _, second_body = self.post_job()
        self.assertEqual(second_status, 202)
        self.assertEqual(json.loads(second_body)["operation_id"], first)
        conflict_status, _, conflict_body = self.post_job(payload=b"different")
        self.assertEqual(conflict_status, 409)
        self.assertEqual(json.loads(conflict_body)["code"], "IDEMPOTENCY_CONFLICT")

    def test_engine_declared_matches_the_configured_one(self) -> None:
        import engine

        status, _, body = self.post_job()
        self.assertEqual(status, 202)
        operation_id = json.loads(body)["operation_id"]
        resultado = self.esperar_terminal(operation_id)
        self.assertEqual(resultado["status"], "completed")
        self.assertEqual(resultado["engine"], engine.nome_do_motor())
        if engine.ENGINE == "mock":
            self.assertEqual(resultado["text"], "OCR mock result")

    def test_png_with_alpha_channel_is_accepted(self) -> None:
        status, _, body = self.post_job(
            payload=png_rgba(240, 80),
            mime="image/png",
            key="idem-alfa",
        )
        self.assertEqual(status, 202)
        resultado = self.esperar_terminal(json.loads(body)["operation_id"])
        self.assertEqual(resultado["status"], "completed", resultado.get("error_code"))

    def test_unsupported_mime_uses_415_from_the_contract(self) -> None:
        status, _, body = self.post_job(mime="image/tiff")
        self.assertEqual(status, 415)
        self.assertEqual(json.loads(body)["code"], "UNSUPPORTED_MEDIA")


if __name__ == "__main__":
    unittest.main()
