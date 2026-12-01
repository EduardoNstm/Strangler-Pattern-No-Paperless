"""Simulated engine/readiness/logging failures, independent of installed OCR tools."""

from __future__ import annotations

import json
import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from http_support import OCRHTTPTestCase
from http_support import server


class OCRServerUnitTests(OCRHTTPTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(server.engine, "ENGINE", "mock"))

    def test_unknown_page_count_is_omitted(self):
        with patch.object(
            server.engine,
            "processar",
            return_value=server.engine.EngineResult("text", server.PDF_ARTIFACT, None),
        ):
            _, _, body = self.post_job()
            result = self.esperar_terminal(json.loads(body)["operation_id"])
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("page_count", result)

    def test_job_failures_use_the_http_error_mapping_and_remain_terminal(self):
        cases = (
            ("input_invalid", "INPUT_INVALID", False),
            ("language_unavailable", "LANGUAGE_UNAVAILABLE", False),
            ("engine_unavailable", "ENGINE_UNAVAILABLE", True),
            ("deadline_exceeded", "DEADLINE_EXCEEDED", True),
            ("engine_failed", "INTERNAL", True),
        )
        for reason, code, retryable in cases:
            with (
                self.subTest(reason=reason),
                patch.object(
                    server.engine,
                    "processar",
                    side_effect=server.engine.EngineError(reason),
                ) as process,
            ):
                status, _, body = self.post_job(key=reason)
                self.assertEqual(status, 202)
                accepted = json.loads(body)
                result = self.esperar_terminal(accepted["operation_id"])
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error_code"], reason)
                error = result["error"]
                self.assertEqual(
                    error,
                    server._error_payload(reason, accepted["request_id"], "corr-1"),
                )
                self.assertEqual(error["code"], code)
                self.assertIs(error["retryable"], retryable)
                self.assertEqual(
                    set(error),
                    {"code", "message", "retryable", "request_id", "correlation_id"},
                )
                self.post_job(key=reason)
                self.assertEqual(
                    self.esperar_terminal(accepted["operation_id"]), result
                )
                process.assert_called_once()
                self.assertNotIn("pdf", self.httpd.runtime.jobs[accepted["operation_id"]])

    def test_unexpected_exception_is_sanitized_in_job_result(self):
        with (
            patch.object(
                server.engine,
                "processar",
                side_effect=RuntimeError("SECRET /tmp/private-document stderr"),
            ),
            self.assertLogs(server.logger, level="ERROR") as logs,
        ):
            _, _, body = self.post_job()
            result = self.esperar_terminal(json.loads(body)["operation_id"])
        self.assertEqual(result["error"]["code"], "INTERNAL")
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertNotIn("/tmp/", json.dumps(result))
        self.assertNotIn("SECRET", "".join(logs.output))
        self.assertNotIn("/tmp/", "".join(logs.output))

    @staticmethod
    def probe(command, **kwargs):
        if command == ["ocrmypdf", "--version"]:
            stdout = b"16.10.4\n"
        elif command == ["tesseract", "--list-langs"]:
            stdout = (
                b'List of available languages in "/PRIVATE_TESSDATA" (2):\neng\npor\n'
            )
        else:
            raise AssertionError("Health must not run OCR")
        return subprocess.CompletedProcess(command, 0, stdout, b"PRIVATE_STDERR")

    def test_mock_health_needs_no_external_tools_or_ocr(self):
        with (
            patch.object(server.engine.shutil, "which") as which,
            patch.object(server.engine, "_run_command") as run,
            patch.object(server.engine, "processar") as process,
        ):
            for _ in range(3):
                self.assertEqual(self.request("GET", "/health")[0], 200)
        which.assert_not_called()
        run.assert_not_called()
        process.assert_not_called()

    def test_tesseract_health_and_submissions_share_cached_version(self):
        with (
            patch.object(server.engine, "ENGINE", "tesseract"),
            patch.object(server.engine, "DEFAULT_LANGUAGE", "por+eng"),
            patch.object(server.engine.shutil, "which", side_effect=lambda name: name),
            patch.object(
                server.engine, "_run_command", side_effect=self.probe
            ) as run,
            patch.object(
                server.engine,
                "processar",
                return_value=server.engine.EngineResult("text", server.PDF_ARTIFACT, 1),
            ) as process,
        ):
            for _ in range(3):
                status, _, body = self.request("GET", "/health")
                self.assertEqual(status, 200)
                self.assertEqual(
                    json.loads(body),
                    {
                        "status": "ok",
                        "ready": True,
                        "engine": "ocrmypdf-tesseract",
                        "engine_version": "16.10.4",
                        "contract_version": "1",
                    },
                )
            process.assert_not_called()
            for key in ("first", "second"):
                accepted = json.loads(self.post_job(key=key)[2])
                self.esperar_terminal(accepted["operation_id"])
            self.assertEqual(run.call_count, 2)
            self.assertTrue(
                all(
                    c.kwargs["timeout"] == server.engine.PROBE_TIMEOUT_SECONDS
                    for c in run.call_args_list
                )
            )

    def test_missing_required_tool_is_unavailable_and_matches_openapi(self):
        spec = json.loads(self.request("GET", "/openapi.json")[2])
        schema = spec["paths"]["/health"]["get"]["responses"]["503"]["content"][
            "application/json"
        ]["schema"]
        for tool in ("ocrmypdf", "tesseract", "pdftotext", "pdfinfo", "gs"):
            server.engine._READINESS_CACHE.clear()
            with (
                self.subTest(tool=tool),
                patch.object(server.engine, "ENGINE", "tesseract"),
                patch.object(
                    server.engine.shutil,
                    "which",
                    side_effect=lambda name: None if name == tool else name,
                ),
                patch.object(server.engine, "_run_command", side_effect=self.probe),
            ):
                status, _, body = self.request("GET", "/health")
                self.assertEqual(status, 503)
                health = json.loads(body)
                self.assertFalse(health["ready"])
                self.assertEqual(health["error_code"], "engine_unavailable")
                self.assertTrue(set(schema["required"]).issubset(health))
                self.assertTrue(set(health).issubset(schema["properties"]))
                self.assertEqual(
                    schema["properties"]["status"]["const"], health["status"]
                )
                self.assertIn(
                    health["error_code"], schema["properties"]["error_code"]["enum"]
                )
                self.assertNotIn("PRIVATE", body.decode())

    def test_unknown_engine_is_unavailable_without_leaking_configuration(self):
        with (
            patch.object(server.engine, "ENGINE", "/PRIVATE_ENGINE/token"),
            patch.object(server.engine, "_run_command") as run,
        ):
            status, _, body = self.request("GET", "/health")
        self.assertEqual(status, 503)
        self.assertEqual(
            json.loads(body),
            {
                "status": "unavailable",
                "ready": False,
                "engine": "unknown",
                "contract_version": "1",
                "error_code": "configuration_error",
            },
        )
        run.assert_not_called()

    def test_default_language_and_probe_failures_are_safe(self):
        cases = (
            ("eng+deu", self.probe, "language_unavailable"),
            ("eng+", self.probe, "configuration_error"),
            ("eng", FileNotFoundError("PRIVATE_PATH"), "engine_unavailable"),
            (
                "eng",
                subprocess.TimeoutExpired("PRIVATE_COMMAND", 3),
                "readiness_timeout",
            ),
        )
        for language, probe, code in cases:
            server.engine._READINESS_CACHE.clear()
            with (
                self.subTest(code=code),
                patch.object(server.engine, "ENGINE", "tesseract"),
                patch.object(server.engine, "DEFAULT_LANGUAGE", language),
                patch.object(
                    server.engine, "_versao_identificada", return_value="16.10.4"
                ),
                patch.object(
                    server.engine.shutil, "which", side_effect=lambda name: name
                ),
                patch.object(server.engine, "_run_command", side_effect=probe),
            ):
                status, _, body = self.request("GET", "/health")
                self.assertEqual(status, 503)
                self.assertEqual(json.loads(body)["error_code"], code)
                self.assertNotIn("PRIVATE", body.decode())

    def test_version_probe_failures_are_cached_and_never_exposed(self):
        for failure in (
            FileNotFoundError("PRIVATE_PATH"),
            subprocess.TimeoutExpired("PRIVATE_COMMAND", 3),
            subprocess.CompletedProcess(
                [], 0, b"PRIVATE_PATH/token", b"PRIVATE_STDERR"
            ),
            subprocess.CompletedProcess([], 1, b"16.10.4", b"PRIVATE_STDERR"),
            subprocess.CompletedProcess([], 0, b"1" * 1000 + b".0", b""),
        ):
            server.engine._versao_identificada.cache_clear()
            with (
                self.subTest(failure=type(failure)),
                patch.object(server.engine, "ENGINE", "tesseract"),
                patch.object(
                    server.engine.shutil, "which", side_effect=lambda name: name
                ),
                patch.object(
                    server.engine,
                    "_run_command",
                    **(
                        {"side_effect": failure}
                        if isinstance(failure, Exception)
                        else {"return_value": failure}
                    ),
                ) as run,
            ):
                for _ in range(2):
                    server.engine._READINESS_CACHE.clear()
                    status, _, body = self.request("GET", "/health")
                    self.assertEqual(status, 503)
                    self.assertEqual(
                        json.loads(body)["error_code"], "engine_version_unavailable"
                    )
                    self.assertNotIn("engine_version", json.loads(body))
                    self.assertNotIn("PRIVATE", body.decode())
                self.assertEqual(run.call_count, 1)

    def test_readiness_rechecks_after_ttl_without_repeating_version_probe(self):
        with (
            patch.object(server.engine, "ENGINE", "tesseract"),
            patch.object(server.engine.shutil, "which", side_effect=lambda name: name),
            patch.object(
                server.engine, "_run_command", side_effect=self.probe
            ) as run,
        ):
            self.assertTrue(server.engine.verificar_prontidao().ready)
            key = (server.engine.ENGINE, server.engine.DEFAULT_LANGUAGE)
            expiry, health = server.engine._READINESS_CACHE[key]
            server.engine._READINESS_CACHE[key] = (expiry - 31, health)
            self.assertTrue(server.engine.verificar_prontidao().ready)
            self.assertEqual(
                [c.args[0] for c in run.call_args_list].count(
                    ["ocrmypdf", "--version"]
                ),
                1,
            )
            self.assertEqual(
                [c.args[0] for c in run.call_args_list].count(
                    ["tesseract", "--list-langs"]
                ),
                2,
            )

    def log_events(self, captured, terminal="ocr_job_completed"):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            events = [
                json.loads(record.getMessage()) for record in list(captured.records)
            ]
            if any(event["event"] == terminal for event in events):
                return events
            time.sleep(0.001)
        self.fail("Terminal log event missing")

    def test_correlated_lifecycle_and_replay_do_not_duplicate_processing(self):
        with (
            self.assertLogs(server.logger, level="INFO") as logs,
            patch.object(
                server.engine, "processar", wraps=server.engine.processar
            ) as process,
        ):
            accepted = json.loads(self.post_job()[2])
            self.esperar_terminal(accepted["operation_id"])
            replay = json.loads(self.post_job()[2])
            events = self.log_events(logs)
            process.assert_called_once()
        self.assertEqual(replay, accepted)
        lifecycle = [e for e in events if e["event"].startswith("ocr_job_")]
        self.assertEqual(
            [e["event"] for e in lifecycle],
            [
                "ocr_job_accepted",
                "ocr_job_queued",
                "ocr_job_dequeued",
                "ocr_job_started",
                "ocr_job_completed",
                "ocr_job_reused",
            ],
        )
        for event in lifecycle:
            for key, value in {
                "operation_id": accepted["operation_id"],
                "task_id": "task-1",
                "correlation_id": "corr-1",
                "engine": "ocr-mock",
                "engine_version": "1.0",
                "mime_type": "application/pdf",
                "input_bytes": len(server.PDF_ARTIFACT),
            }.items():
                self.assertEqual(event[key], value)
        completed = next(e for e in lifecycle if e["event"] == "ocr_job_completed")
        self.assertEqual(completed["output_bytes"], len(server.PDF_ARTIFACT))
        self.assertEqual(completed["page_count"], 1)

    def test_processing_duration_is_independent_of_http_duration(self):
        entered = threading.Event()
        release = threading.Event()
        posted = threading.Event()
        original_log = server._log_event

        def log(event, **fields):
            original_log(event, **fields)
            if event == "http_access" and fields.get("status") == 202:
                posted.set()

        def process(*args):
            entered.set()
            self.assertTrue(release.wait(2))
            return server.engine.EngineResult("text", server.PDF_ARTIFACT, None)

        with (
            self.assertLogs(server.logger, level="INFO") as logs,
            patch.object(server.engine, "processar", side_effect=process),
            patch.object(server, "_log_event", side_effect=log),
            patch.object(server, "time", wraps=server.time) as clock,
        ):
            clock.monotonic.return_value = 100.0
            try:
                accepted = json.loads(self.post_job()[2])
                self.assertTrue(entered.wait(2))
                self.assertTrue(posted.wait(2))
                clock.monotonic.return_value = 100.06
            finally:
                release.set()
            self.esperar_terminal(accepted["operation_id"])
            events = self.log_events(logs)
        http = next(
            e for e in events if e["event"] == "http_access" and e.get("status") == 202
        )
        completed = next(e for e in events if e["event"] == "ocr_job_completed")
        self.assertGreaterEqual(completed["duration_ms"], 60)
        self.assertGreater(completed["duration_ms"], http["duration_ms"] + 40)
        self.assertNotIn("page_count", completed)

    def test_expiration_is_logged_once_only_when_removed(self):
        with self.assertLogs(server.logger, level="INFO") as logs:
            accepted = json.loads(self.post_job()[2])
            operation = accepted["operation_id"]
            self.esperar_terminal(operation)
            self.log_events(logs)
            self.assertFalse(
                any(
                    json.loads(r.getMessage())["event"] == "ocr_job_expired"
                    for r in logs.records
                )
            )
            with server.LOCK:
                self.httpd.runtime.jobs[operation]["expires_at_epoch"] = 0
            for _ in range(2):
                self.assertEqual(
                    self.request(
                        "GET",
                        f"/v1/ocr-jobs/{operation}",
                        headers={"Authorization": "Bearer test-only-token"},
                    )[0],
                    404,
                )
            events = self.log_events(logs, "ocr_job_expired")
        expired = [e for e in events if e["event"] == "ocr_job_expired"]
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0]["operation_id"], operation)
        self.assertEqual(expired[0]["status"], "expired")
        self.assertNotIn(operation, self.httpd.runtime.jobs)
        self.assertNotIn("idem-1", self.httpd.runtime.idempotency)

    def test_header_options_correlation_mismatch_rejects_before_processing(self):
        options = self.options()
        content_type, body = self.multipart(b"input", options)
        with patch.object(server.engine, "processar") as process:
            status, _, body = self.request(
                "POST",
                "/v1/ocr-jobs",
                body=body,
                headers={
                    "Authorization": "Bearer test-only-token",
                    "Content-Type": content_type,
                    "Idempotency-Key": "key",
                    "X-Correlation-ID": "other-correlation",
                },
            )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "correlation_mismatch")
        process.assert_not_called()
        self.assertFalse(self.httpd.runtime.jobs)

    def test_missing_header_uses_original_options_identifiers_on_replay(self):
        content_type, body = self.multipart(b"input", self.options())
        headers = {
            "Authorization": "Bearer test-only-token",
            "Content-Type": content_type,
            "Idempotency-Key": "key",
        }
        with self.assertLogs(server.logger, level="INFO") as logs:
            first = json.loads(
                self.request("POST", "/v1/ocr-jobs", body=body, headers=headers)[2]
            )
            self.esperar_terminal(first["operation_id"])
            headers["X-Correlation-ID"] = "corr-1"
            replay = json.loads(
                self.request("POST", "/v1/ocr-jobs", body=body, headers=headers)[2]
            )
            events = self.log_events(logs, "ocr_job_reused")
        self.assertEqual(first, replay)
        reused = next(e for e in events if e["event"] == "ocr_job_reused")
        self.assertEqual(reused["correlation_id"], "corr-1")
        self.assertEqual(reused["task_id"], "task-1")

    def test_success_and_failure_logs_do_not_contain_sensitive_markers(self):
        for failure in (False, True):
            with (
                self.subTest(failure=failure),
                self.assertLogs(server.logger, level="INFO") as logs,
                patch.object(server, "TOKEN", "PRIVATE_TOKEN"),
            ):
                options = self.options()
                options["filename"] = "PRIVATE_FILENAME.pdf"
                content_type, body = self.multipart(b"PRIVATE_INPUT_BYTES", options)
                body = body.replace(b"sample.pdf", b"PRIVATE_FILENAME.pdf")
                result = server.engine.EngineResult(
                    "PRIVATE_EXTRACTED_TEXT", b"%PDF-PRIVATE_OUTPUT_BYTES", 1
                )
                behavior = (
                    {
                        "side_effect": RuntimeError(
                            "PRIVATE_STDERR /PRIVATE_PATH PRIVATE_EXTRACTED_TEXT"
                        )
                    }
                    if failure
                    else {"return_value": result}
                )
                with patch.object(server.engine, "processar", **behavior):
                    accepted = json.loads(
                        self.request(
                            "POST",
                            "/v1/ocr-jobs",
                            body=body,
                            headers={
                                "Authorization": "Bearer PRIVATE_TOKEN",
                                "Content-Type": content_type,
                                "Idempotency-Key": str(failure),
                                "X-Correlation-ID": "corr-1",
                            },
                        )[2]
                    )
                    self.esperar_terminal(accepted["operation_id"])
                    events = self.log_events(
                        logs, "ocr_job_failed" if failure else "ocr_job_completed"
                    )
                self.request(
                    "GET", "/PRIVATE_PATH/PRIVATE_FILENAME.pdf?token=PRIVATE_TOKEN"
                )
            captured = "".join(logs.output)
            self.assertNotIn("PRIVATE_", captured)
            self.assertNotIn("Authorization", captured)
            self.assertNotIn("Traceback", captured)
            self.assertNotIn("multipart", captured)
            if failure:
                terminal = [
                    e
                    for e in events
                    if e["event"] in {"ocr_job_failed", "ocr_job_completed"}
                ]
                self.assertEqual(len(terminal), 1)
                self.assertEqual(terminal[0]["event"], "ocr_job_failed")
                self.assertEqual(terminal[0]["error_code"], "engine_failed")
                self.assertEqual(terminal[0]["status"], "failed")

    def test_startup_logs_cached_engine_identity_and_readiness(self):
        httpd = Mock(server_port=8080)
        httpd.runtime.snapshot.return_value = {}
        httpd.serve_forever.side_effect = KeyboardInterrupt
        with (
            self.assertLogs(server.logger, level="INFO") as logs,
            patch.object(server, "ThreadingHTTPServer", return_value=httpd),
            patch.object(server.logging, "basicConfig"),
        ):
            server.main()
        started = next(
            json.loads(r.getMessage())
            for r in logs.records
            if json.loads(r.getMessage())["event"] == "server_started"
        )
        self.assertEqual(
            started,
            {
                "event": "server_started",
                "port": 8080,
                "engine": "ocr-mock",
                "engine_version": "1.0",
                "contract_version": "1",
                "status": "ok",
                "ready": True,
            },
        )
        httpd.server_close.assert_called_once()

    def test_processing_and_logging_never_hold_the_job_lock(self):
        class ObservedLock:
            def __init__(self):
                self.lock = threading.Lock()
                self.owner = None

            def __enter__(self):
                self.lock.acquire()
                self.owner = threading.get_ident()

            def __exit__(self, *args):
                self.owner = None
                self.lock.release()

        lock = ObservedLock()
        original_log = server._log_event
        original_process = server.engine.processar

        def check_log(event, **fields):
            self.assertNotEqual(lock.owner, threading.get_ident())
            original_log(event, **fields)

        def check_process(*args):
            self.assertNotEqual(lock.owner, threading.get_ident())
            return original_process(*args)

        with (
            patch.object(server, "LOCK", lock),
            patch.object(server, "_log_event", side_effect=check_log),
            patch.object(server.engine, "processar", side_effect=check_process),
            self.assertLogs(server.logger, level="INFO") as logs,
        ):
            accepted = json.loads(self.post_job()[2])
            self.esperar_terminal(accepted["operation_id"])
            self.log_events(logs)
            job = self.httpd.runtime.jobs[accepted["operation_id"]]
            self.assertTrue(
                all(
                    isinstance(value, (str, int))
                    for value in job["log_context"].values()
                )
            )
            self.assertNotIn("document", job)
            self.assertNotIn("handler", job)
            self.post_job()
            with lock:
                job["expires_at_epoch"] = 0
            self.request(
                "GET",
                f"/v1/ocr-jobs/{accepted['operation_id']}",
                headers={"Authorization": f"Bearer {server.TOKEN}"},
            )
            self.log_events(logs, "ocr_job_expired")

    def test_engine_error_with_unrecognized_code_is_sanitized(self):
        with (
            patch.object(
                server.engine,
                "processar",
                side_effect=server.engine.EngineError("PRIVATE_TEXT /PRIVATE_PATH"),
            ),
            self.assertLogs(server.logger, level="INFO") as logs,
        ):
            accepted = json.loads(self.post_job()[2])
            result = self.esperar_terminal(accepted["operation_id"])
            events = self.log_events(logs, "ocr_job_failed")
        self.assertEqual(result["error_code"], "engine_failed")
        self.assertNotIn("PRIVATE_", json.dumps(events))

    def test_readiness_rejects_missing_image_support(self):
        with (
            patch.object(server.engine, "ENGINE", "tesseract"),
            patch.object(server.engine, "_versao_identificada", return_value="16.10.4"),
            patch.object(server.engine.shutil, "which", side_effect=lambda name: name),
            patch.dict(sys.modules, {"PIL": None}),
        ):
            status, _, body = self.request("GET", "/health")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["error_code"], "engine_unavailable")


