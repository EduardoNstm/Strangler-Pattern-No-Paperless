"""Real process boundary checks, independent of Tesseract and Paperless."""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from http_support import OCRHTTPTestCase, server

# On Windows a venv python.exe is a redirector. Terminating that wrapper can
# leave the actual interpreter alive with the test directory as its cwd.
PYTHON = sys._base_executable if os.name == "nt" else sys.executable


def process_running(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x100000, False, pid)
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 258
        finally:
            kernel.CloseHandle(handle)
    try:
        status = Path(f"/proc/{pid}/status")
        if status.exists() and "State:\tZ" in status.read_text():
            return False
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class ProcessTests(OCRHTTPTestCase):
    @contextmanager
    def service_process(self, directory, phase="normal"):
        code = """
import sys
sys.path.insert(0, sys.argv[1])
import server
import threading
phase = sys.argv[2]
if phase == 'accepted':
    server._processar_job = lambda *args: threading.Event().wait()
elif phase == 'running':
    server.engine.processar = lambda *args: threading.Event().wait()
elif phase in {'finalized', 'temporary'}:
    if phase == 'finalized':
        original = server.JobStore.save
        def save(store, job):
            if job['result']['status'] == 'completed':
                threading.Event().wait()
            return original(store, job)
        server.JobStore.save = save
    else:
        import storage
        original = storage.os.replace
        def replace(source, target):
            if target.name == 'archive.pdf':
                threading.Event().wait()
            return original(source, target)
        storage.os.replace = replace
httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.OCRMockHandler)
print(httpd.server_port, flush=True)
try:
    httpd.serve_forever()
finally:
    httpd.server_close()
"""
        process = subprocess.Popen(
            [PYTHON, "-c", code, str(server.ROOT), phase],
            cwd=directory,
            env={
                **os.environ,
                "OCR_ENGINE": "mock",
                "OCR_MOCK_DEV_TOKEN": "test-only-token",
                "OCR_MOCK_DATA_DIR": str(Path(directory) / "data"),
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
            yield process
        finally:
            if process.poll() is None:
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

    def test_restart_preserves_completed_jobs_artifacts_and_idempotency(self):
        original_address = self.host, self.port
        try:
            with tempfile.TemporaryDirectory(prefix="test-restart-") as directory:
                with self.service_process(directory) as child:
                    accepted = json.loads(self.post_job()[2])
                    operation = accepted["operation_id"]
                    result = self.esperar_terminal(operation)
                    child.kill()
                    child.wait(timeout=5)
                with self.service_process(directory):
                    self.assertEqual(self.esperar_terminal(operation), result)
                    status, _, pdf = self.request(
                        "GET", f"/v1/ocr-jobs/{operation}/artifacts/archive-pdf",
                        headers={"Authorization": "Bearer test-only-token"})
                    self.assertEqual(status, 200)
                    self.assertEqual(pdf, server.PDF_ARTIFACT)
                    self.assertEqual(json.loads(self.post_job()[2]), accepted)
                    self.assertEqual(self.post_job(payload=b"different")[0], 409)
        finally:
            self.host, self.port = original_address

    def test_hard_restart_before_execution_resumes_the_same_operation(self):
        self.assert_crash_recovery("accepted", "completed")

    def test_hard_restart_during_processing_is_a_terminal_interruption(self):
        self.assert_crash_recovery("running", "failed")

    def test_hard_restart_after_pdf_rename_cannot_publish_uncommitted_success(self):
        self.assert_crash_recovery("finalized", "failed")

    def test_hard_restart_with_temporary_pdf_cannot_publish_partial_artifact(self):
        self.assert_crash_recovery("temporary", "failed")

    def assert_crash_recovery(self, phase, expected):
        import sqlite3
        original_address = self.host, self.port
        try:
            with tempfile.TemporaryDirectory(prefix="test-recovery-") as directory:
                with self.service_process(directory, phase) as child:
                    accepted = json.loads(self.post_job()[2])
                    operation = accepted["operation_id"]
                    data = Path(directory) / "data"
                    deadline = time.monotonic() + 5
                    while True:
                        with closing(sqlite3.connect(data / "jobs.sqlite3")) as db:
                            job = json.loads(db.execute("SELECT metadata FROM jobs WHERE operation_id=?", (operation,)).fetchone()[0])
                        ready = job["result"]["status"] == ("accepted" if phase == "accepted" else "running")
                        if phase in {"finalized", "temporary"}:
                            name = "archive.pdf" if phase == "finalized" else "archive.pdf.tmp"
                            ready = ready and (data / "jobs" / operation / name).exists()
                        if ready:
                            break
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.01)
                    child.kill()
                    child.wait(timeout=5)
                with self.service_process(directory):
                    result = self.esperar_terminal(operation)
                    self.assertEqual(result["status"], expected)
                    self.assertEqual(json.loads(self.post_job()[2]), accepted)
                    self.assertEqual(self.post_job(payload=b"different")[0], 409)
                    if expected == "failed":
                        self.assertEqual(result["error"]["code"], "INTERRUPTED")
                        self.assertEqual(result["artifacts"], [])
                        self.assertNotIn("text", result)
                        self.assertEqual(self.request("GET", f"/v1/ocr-jobs/{operation}/artifacts/archive-pdf",
                                         headers={"Authorization": "Bearer test-only-token"})[0], 404)
                    self.assertFalse((data / "jobs" / operation / "archive.pdf.tmp").exists())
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

    def tree_command(self, *, exit_parent=False):
        pidfile = Path(self.scratch.name) / "pids.json"
        code = """
import json, os, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
with open(sys.argv[1], 'w') as stream:
    json.dump([os.getpid(), child.pid], stream)
if sys.argv[2] != 'exit':
    time.sleep(30)
"""
        return [PYTHON, "-c", code, str(pidfile), "exit" if exit_parent else "wait"], pidfile

    def assert_tree_stopped(self, pidfile):
        pids = json.loads(pidfile.read_text())
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and any(process_running(pid) for pid in pids):
            time.sleep(0.02)
        self.assertTrue(all(not process_running(pid) for pid in pids), "Descendant survived")

    def test_timeout_terminates_a_real_process_tree(self):
        command, pidfile = self.tree_command()
        with server.engine.execution(time.monotonic() + 0.6):
            with self.assertRaises(server.engine.EngineError) as error:
                server.engine._executar(command)
        self.assertEqual(error.exception.code, "deadline_exceeded")
        self.assert_tree_stopped(pidfile)

    def test_successful_parent_cannot_leave_a_descendant_running(self):
        command, pidfile = self.tree_command(exit_parent=True)
        with server.engine.execution(time.monotonic() + 3):
            self.assertEqual(server.engine._executar(command).returncode, 0)
        self.assert_tree_stopped(pidfile)

    def test_multiple_real_subprocesses_share_one_deadline(self):
        started = time.monotonic()
        with server.engine.execution(started + 0.7):
            server.engine._executar([PYTHON, "-c", "import time; time.sleep(0.3)"])
            with self.assertRaises(server.engine.EngineError) as error:
                server.engine._executar([PYTHON, "-c", "import time; time.sleep(2)"])
        self.assertEqual(error.exception.code, "deadline_exceeded")
        self.assertLess(time.monotonic() - started, 1.5)

    def test_unbounded_tool_stdout_is_rejected_without_loading_it(self):
        with self.assertRaises(server.engine.EngineError) as error:
            server.engine._executar([PYTHON, "-c", "import sys; sys.stdout.write('x' * 1000000)"])
        self.assertEqual(error.exception.code, "artifact_too_large")

    def test_output_file_limit_terminates_a_real_writer(self):
        path = Path(self.scratch.name) / "oversized.pdf"
        code = "import sys,time; open(sys.argv[1], 'wb').write(b'x' * 1000000); time.sleep(30)"
        with self.assertRaises(server.engine.EngineError) as error:
            server.engine._executar([PYTHON, "-c", code, str(path)], watch=((path, 128),))
        self.assertEqual(error.exception.code, "artifact_too_large")
        self.assertFalse(server.engine.DEFAULT_SUPERVISOR.active)

    def test_image_preparation_uses_a_real_bounded_subprocess(self):
        from PIL import Image

        image = Path(self.scratch.name) / "source.png"
        Image.new("RGBA", (20, 20), (255, 0, 0, 0)).save(image)
        command = [PYTHON, str(server.ROOT / "engine.py"), "--flatten", str(image)]
        self.assertEqual(server.engine._executar(command).returncode, 0)
        with Image.open(image) as flattened:
            self.assertEqual(flattened.mode, "RGB")
            self.assertEqual(flattened.getpixel((0, 0)), (255, 255, 255))
        with patch.dict(os.environ, {"OCR_ENGINE_MAX_IMAGE_PIXELS": "1"}):
            self.assertEqual(server.engine._executar(command).returncode, 21)

    def test_shutdown_kills_real_descendants_and_preserves_queued_work(self):
        command, pidfile = self.tree_command()
        entered = threading.Event()

        def process(*args):
            entered.set()
            server.engine._executar(command)
            return server.engine.EngineResult("text", server.PDF_ARTIFACT, 1)

        # Use a single worker so the second job must be cancelled in the queue.
        self.httpd.runtime.close()
        with (patch.object(server, "MAX_WORKERS", 1),
              patch.object(server, "SHUTDOWN_SECONDS", 0.1),
              patch.object(server.engine, "processar", side_effect=process) as process_mock):
            self.httpd.runtime = server.JobRuntime(self.data.name)
            first = json.loads(self.post_job(key="first")[2])["operation_id"]
            self.assertTrue(entered.wait(5))
            second = json.loads(self.post_job(key="second")[2])["operation_id"]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not pidfile.exists():
                time.sleep(0.01)
            self.assertTrue(pidfile.exists())
            started = time.monotonic()
            self.httpd.runtime.close()
            self.assertLess(time.monotonic() - started, 2)
            self.assert_tree_stopped(pidfile)
            self.assertEqual(process_mock.call_count, 1)
            self.assertEqual(self.httpd.runtime.jobs[first]["result"]["status"], "failed")
            self.assertEqual(self.httpd.runtime.jobs[first]["result"]["error"]["code"], "ENGINE_UNAVAILABLE")
            self.assertEqual(self.httpd.runtime.jobs[second]["result"]["status"], "accepted")
            self.assertEqual(self.post_job(key="shutdown")[0], 503)
        self.assertEqual(self.httpd.runtime.snapshot()["inflight"], 0)
        self.assertFalse(self.httpd.runtime.supervisor.active)
        self.assertFalse(list(Path(self.scratch.name).glob("ocr-upload-*")))

    def test_authenticated_cancel_terminates_real_descendants_and_keeps_terminal_state(self):
        command, pidfile = self.tree_command()

        def process(*args):
            server.engine._executar(command)
            return server.engine.EngineResult("text", server.PDF_ARTIFACT, 1)

        with patch.object(server.engine, "processar", side_effect=process):
            accepted = json.loads(self.post_job()[2])
            operation = accepted["operation_id"]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not pidfile.exists():
                time.sleep(0.01)
            self.assertTrue(pidfile.exists())
            status, _, body = self.request(
                "DELETE", f"/v1/ocr-jobs/{operation}",
                headers={"Authorization": "Bearer test-only-token"})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["error"]["code"], "CANCELLED")
            _, unfinished = server.wait(list(self.httpd.runtime.futures), timeout=5)
            self.assertFalse(unfinished)
            self.assert_tree_stopped(pidfile)
        self.assertEqual(self.esperar_terminal(operation)["status"], "cancelled")
        self.assertFalse(self.httpd.runtime.supervisor.active)
        self.assertEqual(json.loads(self.post_job()[2]), accepted)

    def test_shutdown_allows_real_work_to_finish_within_grace(self):
        entered = threading.Event()

        def process(*args):
            entered.set()
            server.engine._executar([PYTHON, "-c", "import time; time.sleep(0.1)"])
            return server.engine.EngineResult("text", server.PDF_ARTIFACT, 1)

        with (patch.object(server, "SHUTDOWN_SECONDS", 2),
              patch.object(server.engine, "processar", side_effect=process)):
            operation = json.loads(self.post_job()[2])["operation_id"]
            self.assertTrue(entered.wait(5))
            self.httpd.runtime.close()
        self.assertEqual(self.httpd.runtime.jobs[operation]["result"]["status"], "completed")
        self.assertEqual(self.httpd.runtime.snapshot()["inflight"], 0)
        self.assertFalse(self.httpd.runtime.cancel.is_set())

    def test_main_signal_shutdown_exits_and_terminates_real_descendants(self):
        command, pidfile = self.tree_command()
        code = """
import json, signal, sys, threading
sys.path.insert(0, sys.argv[1])
import server
command = json.loads(sys.argv[2])
def motor(*args):
    server.engine._executar(command)
    return server.engine.EngineResult('text', server.PDF_ARTIFACT, 1)
server.engine.MOTORES['mock'] = motor
original_log = server._log_event
def log(event, **fields):
    if event == 'server_started':
        print(fields['port'], flush=True)
    original_log(event, **fields)
server._log_event = log
def stop():
    sys.stdin.readline()
    signal.raise_signal(signal.SIGTERM)
threading.Thread(target=stop, daemon=True).start()
server.main()
"""
        child = subprocess.Popen([PYTHON, "-c", code, str(server.ROOT), json.dumps(command)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True,
                                 env={**os.environ, "OCR_ENGINE": "mock", "OCR_MOCK_DATA_DIR": str(Path(self.data.name) / "signal-test"),
                                      "OCR_MOCK_PORT": "0",
                                      "OCR_MOCK_DEV_TOKEN": "test-only-token",
                                      "OCR_MOCK_SHUTDOWN_SECONDS": "0.1"})
        ready = queue.Queue()
        reader = threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True)
        reader.start()
        original = self.host, self.port
        try:
            self.host, self.port = "127.0.0.1", int(ready.get(timeout=5))
            self.assertEqual(self.post_job()[0], 202)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not pidfile.exists():
                time.sleep(0.01)
            self.assertTrue(pidfile.exists())
            child.stdin.write("stop\n")
            child.stdin.flush()
            self.assertEqual(child.wait(timeout=5), 0)
            self.assert_tree_stopped(pidfile)
        finally:
            self.host, self.port = original
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
            child.stdin.close()
            child.stdout.close()
            reader.join(timeout=2)

    def test_signal_during_startup_also_terminates_owned_processes(self):
        command, pidfile = self.tree_command()
        code = """
import json, signal, sys, threading
sys.path.insert(0, sys.argv[1])
import server
def health():
    server.engine._executar(json.loads(sys.argv[2]))
    return server.engine.EngineHealth(True, 'ocr-mock')
server.engine.verificar_prontidao = health
def stop():
    sys.stdin.readline()
    signal.raise_signal(signal.SIGTERM)
threading.Thread(target=stop, daemon=True).start()
server.main()
"""
        child = subprocess.Popen([PYTHON, "-c", code, str(server.ROOT), json.dumps(command)],
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, text=True,
                                 env={**os.environ, "OCR_ENGINE": "mock", "OCR_MOCK_DATA_DIR": str(Path(self.data.name) / "signal-test"),
                                      "OCR_MOCK_PORT": "0",
                                      "OCR_MOCK_DEV_TOKEN": "test-only-token",
                                      "OCR_MOCK_SHUTDOWN_SECONDS": "0.1"})
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not pidfile.exists():
                time.sleep(0.01)
            self.assertTrue(pidfile.exists())
            child.stdin.write("stop\n")
            child.stdin.flush()
            self.assertEqual(child.wait(timeout=3), 0)
            self.assert_tree_stopped(pidfile)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
            child.stdin.close()


if __name__ == "__main__":
    unittest.main()
