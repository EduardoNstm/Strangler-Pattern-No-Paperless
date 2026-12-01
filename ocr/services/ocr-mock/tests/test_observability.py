"""Prometheus lifecycle accounting, probes and credential-free trace context."""

from concurrent.futures import wait
import io
import json
import logging
import sqlite3
import threading
import time
from unittest.mock import patch

from http_support import OCRHTTPTestCase, server
import observability
import storage


class ObservabilityTests(OCRHTTPTestCase):
    def setUp(self):
        self.metrics = observability.Metrics()
        self.enterContext(patch.object(server, "METRICS", self.metrics))
        self.enterContext(patch.object(storage, "METRICS", self.metrics))
        self.enterContext(patch.object(server, "MONITORING_TOKEN", "monitor-only"))
        self.enterContext(patch.object(server.engine, "ENGINE", "mock"))
        self.enterContext(patch.object(server, "MAX_WORKERS", 1))
        super().setUp()

    def scrape(self, token="monitor-only"):
        return self.request("GET", "/metrics", headers={"Authorization": f"Bearer {token}"})

    def join(self):
        _, unfinished = wait(list(self.httpd.runtime.futures), timeout=5)
        self.assertFalse(unfinished)

    def test_separate_monitoring_bearer_and_prometheus_numeric_histograms(self):
        self.assertEqual(self.scrape("test-only-token")[0], 401)
        with patch.object(server, "MONITORING_TOKEN", ""):
            self.assertEqual(self.scrape()[0], 401)
        accepted = json.loads(self.post_job()[2])
        self.esperar_terminal(accepted["operation_id"])
        self.post_job()  # Replay must not count as a new acceptance/completion.
        self.join()
        status, headers, body = self.scrape()
        self.assertEqual(status, 200)
        self.assertIn("version=0.0.4", headers["Content-Type"])
        metrics = body.decode()
        self.assertIn('ocr_jobs_total{status="accepted"} 1', metrics)
        self.assertIn('ocr_jobs_total{status="completed"} 1', metrics)
        self.assertIn("ocr_pages_count 1", metrics)
        self.assertIn("ocr_pages_sum 1.0", metrics)
        self.assertIn("ocr_processing_seconds_count 1", metrics)
        self.assertIn('ocr_pages_bucket{le="+Inf"} 1', metrics)
        for private in (accepted["operation_id"], "sample.pdf", "corr-1", "task-1",
                        "monitor-only", "test-only-token", "OCR mock result"):
            self.assertNotIn(private, metrics)
        allowed = {"status", "phase", "le"}
        import re
        self.assertLessEqual(set(re.findall(r'([a-z_]+)="', metrics)), allowed)
        self.assertGreater(observability.resident_memory_bytes(), 0)

    def test_capacity_cancellation_expiry_failures_and_recovery_are_observed(self):
        entered, release = threading.Event(), threading.Event()
        def hold(*args):
            entered.set()
            release.wait(5)
            return server.engine.EngineResult("private text", server.PDF_ARTIFACT, 1)
        with patch.object(server.engine, "processar", side_effect=hold):
            accepted = json.loads(self.post_job()[2])
            self.assertTrue(entered.wait(2))
            queued = json.loads(self.post_job(key="queue")[2])
            snapshot = self.httpd.runtime.snapshot()
            self.assertGreaterEqual(snapshot["workers_busy"], 1)
            self.assertEqual(snapshot["queue_depth"], 1)
            self.assertGreater(snapshot["reserved_bytes"], 0)
            self.assertGreater(snapshot["saturation"], 0)
            self.request("DELETE", f'/v1/ocr-jobs/{accepted["operation_id"]}',
                         headers={"Authorization": "Bearer test-only-token"})
            release.set()
            self.join()
        self.assertEqual(self.metrics.jobs["cancelled"], 1)
        with patch.object(server.engine, "processar", side_effect=server.engine.EngineError("input_invalid")):
            failed = json.loads(self.post_job(key="failure")[2])
            self.esperar_terminal(failed["operation_id"])
            self.join()
        self.assertEqual(self.metrics.jobs["failed"], 1)
        self.httpd.runtime.close()
        self.httpd.runtime = server.JobRuntime(self.data.name)
        self.assertEqual(sum(self.metrics.recovered.values()), 3)
        with server.LOCK:
            for job in self.httpd.runtime.jobs.values():
                job["expires_at_epoch"] = time.time() - 1
            server._cleanup_expired_locked(self.httpd.runtime)
        self.assertEqual(self.metrics.jobs["expired"], 3)

    def test_storage_failure_readiness_and_liveness_are_distinct(self):
        with patch.object(self.httpd.runtime.store, "probe", side_effect=sqlite3.OperationalError("private path")):
            with patch.object(server.engine, "processar", side_effect=AssertionError("OCR in probe")):
                self.assertEqual(self.request("GET", "/live")[0], 200)
                status, _, body = self.request("GET", "/ready")
                self.assertEqual(status, 503)
                self.assertEqual(json.loads(body)["error_code"], "storage_error")
        self.httpd.runtime.storage_ready_until = 0
        self.assertEqual(self.request("GET", "/ready")[0], 200)
        with patch.object(self.httpd.runtime.store, "db") as db:
            db.execute.side_effect = sqlite3.OperationalError("private storage detail")
            with self.assertRaises(sqlite3.Error):
                self.httpd.runtime.store.probe()
        self.assertGreater(self.metrics.failures["persistence"], 0)

    def test_trace_context_crosses_http_queue_and_engine_without_header_leaks(self):
        parent = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
        options = self.options()
        content_type, body = self.multipart(server.PDF_ARTIFACT, options)
        with self.assertLogs(server.logger, level="INFO") as logs:
            status, headers, response = self.request("POST", "/v1/ocr-jobs", body=body, headers={
                "Authorization": "Bearer test-only-token", "Content-Type": content_type,
                "Idempotency-Key": "trace-test", "X-Correlation-ID": "corr-1",
                "traceparent": parent, "baggage": "private-baggage-token",
                "tracestate": "private-tracestate"})
            self.assertEqual(status, 202)
            self.assertEqual(headers["traceparent"].split("-")[1], "a" * 32)
            self.esperar_terminal(json.loads(response)["operation_id"])
            self.join()
        records = [json.loads(record.getMessage()) for record in logs.records]
        spans = [record for record in records if record["event"] == "trace_span"
                 and record["trace_id"] == "a" * 32]
        self.assertGreaterEqual({s["name"] for s in spans}, {"ocr.http", "ocr.queue", "ocr.engine", "ocr.execute"})
        self.assertTrue(any(s["parent_span_id"] == "b" * 16 for s in spans))
        serialized = json.dumps(records)
        for secret in ("private-baggage-token", "private-tracestate", "test-only-token", "OCR mock result"):
            self.assertNotIn(secret, serialized)

    def test_invalid_oversized_or_credential_headers_are_not_logged_or_reflected(self):
        for parent in ("00-" + "0" * 32 + "-" + "b" * 16 + "-01", "x" * 8000):
            with self.assertLogs(server.logger, level="INFO") as logs:
                status, headers, body = self.request("GET", "/missing", headers={
                    "traceparent": parent, "X-Correlation-ID": "Bearer test-only-token"})
            self.assertEqual(status, 401)
            self.assertNotEqual(headers["traceparent"], parent)
            self.assertNotIn("test-only-token", str(logs.output))
            self.assertNotIn(b"test-only-token", body)
