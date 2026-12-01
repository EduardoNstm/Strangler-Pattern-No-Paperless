"""Admission, storage and upload limits through the HTTP contract."""

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
import json
from pathlib import Path
import socket
import threading
import time
from unittest.mock import patch

from http_support import OCRHTTPTestCase, server


class ResourceLimitTests(OCRHTTPTestCase):
    def setUp(self):
        for name, value in (("MAX_WORKERS", 1), ("MAX_QUEUE", 1),
                            ("CLEANUP_INTERVAL_SECONDS", 0.02), ("SHUTDOWN_SECONDS", 0.1)):
            self.enterContext(patch.object(server, name, value))
        self.enterContext(patch.object(server.engine, "ENGINE", "mock"))
        super().setUp()

    def eventually(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("condition did not become true")

    def assert_saturated(self, response):
        status, headers, body = response
        self.assertEqual(status, 503)
        self.assertGreater(int(headers["Retry-After"]), 0)
        error = json.loads(body)
        self.assertEqual(error["code"], "ENGINE_UNAVAILABLE")
        self.assertIs(error["retryable"], True)
        self.assertNotIn("operation_id", error)

    @contextmanager
    def held_engine(self):
        entered, release = threading.Event(), threading.Event()

        def process(document, *args):
            self.assertIsInstance(document, Path)
            self.assertEqual(document.read_bytes(), server.PDF_ARTIFACT)
            entered.set()
            self.assertTrue(release.wait(5))
            return server.engine.EngineResult("text", server.PDF_ARTIFACT, 1)

        with patch.object(server.engine, "processar", side_effect=process) as process_mock:
            try:
                yield entered, process_mock
            finally:
                release.set()
                _, unfinished = wait(list(self.httpd.runtime.futures), timeout=5)
                self.assertFalse(unfinished)

    def test_concurrent_saturation_reserves_before_accepting_and_replays(self):
        with self.held_engine() as (entered, process):
            first = self.post_job(key="first")
            self.assertEqual(first[0], 202)
            self.assertTrue(entered.wait(5))
            second = self.post_job(key="second")
            self.assertEqual(second[0], 202)
            with ThreadPoolExecutor(max_workers=6) as clients:
                responses = list(clients.map(lambda n: self.post_job(key=f"excess-{n}"), range(12)))
            for response in responses:
                self.assert_saturated(response)
            self.assertEqual(self.post_job(key="first")[2], first[2])
            self.assertEqual(self.httpd.runtime.snapshot()["inflight"], 2)
            self.assertEqual(len(self.httpd.runtime.jobs), 2)
            self.assertEqual(set(self.httpd.runtime.idempotency), {"first", "second"})
            process.assert_called_once()
        self.assertEqual(process.call_count, 2)
        self.assertEqual(self.httpd.runtime.snapshot()["inflight"], 0)

    def test_concurrent_requests_compete_atomically_for_one_slot_with_no_queue(self):
        barrier = threading.Barrier(9)

        def submit(number):
            barrier.wait(timeout=5)
            return self.post_job(key=f"race-{number}")

        with patch.object(server, "MAX_QUEUE", 0), self.held_engine() as (entered, process):
            with ThreadPoolExecutor(max_workers=8) as clients:
                submissions = [clients.submit(submit, number) for number in range(8)]
                barrier.wait(timeout=5)
                responses = [future.result(timeout=5) for future in submissions]
            self.assertEqual(sum(response[0] == 202 for response in responses), 1)
            for response in responses:
                if response[0] != 202:
                    self.assert_saturated(response)
            self.assertTrue(entered.wait(5))
            process.assert_called_once()
            self.assertEqual(len(self.httpd.runtime.jobs), 1)
            self.assertEqual(len(self.httpd.runtime.idempotency), 1)
            self.assertEqual(self.httpd.runtime.snapshot()["inflight"], 1)

    def test_submission_failure_preserves_durable_acceptance_for_dispatch_retry(self):
        with patch.object(self.httpd.runtime.executor, "submit", side_effect=RuntimeError):
            response = self.post_job()
            self.assertEqual(response[0], 202)
            operation = json.loads(response[2])["operation_id"]
            jobs, keys = self.httpd.runtime.store.load()
            self.assertEqual(jobs[operation]["result"]["status"], "accepted")
            self.assertEqual(keys["idem-1"][1], operation)
        self.assertFalse(list(Path(self.scratch.name).glob("ocr-upload-*")))
        self.assertEqual(self.esperar_terminal(operation)["status"], "completed")

    def test_retained_job_and_byte_limits_and_replay_at_capacity(self):
        with patch.object(server, "MAX_RETAINED_JOBS", 1):
            first = self.post_job()
            operation = json.loads(first[2])["operation_id"]
            self.esperar_terminal(operation)
            self.assert_saturated(self.post_job(key="second"))
            self.assertEqual(self.post_job()[2], first[2])
        used = self.httpd.runtime.snapshot()["reserved_bytes"]
        with patch.object(server, "MAX_RETAINED_BYTES", used + self.httpd.runtime.reservation_bytes - 1):
            self.assert_saturated(self.post_job(key="bytes"))
        self.assertEqual(len(self.httpd.runtime.jobs), 1)

    def test_artifact_and_text_limits_make_consistent_terminal_failures(self):
        for text, pdf in (("ok", b"x" * 20), ("x" * 20, b"pdf")):
            with (patch.object(server.engine, "MAX_ARTIFACT_BYTES", 10),
                  patch.object(server.engine, "MAX_TEXT_BYTES", 10),
                  patch.object(server.engine, "processar", return_value=server.engine.EngineResult(text, pdf, 1))):
                operation = json.loads(self.post_job(key=text)[2])["operation_id"]
                result = self.esperar_terminal(operation)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["error"]["code"], "RESOURCE_LIMIT")
            self.assertIs(result["error"]["retryable"], False)
            self.assertNotIn("pdf", self.httpd.runtime.jobs[operation])
        self.assertEqual(self.httpd.runtime.snapshot()["inflight"], 0)

    def test_periodic_expiry_frees_bytes_artifacts_and_keys_without_requests(self):
        operation = json.loads(self.post_job()[2])["operation_id"]
        self.esperar_terminal(operation)
        with server.LOCK:
            self.httpd.runtime.jobs[operation]["expires_at_epoch"] = 0
        self.eventually(lambda: operation not in self.httpd.runtime.jobs)
        self.assertFalse(self.httpd.runtime.idempotency)
        self.assertEqual(self.httpd.runtime.snapshot()["reserved_bytes"], 0)

    def test_pinned_download_stays_accounted_until_the_reader_releases(self):
        operation = json.loads(self.post_job()[2])["operation_id"]
        self.esperar_terminal(operation)
        entered, release = threading.Event(), threading.Event()
        original = server.OCRMockHandler.send_header

        def header(handler, name, value):
            if name == "Digest":
                entered.set()
                self.assertTrue(release.wait(5))
            original(handler, name, value)

        with patch.object(server.OCRMockHandler, "send_header", header):
            with ThreadPoolExecutor(max_workers=1) as client:
                response = client.submit(self.request, "GET", f"/v1/ocr-jobs/{operation}/artifacts/archive-pdf",
                                         headers={"Authorization": "Bearer test-only-token"})
                try:
                    self.assertTrue(entered.wait(5))
                    with server.LOCK:
                        self.httpd.runtime.jobs[operation]["expires_at_epoch"] = 0
                        self.assertFalse(server._cleanup_expired_locked(self.httpd.runtime))
                    self.assertGreater(self.httpd.runtime.snapshot()["reserved_bytes"], 0)
                finally:
                    release.set()
                self.assertEqual(response.result(timeout=5)[0], 200)
        self.eventually(lambda: operation not in self.httpd.runtime.jobs)

    def upload_socket(self, key="partial"):
        mime, body = self.multipart(server.PDF_ARTIFACT, self.options())
        connection = socket.create_connection((self.host, self.port), timeout=2)
        self.addCleanup(connection.close)
        headers = (f"POST /v1/ocr-jobs HTTP/1.0\r\nContent-Length: {len(body)}\r\n"
                   f"Content-Type: {mime}\r\nAuthorization: Bearer test-only-token\r\n"
                   f"Idempotency-Key: {key}\r\n\r\n").encode()
        connection.sendall(headers + body[:100])
        return connection

    def test_interrupted_and_stalled_upload_release_every_resource(self):
        for interrupt in (True, False):
            with patch.object(server, "UPLOAD_TIMEOUT_SECONDS", 0.15):
                connection = self.upload_socket()
                self.eventually(lambda: self.httpd.runtime.snapshot()["pending_uploads"] == 1)
                if interrupt:
                    connection.shutdown(socket.SHUT_WR)
                self.eventually(lambda: self.httpd.runtime.snapshot()["inflight"] == 0)
                connection.close()
            self.assertFalse(self.httpd.runtime.jobs)
            self.assertFalse(self.httpd.runtime.idempotency)
            self.assertFalse(list(Path(self.scratch.name).glob("ocr-upload-*")))

    def test_large_binary_upload_uses_a_bounded_buffer_and_a_private_file(self):
        import hashlib

        mime, body = self.multipart(b"DOCUMENT_PLACEHOLDER", self.options())
        boundary = mime.split("boundary=", 1)[1].encode()
        payload = b"binary\x00\xff" * 250000 + b"\r\n--" + boundary + b"XX\x00tail"
        body = body.replace(b"DOCUMENT_PLACEHOLDER", payload)
        sizes = []
        original = server.MultipartUpload.fill

        def fill(upload):
            original(upload)
            sizes.append(len(upload.buffer))

        def process(document, *args):
            self.assertIsInstance(document, Path)
            self.assertEqual(document.stat().st_size, len(payload))
            with document.open("rb") as stream:
                self.assertEqual(hashlib.file_digest(stream, "sha256").digest(), hashlib.sha256(payload).digest())
            self.assertEqual(document.parent.parent, self.httpd.runtime.store.files)
            return server.engine.EngineResult("text", server.PDF_ARTIFACT, 1)

        with (patch.object(server.MultipartUpload, "fill", fill),
              patch.object(server.engine, "processar", side_effect=process)):
            response = self.request("POST", "/v1/ocr-jobs", body=body,
                                    headers={"Authorization": "Bearer test-only-token",
                                             "Content-Type": mime, "Idempotency-Key": "stream"})
            self.assertEqual(response[0], 202)
            self.assertEqual(self.esperar_terminal(json.loads(response[2])["operation_id"])["status"], "completed")
        self.assertGreater(len(sizes), 2)
        self.assertLessEqual(max(sizes), 65536 + len(boundary) + 6)

    def test_deadline_includes_queue_wait_and_final_extraction(self):
        from test_process import PYTHON

        def process(*args):
            server.engine._executar([PYTHON, "-c", "import time; time.sleep(0.2)"])
            return server.engine.EngineResult("text", server.PDF_ARTIFACT, 1)

        with (patch.object(server.engine, "OCR_TIMEOUT_SECONDS", 0.35),
              patch.object(server.engine, "processar", side_effect=process)):
            first = json.loads(self.post_job(key="first")[2])["operation_id"]
            second = json.loads(self.post_job(key="second")[2])["operation_id"]
            self.assertEqual(self.esperar_terminal(first)["status"], "completed")
            result = self.esperar_terminal(second)
        self.assertEqual(result["error"]["code"], "DEADLINE_EXCEEDED")
        self.assertFalse(self.httpd.runtime.supervisor.active)

    def test_http_connection_bound_and_shutdown_interrupt_partial_upload(self):
        with (patch.object(server, "MAX_HTTP_CONNECTIONS", 2),
              patch.object(server, "DATA_DIR", str(Path(self.data.name) / "second-server"))):
            httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.OCRMockHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        original = self.host, self.port
        self.host, self.port = httpd.server_address
        connections = []
        try:
            connections.append(self.upload_socket("partial"))
            self.eventually(lambda: httpd.runtime.snapshot()["pending_uploads"] == 1)
            idle = socket.create_connection((self.host, self.port), timeout=2)
            connections.append(idle)
            idle.sendall(b"GET /health HTTP/1.0\r\n")
            self.eventually(lambda: len(httpd.connections) == 2)
            for _ in range(5):
                self.assert_saturated(self.request("GET", "/health"))
            self.assertEqual(len(httpd.request_threads), 2)
            httpd.shutdown()
            started = time.monotonic()
            httpd.server_close()
            self.assertLess(time.monotonic() - started, 2)
            self.assertFalse(httpd.connections)
            self.assertFalse(httpd.request_threads)
            self.assertEqual(httpd.runtime.snapshot()["inflight"], 0)
            self.assertFalse(self.httpd.runtime.jobs)
            self.assertFalse(self.httpd.runtime.idempotency)
            self.assertFalse(list(Path(self.scratch.name).glob("ocr-upload-*")))
        finally:
            for connection in connections:
                connection.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)
            self.host, self.port = original