class ServiceAuthenticationTests(OCRHTTPTestCase):
    """A shared service credential protects every operation/artifact route."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(server.engine, "ENGINE", "mock"))
        self.good_token = "synthetic-valid-service-credential"
        self.bad_token = "synthetic-invalid-service-credential"
        self.document = b"synthetic-private-document-content"
        self.filename = "synthetic-private-original-name.pdf"
        self.enterContext(patch.object(server, "TOKEN", self.good_token))
        # Deliberately distinct from the uploaded document, so auth errors and
        # logs cannot be confused with the authorized OCR output.
        self.pdf = server.PDF_ARTIFACT + b"\n% authentication-test-artifact\n"
        self.process = self.enterContext(
            patch.object(
                server.engine,
                "processar",
                return_value=server.engine.EngineResult(
                    "service OCR result", self.pdf, 1
                ),
            )
        )
        self.logs = self.enterContext(self.assertLogs(server.logger, level="INFO"))

    def tearDown(self):
        super().tearDown()
        # Include terminal worker events emitted after the last HTTP response.
        self.assert_private_data_absent((None, {}, b""))

    def credentials(self):
        # Labels alone appear in subtest diagnostics, never header values.
        return (
            ("missing", {}),
            ("incorrect", {"Authorization": f"Bearer {self.bad_token}"}),
            ("non_ascii", {"Authorization": f"Bearer {self.bad_token}\u00e9"}),
            ("bare", {"Authorization": self.good_token}),
            ("scheme", {"Authorization": f"Basic {self.good_token}"}),
            ("empty", {"Authorization": "Bearer"}),
            ("extra", {"Authorization": f"Bearer {self.good_token} extra"}),
            ("valid", {"Authorization": f"Bearer {self.good_token}"}),
        )

    def assert_private_data_absent(self, response):
        captured = (
            str(response[1])
            + response[2].decode("utf-8", errors="replace")
            + "\n".join(self.logs.output)
        ).casefold()
        markers = (
            self.good_token,
            self.bad_token,
            "Authorization",
            self.document.decode(),
            "multipart",
            "Content-Disposition",
            self.filename,
        )
        # assertNotIn would print both the marker and the captured secret on failure.
        self.assertFalse(
            any(marker.casefold() in captured for marker in markers),
            "Private request data appeared in a response or log",
        )

    def submit(self, headers, key):
        options = self.options()
        options["filename"] = self.filename
        content_type, body = self.multipart(self.document, options)
        body = body.replace(b"sample.pdf", self.filename.encode())
        return self.request(
            "POST",
            "/v1/ocr-jobs",
            body=body,
            headers={
                **headers,
                "Content-Type": content_type,
                "Content-Length": str(len(body)),
                "Idempotency-Key": key,
                "X-Correlation-ID": options["correlation_id"],
            },
        )

    def assert_unauthorized(self, response):
        self.assert_private_data_absent(response)
        status, headers, body = response
        self.assertEqual(status, 401)
        self.assertEqual(headers.get_content_type(), "application/json")
        error = json.loads(body)
        self.assertEqual(
            set(error),
            {"code", "message", "retryable", "request_id", "correlation_id", "error"},
        )
        # Match the public contract independently of the implementation catalog.
        self.assertEqual(error["code"], "UNAUTHORIZED")
        self.assertEqual(error["error"], "unauthorized")
        self.assertIs(error["retryable"], False)
        self.assertTrue(bool(error["request_id"]))
        self.assertTrue(bool(error["message"]))

    def create_operation(self):
        response = self.submit(
            {"Authorization": f"Bearer {self.good_token}"}, "created"
        )
        self.assertEqual(response[0], 202)
        self.assert_private_data_absent(response)
        accepted = json.loads(response[2])
        result = self.esperar_terminal(accepted["operation_id"])
        self.assertEqual(result["operation_id"], accepted["operation_id"])
        self.assertEqual(result["status"], "completed")
        return accepted, result

    def test_post_authentication_rejects_without_any_processing_side_effects(self):
        for label, headers in self.credentials():
            with self.subTest(credentials=label):
                with server.LOCK:
                    jobs_before = dict(self.httpd.runtime.jobs)
                    keys_before = dict(self.httpd.runtime.idempotency)
                response = self.submit(headers, f"post-{label}")
                self.assert_private_data_absent(response)
                if label != "valid":
                    self.assert_unauthorized(response)
                    with server.LOCK:
                        self.assertTrue(
                            self.httpd.runtime.jobs == jobs_before, "Rejected POST changed jobs"
                        )
                        self.assertTrue(
                            self.httpd.runtime.idempotency == keys_before,
                            "Rejected POST changed idempotency",
                        )
                    self.assertEqual(self.process.call_count, 0)
                    self.assertEqual(len(self.workers), 0)
                else:
                    self.assertEqual(response[0], 202)
                    accepted = json.loads(response[2])
                    result = self.esperar_terminal(accepted["operation_id"])
                    self.assertEqual(result["operation_id"], accepted["operation_id"])
                    self.assertTrue(
                        result["text"] == "service OCR result", "Unexpected OCR output"
                    )
                    self.assertEqual(self.process.call_count, 1)
                    with server.LOCK:
                        self.assertEqual(set(self.httpd.runtime.jobs), {accepted["operation_id"]})
                        self.assertEqual(
                            self.httpd.runtime.idempotency[f"post-{label}"][1],
                            accepted["operation_id"],
                        )
                    self.assert_private_data_absent(response)

    def test_known_operation_id_still_requires_service_authentication(self):
        accepted, result = self.create_operation()
        for label, headers in self.credentials():
            with self.subTest(credentials=label):
                response = self.request(
                    "GET", f"/v1/ocr-jobs/{accepted['operation_id']}", headers=headers
                )
                self.assert_private_data_absent(response)
                if label == "valid":
                    self.assertEqual(response[0], 200)
                    self.assertEqual(json.loads(response[2]), result)
                    self.assertEqual(
                        json.loads(response[2])["operation_id"],
                        accepted["operation_id"],
                    )
                    self.assert_private_data_absent(response)
                else:
                    self.assert_unauthorized(response)
        self.assertEqual(self.process.call_count, 1)

    def test_known_artifact_still_requires_service_authentication(self):
        accepted, result = self.create_operation()
        artifact = result["artifacts"][0]
        for label, headers in self.credentials():
            with self.subTest(credentials=label):
                response = self.request(
                    "GET",
                    f"/v1/ocr-jobs/{accepted['operation_id']}/artifacts/{artifact['id']}",
                    headers=headers,
                )
                self.assert_private_data_absent(response)
                if label == "valid":
                    self.assertEqual(response[0], 200)
                    self.assertEqual(response[1].get_content_type(), "application/pdf")
                    self.assertTrue(
                        response[2] == self.pdf, "Artifact belongs to another operation"
                    )
                    self.assertEqual(
                        hashlib.sha256(response[2]).hexdigest(), artifact["sha256"]
                    )
                    self.assertEqual(len(response[2]), artifact["size_bytes"])
                    self.assertEqual(
                        response[1]["Digest"], f"sha-256={artifact['sha256']}"
                    )
                    self.assert_private_data_absent(response)
                else:
                    self.assert_unauthorized(response)
        self.assertEqual(self.process.call_count, 1)

    def test_health_and_openapi_remain_public(self):
        for path in ("/health", "/openapi.json"):
            for label, headers in self.credentials():
                with self.subTest(path=path, credentials=label):
                    self.assertEqual(self.request("GET", path, headers=headers)[0], 200)
        self.assertEqual(self.process.call_count, 0)
        self.assertEqual(self.httpd.runtime.jobs, {})
        self.assertEqual(self.httpd.runtime.idempotency, {})


class RejectedUploadDrainTests(unittest.TestCase):
    def handler(self, length):
        handler = server.OCRMockHandler.__new__(server.OCRMockHandler)
        handler.headers = {"Content-Length": length}
        handler.connection = Mock()
        handler.connection.gettimeout.return_value = 7.0
        handler.rfile = Mock()
        handler.rfile.read1.side_effect = lambda limit: b"x" * limit
        return handler

    def test_drain_has_a_byte_limit_and_restores_socket_timeout(self):
        handler = self.handler(str(10**9))
        with (
            patch.object(server, "MAX_DOCUMENT_BYTES", 32),
            patch.object(server.time, "monotonic", return_value=0.0),
        ):
            handler._discard_rejected_upload()
        self.assertEqual(
            [call.args[0] for call in handler.rfile.read1.call_args_list], [65536, 32]
        )
        self.assertEqual(handler.connection.settimeout.call_args.args, (7.0,))

    def test_drain_uses_a_total_deadline(self):
        handler = self.handler(str(10**9))
        with patch.object(server.time, "monotonic", side_effect=[0.0, 0.25, 1.0]):
            handler._discard_rejected_upload()
        self.assertEqual(handler.rfile.read1.call_count, 1)
        self.assertEqual(
            [call.args[0] for call in handler.connection.settimeout.call_args_list],
            [0.75, 7.0],
        )

    def test_drain_tolerates_disconnects_and_invalid_lengths(self):
        handler = self.handler("100")
        handler.rfile.read1.side_effect = OSError("disconnected")
        handler._discard_rejected_upload()
        self.assertEqual(handler.connection.settimeout.call_args.args, (7.0,))
        for length in ("invalid", "-1", "0"):
            with self.subTest(length=length):
                handler = self.handler(length)
                handler._discard_rejected_upload()
                self.assertEqual(handler.rfile.read1.call_count, 0)


class ServiceStartupAuthenticationTests(unittest.TestCase):
    def test_normal_startup_rejects_missing_or_empty_token_in_isolated_process(self):
        # Allow only OS necessities: no inherited service, cloud or Paperless secrets.
        environment = {
            key: os.environ[key]
            for key in ("SystemRoot", "WINDIR", "TEMP", "TMP")
            if key in os.environ
        }
        environment.update(OCR_ENGINE="mock", OCR_MOCK_PORT="0")
        python = sys._base_executable if os.name == "nt" else sys.executable
        with tempfile.TemporaryDirectory(prefix="test-ocr-no-token-") as directory:
            for label in ("missing", "empty"):
                with self.subTest(configuration=label):
                    child_env = dict(environment)
                    if label == "empty":
                        child_env["OCR_MOCK_DEV_TOKEN"] = ""
                    result = subprocess.run(
                        [python, "-E", "-s", str(Path(server.__file__).resolve())],
                        cwd=directory,
                        env=child_env,
                        capture_output=True,
                        timeout=5,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(result.stdout == b"", "Unexpected startup output")
                    self.assertTrue(
                        result.stderr.strip() == b"OCR_MOCK_DEV_TOKEN must be set",
                        "Startup did not reject missing service credentials safely",
                    )


if __name__ == "__main__":
    unittest.main()
