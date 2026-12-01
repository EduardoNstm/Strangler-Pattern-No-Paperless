"""Private persistence, cancellation and recoverable collection regressions."""

from concurrent.futures import wait
from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import uuid
from unittest.mock import patch

from http_support import OCRHTTPTestCase, server
from storage import JobStore


class StorageTests(OCRHTTPTestCase):
    def setUp(self):
        self.enterContext(patch.object(server.engine, "ENGINE", "mock"))
        self.enterContext(patch.object(server, "CLEANUP_INTERVAL_SECONDS", 30))
        super().setUp()

    def restart(self):
        self.httpd.runtime.close()
        self.httpd.runtime = server.JobRuntime(self.data.name)

    def get_job(self, operation, suffix=""):
        return self.request("GET", f"/v1/ocr-jobs/{operation}{suffix}",
                            headers={"Authorization": "Bearer test-only-token"})

    def cancel_job(self, operation, token="test-only-token"):
        return self.request("DELETE", f"/v1/ocr-jobs/{operation}",
                            headers={"Authorization": f"Bearer {token}"})

    def join_workers(self):
        _, unfinished = wait(list(self.httpd.runtime.futures), timeout=5)
        self.assertFalse(unfinished)

    @contextmanager
    def held(self, phase):
        entered, release = threading.Event(), threading.Event()
        original = server._processar_job

        def hold(*args):
            entered.set()
            if not release.wait(5):
                raise AssertionError("Worker barrier timed out")
            if phase == "accepted":
                return original(*args)
            return server.engine.EngineResult("late result", server.PDF_ARTIFACT, 1)

        target, name = (server, "_processar_job") if phase == "accepted" else (server.engine, "processar")
        with patch.object(target, name, side_effect=hold) as worker:
            try:
                yield entered, worker
            finally:
                release.set()
                self.join_workers()

    def test_202_observes_committed_key_fingerprint_job_and_finalized_input(self):
        original = server.OCRMockHandler._send_json

        def send(handler, status, payload):
            if status == 202:
                jobs, keys = handler.server.runtime.store.load()
                operation = payload["operation_id"]
                self.assertEqual(keys["idem-1"][1], operation)
                expected = hashlib.sha256(
                    hashlib.sha256(server.PDF_ARTIFACT).hexdigest().encode() + b"\0"
                    + server._json_bytes(self.options())).hexdigest()
                self.assertEqual(keys["idem-1"][0], expected)
                store = handler.server.runtime.store
                self.assertEqual(store.verify(operation, jobs[operation]["input"]).read_bytes(), server.PDF_ARTIFACT)
                self.assertFalse(store.path(operation, "input.tmp").exists())
            return original(handler, status, payload)

        with self.held("accepted"), patch.object(server.OCRMockHandler, "_send_json", send):
            self.assertEqual(self.post_job()[0], 202)

    def test_transaction_failure_returns_storage_error_without_acceptance(self):
        with patch.object(self.httpd.runtime.store, "insert", side_effect=sqlite3.OperationalError("disk full")):
            status, _, body = self.post_job()
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "STORAGE_ERROR")
        self.assertEqual(self.httpd.runtime.store.load(), ({}, {}))
        self.assertFalse(self.httpd.runtime.jobs)
        self.assertEqual(list(self.httpd.runtime.store.files.iterdir()), [])
        self.assertEqual(self.httpd.runtime.snapshot()["inflight"], 0)

    def test_cancel_is_authenticated_idempotent_and_survives_restart_in_both_phases(self):
        for phase in ("accepted", "running"):
            with self.subTest(phase=phase), self.held(phase) as (entered, worker):
                accepted = json.loads(self.post_job(key=phase)[2])
                operation = accepted["operation_id"]
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.cancel_job(operation, "wrong")[0], 401)
                self.assertEqual(json.loads(self.get_job(operation)[2])["status"], phase)
                first = self.cancel_job(operation)
                self.assertEqual(first[0], 200)
                cancelled = json.loads(first[2])
                self.assertEqual(cancelled["status"], "cancelled")
                self.assertEqual(cancelled["error"]["code"], "CANCELLED")
                self.assertIs(cancelled["error"]["retryable"], False)
                self.assertEqual(self.cancel_job(operation)[2], first[2])
                self.assertEqual(json.loads(self.post_job(key=phase)[2]), accepted)
            self.assertEqual(json.loads(self.get_job(operation)[2]), cancelled)
            self.assertEqual(self.get_job(operation, "/artifacts/archive-pdf")[0], 404)
            self.restart()
            self.assertEqual(json.loads(self.cancel_job(operation)[2]), cancelled)
            self.assertEqual(json.loads(self.post_job(key=phase)[2]), accepted)
            self.assertEqual(self.post_job(key=phase, payload=b"changed")[0], 409)
        self.assertEqual(self.cancel_job(str(uuid.uuid4()))[0], 404)

    def test_cancelling_one_job_does_not_cancel_another(self):
        with self.held("running") as (entered, worker):
            first = json.loads(self.post_job(key="one")[2])["operation_id"]
            second = json.loads(self.post_job(key="two")[2])["operation_id"]
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.cancel_job(first)[0], 200)
            self.assertFalse(self.httpd.runtime.cancel.is_set())
        self.assertEqual(self.esperar_terminal(first)["status"], "cancelled")
        self.assertEqual(self.esperar_terminal(second)["status"], "completed")

    def test_cancel_after_completion_or_failure_preserves_the_outcome(self):
        for fail in (False, True):
            with patch.object(server.engine, "processar", side_effect=(
                    server.engine.EngineError("engine_failed") if fail else None),
                    return_value=server.engine.EngineResult("text", server.PDF_ARTIFACT, 1)):
                operation = json.loads(self.post_job(key=str(fail))[2])["operation_id"]
                result = self.esperar_terminal(operation)
            self.assertEqual(json.loads(self.cancel_job(operation)[2]), result)
            self.assertEqual(json.loads(self.cancel_job(operation)[2]), result)

    def test_completion_commit_failure_never_advertises_finalized_pdf(self):
        original = self.httpd.runtime.store.save

        def save(job):
            if job["result"]["status"] == "completed":
                raise sqlite3.OperationalError("commit failed")
            return original(job)

        with patch.object(self.httpd.runtime.store, "save", side_effect=save):
            accepted = json.loads(self.post_job()[2])
            operation = accepted["operation_id"]
            result = self.esperar_terminal(operation)
            self.join_workers()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")
        self.assertEqual(result["artifacts"], [])
        self.assertNotIn("text", result)
        self.restart()
        self.assertEqual(self.esperar_terminal(operation), result)
        self.assertEqual(self.get_job(operation, "/artifacts/archive-pdf")[0], 404)
        self.assertEqual(json.loads(self.post_job()[2]), accepted)

    def test_tampered_completed_pdf_is_invalidated_on_recovery(self):
        operation = json.loads(self.post_job()[2])["operation_id"]
        self.esperar_terminal(operation)
        self.join_workers()
        self.httpd.runtime.store.path(operation, "archive.pdf").write_bytes(b"partial")
        self.restart()
        result = self.esperar_terminal(operation)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")
        self.assertEqual(result["artifacts"], [])
        self.assertNotIn("text", result)

    def test_collection_tombstone_recovers_before_during_and_after_file_deletion(self):
        for phase in ("before", "during", "after"):
            with self.subTest(phase=phase):
                operation = json.loads(self.post_job(key=phase)[2])["operation_id"]
                self.esperar_terminal(operation)
                self.join_workers()
                survivor = json.loads(self.post_job(key=phase + "-survivor")[2])["operation_id"]
                expected = self.esperar_terminal(survivor)
                self.join_workers()
                store = self.httpd.runtime.store
                original = store.remove_files

                def remove(op):
                    self.assertEqual(op, operation)
                    if phase == "during":
                        store.path(op, "archive.pdf").unlink()
                    if phase == "after":
                        original(op)
                    raise OSError("collection interrupted")

                with server.LOCK:
                    job = self.httpd.runtime.jobs[operation]
                    job["expires_at_epoch"] = 0
                    # Cleanup derives the directory from the UUID, even if a
                    # stored reference points at another job's path.
                    job["input"]["name"] = f"../{survivor}/input"
                    store.save(job)
                    with patch.object(store, "remove_files", side_effect=remove):
                        with self.assertRaises(OSError):
                            server._cleanup_expired_locked(self.httpd.runtime)
                    self.assertEqual(store.db.execute("SELECT deleting FROM jobs WHERE operation_id=?", (operation,)).fetchone(), (1,))
                self.restart()
                self.assertEqual(self.get_job(operation)[0], 404)
                self.assertEqual(self.cancel_job(operation)[0], 404)
                self.assertNotIn(phase, self.httpd.runtime.idempotency)
                self.assertFalse(self.httpd.runtime.store.path(operation, "input").parent.exists())
                self.assertEqual(self.esperar_terminal(survivor), expected)
                self.assertEqual(self.get_job(survivor, "/artifacts/archive-pdf")[2], server.PDF_ARTIFACT)
                replacement = json.loads(self.post_job(key=phase, payload=b"new")[2])["operation_id"]
                self.assertNotEqual(replacement, operation)
                self.esperar_terminal(replacement)

    def test_store_excludes_second_coordinator_and_reclaims_only_managed_orphans(self):
        with self.assertRaisesRegex(RuntimeError, "coordinator"):
            JobStore(self.data.name)
        store = self.httpd.runtime.store
        orphan = str(uuid.uuid4())
        store.write(orphan, "input", [b"uncommitted"])
        other = store.files / "unmanaged"
        other.mkdir()
        (other / "keep").write_bytes(b"owned elsewhere")
        self.restart()
        self.assertFalse(self.httpd.runtime.store.path(orphan, "input").parent.exists())
        self.assertEqual((other / "keep").read_bytes(), b"owned elsewhere")

    def test_recovered_acceptance_keeps_original_deadline_and_replays_without_engine_probe(self):
        with patch.object(self.httpd.runtime.executor, "submit", side_effect=RuntimeError):
            accepted = json.loads(self.post_job()[2])
        operation = accepted["operation_id"]
        with server.LOCK:
            job = self.httpd.runtime.jobs[operation]
            job["deadline_at"] = 0
            self.httpd.runtime.store.save(job)
        with patch.object(server.engine, "processar") as process:
            self.restart()
            result = self.esperar_terminal(operation)
        process.assert_not_called()
        self.assertEqual(result["error"]["code"], "DEADLINE_EXCEEDED")
        with patch.object(server.engine, "versao_do_motor", side_effect=server.engine.EngineError("engine_unavailable")):
            self.assertEqual(json.loads(self.post_job()[2]), accepted)
            self.assertEqual(self.post_job(payload=b"different")[0], 409)

    def test_recovered_backlog_obeys_smaller_execution_limits_and_can_be_cancelled(self):
        operation = json.loads(self.post_job()[2])["operation_id"]
        self.esperar_terminal(operation)
        self.join_workers()
        base = copy.deepcopy(self.httpd.runtime.jobs[operation])
        fingerprint = self.httpd.runtime.idempotency["idem-1"][0]
        operations = [str(uuid.uuid4()) for _ in range(4)]
        with server.LOCK:
            for index, op in enumerate(operations):
                job = copy.deepcopy(base)
                job["result"].update(operation_id=op, status="accepted", artifacts=[])
                job["result"].pop("text", None)
                job["result"].pop("page_count", None)
                job.pop("archive", None)
                job["log_context"]["operation_id"] = op
                job["input"] = self.httpd.runtime.store.write(op, "input", [server.PDF_ARTIFACT])
                self.httpd.runtime.store.insert(job, f"recovered-{index}", fingerprint)
        self.httpd.runtime.close()
        entered, release = threading.Event(), threading.Event()

        def process(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            return server.engine.EngineResult("recovered", server.PDF_ARTIFACT, 1)

        with (patch.object(server, "MAX_WORKERS", 1), patch.object(server, "MAX_QUEUE", 0),
              patch.object(server.engine, "processar", side_effect=process) as engine):
            try:
                self.httpd.runtime = server.JobRuntime(self.data.name)
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.httpd.runtime.snapshot()["inflight"], 1)
                self.assertEqual(self.post_job(key="excess")[0], 503)
                self.assertEqual(json.loads(self.post_job(key="recovered-3")[2])["operation_id"], operations[3])
                self.assertEqual(json.loads(self.cancel_job(operations[3])[2])["status"], "cancelled")
            finally:
                release.set()
            for op in operations[:3]:
                self.assertEqual(self.esperar_terminal(op)["status"], "completed")
            self.join_workers()
            self.assertEqual(engine.call_count, 3)
