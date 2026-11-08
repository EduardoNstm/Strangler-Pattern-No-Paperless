"""Controlled HTTP lifecycle tests: no OCR toolchain and no timing sleeps."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import threading
import unittest
from unittest.mock import patch

from http_support import OCRHTTPTestCase, server


class LifecycleTests(OCRHTTPTestCase):
    def setUp(self):
        super().setUp()
        engine_patch = patch.object(server.engine, "ENGINE", "mock")
        engine_patch.start()
        self.addCleanup(engine_patch.stop)

    def get_job(self, operation, suffix=""):
        return self.request(
            "GET",
            f"/v1/ocr-jobs/{operation}{suffix}",
            headers={"Authorization": "Bearer test-only-token"},
        )

    @contextmanager
    def controlled_worker(self, *, fail=False):
        """Hold accepted and running states; always release and join the worker."""
        start = threading.Event()
        entered = threading.Event()
        release = threading.Event()
        workers = []
        original = server._processar_job

        def worker(*args):
            workers.append(threading.current_thread())
            if not start.wait(5):
                raise AssertionError("Worker start barrier timed out")
            original(*args)

        def process(*args):
            entered.set()
            if not release.wait(5):
                raise AssertionError("Engine release barrier timed out")
            if fail:
                raise server.engine.EngineError("engine_failed")
            return server.engine.EngineResult("controlled text", server.PDF_ARTIFACT, 1)

        with (
            patch.object(server, "_processar_job", side_effect=worker),
            patch.object(server.engine, "processar", side_effect=process) as engine,
        ):
            try:
                yield start, entered, release, engine
            finally:
                start.set()
                release.set()
                for thread in workers:
                    thread.join(timeout=5)
                    self.assertFalse(thread.is_alive(), "OCR worker leaked")

    def test_observed_states_and_replay_while_running_start_one_engine(self):
        with self.controlled_worker() as (start, entered, release, engine):
            status, _, body = self.post_job()
            self.assertEqual(status, 202)
            accepted = json.loads(body)
            operation = accepted["operation_id"]
            self.assertEqual(accepted["status"], "accepted")
            self.assertEqual(
                json.loads(self.get_job(operation)[2])["status"], "accepted"
            )
            self.assertEqual(self.get_job(operation, "/artifacts/archive-pdf")[0], 404)
            start.set()
            self.assertTrue(entered.wait(5))
            self.assertEqual(
                json.loads(self.get_job(operation)[2])["status"], "running"
            )
            self.assertEqual(json.loads(self.post_job()[2]), accepted)
            engine.assert_called_once()
            self.assertEqual(len(server.JOBS), 1)
        result = json.loads(self.get_job(operation)[2])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["operation_id"], operation)

    def test_equivalent_concurrent_submissions_create_one_job(self):
        barrier = threading.Barrier(3)

        def submit():
            barrier.wait(timeout=5)
            return self.post_job()

        with self.controlled_worker() as (start, entered, release, engine):
            with ThreadPoolExecutor(max_workers=2) as executor:
                submissions = [executor.submit(submit) for _ in range(2)]
                barrier.wait(timeout=5)
                responses = [future.result(timeout=5) for future in submissions]
            self.assertEqual([r[0] for r in responses], [202, 202])
            self.assertEqual(json.loads(responses[0][2]), json.loads(responses[1][2]))
            self.assertEqual(len(server.JOBS), 1)
            self.assertEqual(len(server.IDEMPOTENCY), 1)
            start.set()
            self.assertTrue(entered.wait(5))
            engine.assert_called_once()

    def test_expiry_removes_result_artifact_and_key_on_demand(self):
        accepted = json.loads(self.post_job()[2])
        operation = accepted["operation_id"]
        self.esperar_terminal(operation)
        expiry = server.JOBS[operation]["expires_at_epoch"]
        with patch.object(server, "time", wraps=server.time) as clock:
            clock.time.return_value = expiry - 0.001
            self.assertEqual(self.get_job(operation)[0], 200)
            clock.time.return_value = expiry
            # Advancing the clock alone does not run a periodic janitor.
            self.assertIn(operation, server.JOBS)
            self.assertIn("idem-1", server.IDEMPOTENCY)
            self.assertEqual(self.get_job(operation, "/artifacts/archive-pdf")[0], 404)
            self.assertNotIn(operation, server.JOBS)
            self.assertNotIn("idem-1", server.IDEMPOTENCY)
            status, _, body = self.get_job(operation)
            self.assertEqual(status, 404)
            self.assertEqual(json.loads(body)["code"], "NOT_FOUND")
        replay = json.loads(self.post_job()[2])
        self.assertNotEqual(replay["operation_id"], operation)
        self.esperar_terminal(replay["operation_id"])
        with patch.object(server, "time", wraps=server.time) as clock:
            clock.time.return_value = server.JOBS[replay["operation_id"]][
                "expires_at_epoch"
            ]
            # POST itself must reclaim the expired association before checking
            # a changed request against that key.
            status, _, body = self.post_job(payload=server.PDF_ARTIFACT + b"\n")
            self.assertEqual(status, 202)
            renewed = json.loads(body)["operation_id"]
            self.assertNotEqual(renewed, replay["operation_id"])
            self.assertNotIn(replay["operation_id"], server.JOBS)
        self.esperar_terminal(renewed)

    def test_delayed_worker_cannot_restore_removed_job(self):
        for phase, fail in (("accepted", False), ("running", False), ("running", True)):
            with self.subTest(phase=phase, fail=fail):
                key = phase + str(fail)
                with self.controlled_worker(fail=fail) as (
                    start,
                    entered,
                    release,
                    engine,
                ):
                    operation = json.loads(self.post_job(key=key)[2])["operation_id"]
                    if phase == "running":
                        start.set()
                        self.assertTrue(entered.wait(5))
                    with patch.object(server, "time", wraps=server.time) as clock:
                        clock.time.return_value = server.JOBS[operation][
                            "expires_at_epoch"
                        ]
                        self.assertEqual(self.get_job(operation)[0], 404)
                    self.assertNotIn(key, server.IDEMPOTENCY)
                if phase == "accepted":
                    engine.assert_not_called()
                self.assertNotIn(operation, server.JOBS)
                self.assertEqual(
                    self.get_job(operation, "/artifacts/archive-pdf")[0], 404
                )


if __name__ == "__main__":
    unittest.main()
