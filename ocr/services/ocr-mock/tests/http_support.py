"""HTTP test harness shared by contract and simulated service regressions."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class OCRHTTPTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.OCRMockHandler)
        cls.addClassCleanup(cls.httpd.server_close)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.stop_server)
        cls.host, cls.port = cls.httpd.server_address

    @classmethod
    def stop_server(cls) -> None:
        cls.httpd.shutdown()
        cls.thread.join(timeout=2)
        assert not cls.thread.is_alive(), "HTTP test server did not stop"

    def setUp(self) -> None:
        # Restore the original stores instead of clearing another server's jobs.
        # Workers are joined in tearDown before these patches are undone.
        for name, value in (
            ("TOKEN", "test-only-token"),
            ("JOBS", {}),
            ("IDEMPOTENCY", {}),
        ):
            self.enterContext(patch.object(server, name, value))
        self.scratch = tempfile.TemporaryDirectory(prefix="test-http-ocr-")
        self.addCleanup(self.scratch.cleanup)
        scratch_patch = patch.object(
            server.engine.tempfile, "tempdir", self.scratch.name
        )
        scratch_patch.start()
        self.addCleanup(scratch_patch.stop)
        self.workers = []

        def worker_thread(*args, **kwargs):
            worker = threading.Thread(*args, **kwargs)
            self.workers.append(worker)
            return worker

        threads_patch = patch.object(
            server, "threading", SimpleNamespace(Thread=worker_thread)
        )
        threads_patch.start()
        self.addCleanup(threads_patch.stop)
        server.engine._READINESS_CACHE.clear()
        server.engine._versao_identificada.cache_clear()

    def tearDown(self):
        for worker in self.workers:
            worker.join(timeout=30)
            self.assertFalse(worker.is_alive(), "OCR test worker did not stop")
        self.assertFalse(
            list(Path(self.scratch.name).glob("ocr-engine-*")), "Engine scratch leaked"
        )

    def request(self, method: str, path: str, **kwargs: object):
        # Readiness can run two bounded 3-second probes on a cold real engine.
        # The HTTP harness must allow those probes to finish under Docker load.
        connection = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            connection.request(method, path, **kwargs)
            response = connection.getresponse()
            body = response.read()
            return response.status, response.headers, body
        finally:
            connection.close()

    def multipart(
        self,
        payload: bytes,
        options: dict[str, object],
        mime: str = "application/pdf",
    ) -> tuple[str, bytes]:
        boundary = f"test-{uuid.uuid4()}"
        body = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="sample.pdf"\r\n'
                f"Content-Type: {mime}\r\n\r\n"
            ).encode()
            + payload
            + (
                f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="options"\r\n'
                "Content-Type: application/json\r\n\r\n"
            ).encode()
            + json.dumps(options).encode()
            + f"\r\n--{boundary}--\r\n".encode()
        )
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
        produce_archive: bool = True,
        options_override: dict | None = None,
    ):
        options = self.options(produce_archive=produce_archive)
        options["ocr_mode"] = mode
        options["mime_type"] = mime
        options.update(options_override or {})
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

    def esperar_terminal(self, operation_id: str, limite: float = 60.0) -> dict:
        """Consulta ate o job sair de running, como manda o contrato assincrono."""
        fim = time.monotonic() + limite
        while time.monotonic() < fim:
            status, _, body = self.request(
                "GET",
                f"/v1/ocr-jobs/{operation_id}",
                headers={"Authorization": f"Bearer {server.TOKEN}"},
            )
            self.assertEqual(status, 200)
            resultado = json.loads(body)
            if resultado["status"] not in {"accepted", "queued", "running"}:
                return resultado
            time.sleep(0.1)
        self.fail(f"job {operation_id} nao atingiu estado terminal em {limite}s")
