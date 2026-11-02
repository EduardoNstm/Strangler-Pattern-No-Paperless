"""Real process boundary checks, independent of Tesseract and Paperless."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from http_support import OCRHTTPTestCase, server

# On Windows a venv python.exe is a redirector. Terminating that wrapper can
# leave the actual interpreter alive with the test directory as its cwd.
PYTHON = sys._base_executable if os.name == "nt" else sys.executable


class ProcessTests(OCRHTTPTestCase):
    @contextmanager
    def service_process(self, directory):
        code = """
import sys
sys.path.insert(0, sys.argv[1])
import server
httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.OCRMockHandler)
print(httpd.server_port, flush=True)
try:
    httpd.serve_forever()
finally:
    httpd.server_close()
"""
        process = subprocess.Popen(
            [PYTHON, "-c", code, str(server.ROOT)],
            cwd=directory,
            env={
                **os.environ,
                "OCR_ENGINE": "mock",
                "OCR_MOCK_DEV_TOKEN": "test-only-token",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        ready = queue.Queue()
        reader = threading.Thread(
            target=lambda: ready.put(process.stdout.readline()), daemon=True
        )
        reader.start()
        try:
            self.host, self.port = "127.0.0.1", int(ready.get(timeout=10))
            reader.join(timeout=2)
            self.assertFalse(reader.is_alive())
            yield
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            process.stdout.close()
            reader.join(timeout=2)
            self.assertIsNotNone(process.poll())
            self.assertFalse(reader.is_alive())

    def test_restart_loses_jobs_artifacts_and_idempotency(self):
        original_address = self.host, self.port
        try:
            with tempfile.TemporaryDirectory(prefix="test-restart-") as directory:
                with self.service_process(directory):
                    accepted = json.loads(self.post_job()[2])
                    operation = accepted["operation_id"]
                    self.esperar_terminal(operation)
                    self.assertEqual(json.loads(self.post_job()[2]), accepted)
                with self.service_process(directory):
                    for suffix in ("", "/artifacts/archive-pdf"):
                        status, _, body = self.request(
                            "GET",
                            f"/v1/ocr-jobs/{operation}{suffix}",
                            headers={"Authorization": "Bearer test-only-token"},
                        )
                        self.assertEqual(status, 404)
                        self.assertEqual(json.loads(body)["code"], "NOT_FOUND")
                    new = json.loads(self.post_job()[2])
                    self.assertNotEqual(new["operation_id"], operation)
                    self.esperar_terminal(new["operation_id"])
                self.assertEqual(list(Path(directory).iterdir()), [])
        finally:
            self.host, self.port = original_address

    def test_subprocess_timeout_reaps_the_child(self):
        children = []
        popen = subprocess.Popen

        def track(*args, **kwargs):
            child = popen(*args, **kwargs)
            children.append(child)
            return child

        with (
            patch.object(server.engine, "OCR_TIMEOUT_SECONDS", 0.2),
            patch.object(server.engine.subprocess, "Popen", side_effect=track),
        ):
            with self.assertRaises(server.engine.EngineError) as error:
                server.engine._executar([PYTHON, "-c", "import time; time.sleep(3)"])
        self.assertEqual(error.exception.code, "deadline_exceeded")
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].poll(), "Timed-out child was not reaped")


if __name__ == "__main__":
    unittest.main()
