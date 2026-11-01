# ruff: noqa: INP001
"""Regression checks for E2E evidence and failure handling without Docker."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUPPORT = ROOT / "tests/integration/support"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RealE2ETests(unittest.TestCase):
    def setUp(self):
        self.runtime = load("test_runtime", SUPPORT / "ocr_e2e_runtime.py")
        self.harness = load("test_harness", SUPPORT / "ocr_e2e_harness.py")
        with mock.patch.dict(sys.modules, {"ocr_e2e_runtime": self.runtime}):
            self.worker = load("test_real_worker", SUPPORT / "ocr_e2e_real_worker.py")
        with mock.patch.dict(sys.modules, {"support.ocr_e2e_harness": self.harness}):
            self.scenario = load(
                "test_real_scenario",
                ROOT / "tests/integration/test_ocr_acl_real_e2e.py",
            )

    def test_mock_health_requires_contract_engine_name(self):
        with mock.patch.dict(sys.modules, {"ocr_e2e_runtime": self.runtime}):
            worker = load("test_mock_worker", SUPPORT / "ocr_e2e_worker.py")
        worker.validate_mock_health(
            {"status": "ok", "ready": True, "engine": "ocr-mock"},
        )
        for engine in (None, "mock", "ocrmypdf-tesseract"):
            with self.subTest(engine=engine), self.assertRaises(AssertionError):
                worker.validate_mock_health(
                    {"status": "ok", "ready": True, "engine": engine},
                )

    def test_real_health_accepts_extended_metadata_and_rejects_mock(self):
        self.worker.validate_real_health(
            {
                "status": "ok",
                "ready": True,
                "engine": "ocrmypdf-tesseract",
                "contract_version": "1",
                "extra": {"new": True},
            },
        )
        for health in (
            {"status": "ok"},
            {"status": "ok", "ready": True, "engine": "mock"},
            {"status": "ok", "ready": False, "engine": "ocrmypdf-tesseract"},
        ):
            with (
                self.subTest(health=health),
                self.assertRaises(self.runtime.CheckFailed),
            ):
                self.worker.validate_real_health(health)

    def test_scanned_fixture_is_pixels_only_and_unique(self):
        from PIL import Image

        first = self.worker.make_scanned_png("1" * 32)
        second = self.worker.make_scanned_png("2" * 32)
        self.assertEqual(first, self.worker.make_scanned_png("1" * 32))
        self.assertNotEqual(
            hashlib.sha256(first).digest(),
            hashlib.sha256(second).digest(),
        )
        with Image.open(io.BytesIO(first)) as image:
            image.load()
            self.assertEqual(image.mode, "RGB")
            self.assertEqual(image.size, (2400, 1100))
            self.assertAlmostEqual(image.info["dpi"][0], 300, places=1)
            self.assertEqual(set(image.info), {"dpi"})
        self.assertNotIn(b"BIBLIOTECA", first)

    def test_recognition_requires_all_words_and_normalizes_case_spacing(self):
        self.worker.recognized("biblioteca\n  Documento\tCENTRAL extra")
        for text in (
            "",
            "OCR mock result",
            "BIBLIOTECA DOCUMENTO",
            "XBIBLIOTECA DOCUMENTO CENTRAL",
        ):
            with self.subTest(text=text), self.assertRaises(self.runtime.CheckFailed):
                self.worker.recognized(text)

    def test_missing_acl_cannot_be_replaced_by_service_health(self):
        result = {"task_id": "task", "document_id": 17}
        with mock.patch.object(self.harness, "events", return_value=[]):
            with self.assertRaisesRegex(
                pytest.fail.Exception,
                "ACL_COMPLETION_MISSING",
            ):
                self.harness.correlated_events(None, result)

    def test_remote_operation_must_match_task_engine_and_completion(self):
        acl = {"operation_id": "operation", "engine": "ocrmypdf-tesseract"}
        event = {
            "event": "ocr_job_completed",
            "status": "completed",
            "operation_id": "operation",
            "task_id": "task",
            "engine": "ocrmypdf-tesseract",
        }
        result = {"task_id": "task", "document_id": 17}
        self.assertEqual(
            self.scenario.real_operation(acl, [event], result),
            "operation",
        )
        for changed in (
            {"task_id": "another"},
            {"operation_id": "another"},
            {"engine": "mock"},
            {"status": "running"},
        ):
            with (
                self.subTest(changed=changed),
                self.assertRaises(pytest.fail.Exception),
            ):
                self.scenario.real_operation(acl, [{**event, **changed}], result)
        with self.assertRaisesRegex(
            pytest.fail.Exception,
            "DEV04_OPERATION_ID_REQUIRED",
        ):
            self.scenario.real_operation({}, [event], result)

    def test_effective_configuration_wins_over_environment_before_upload(self):
        config = types.SimpleNamespace(
            mode="force",
            output_type="pdf",
            language="eng",
            archive_file_generation="auto",
        )
        modules = {
            "paperless.config": types.SimpleNamespace(
                OcrConfig=lambda: config,
                RemoteOCRConfig=lambda: types.SimpleNamespace(
                    remote_ocr_by_default=True,
                ),
            ),
            "paperless.models": types.SimpleNamespace(
                ApplicationConfiguration=types.SimpleNamespace(
                    objects=types.SimpleNamespace(exists=lambda: True),
                ),
            ),
            "paperless.parsers.registry": types.SimpleNamespace(
                get_parser_registry=mock.Mock(),
            ),
            "paperless_ocr_acl.parser": types.SimpleNamespace(
                ACLDocumentParser=object(),
                OCRACLConfig=lambda: types.SimpleNamespace(
                    endpoint="http://ocr-mock:8080",
                    api_token="test",
                    max_document_bytes=99999,
                ),
                route_to_acl_if_eligible=mock.Mock(),
            ),
        }
        with (
            mock.patch.dict(sys.modules, modules),
            mock.patch.dict(
                os.environ,
                PAPERLESS_OCR_MODE="auto",
                OCR_E2E_AVAILABLE_LANGUAGES='["eng"]',
            ),
            mock.patch.object(self.worker, "services_available"),
        ):
            for field, value, code in (
                ("mode", "force", "EFFECTIVE_MODE_NOT_AUTO"),
                ("output_type", "pdfa", "EFFECTIVE_OUTPUT_NOT_PDF"),
                ("language", "por", "EFFECTIVE_LANGUAGE_UNAVAILABLE"),
                ("archive_file_generation", "never", "EFFECTIVE_ARCHIVE_DISABLED"),
            ):
                (
                    config.mode,
                    config.output_type,
                    config.language,
                    config.archive_file_generation,
                ) = "auto", "pdf", "eng", "auto"
                setattr(config, field, value)
                with (
                    self.subTest(field=field),
                    self.assertRaisesRegex(self.runtime.CheckFailed, code),
                ):
                    self.worker.prerequisites("scan.png", b"png")
        modules["paperless.parsers.registry"].get_parser_registry.assert_not_called()

    def test_permission_search_regression_fails_after_remote_evidence(self):
        with mock.patch.dict(
            sys.modules,
            {
                "support.ocr_e2e_harness": self.harness,
                "test_ocr_acl_real_e2e": self.scenario,
            },
        ):
            permissions = load(
                "test_permissions_scenario",
                ROOT / "tests/integration/test_ocr_acl_permissions_e2e.py",
            )
        result = {
            "task_id": "task",
            "document_id": 17,
            "rejected_filenames": ["denied-unique.png"],
            "validation_failures": ["GRANTED_HTTP_BODY_SEARCH_MISSING"],
        }
        completed = {
            "event": "ocr_job_completed",
            "status": "completed",
            "operation_id": "operation",
            "task_id": "task",
            "engine": "ocrmypdf-tesseract",
        }
        with (
            mock.patch.object(
                permissions,
                "compose_run",
                return_value=types.SimpleNamespace(stdout="eng"),
            ),
            mock.patch.object(
                permissions, "run_worker", side_effect=[result, {}]
            ) as run,
            mock.patch.object(
                permissions,
                "correlated_events",
                return_value=({"operation_id": "operation"}, [completed]),
            ),
            self.assertRaisesRegex(
                pytest.fail.Exception, "OBJECT_PERMISSION_HTTP_SEARCH_REGRESSION"
            ),
        ):
            permissions.test_ocr_preserves_ordinary_user_permissions(
                None,
                360,
                {"username": "unused", "password": "unused"},
            )
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.kwargs["entrypoint"], "verify_remote")

    def test_remote_artifact_hash_is_operation_specific(self):
        archive = b"%PDF-synthetic-test-only"
        digest = hashlib.sha256(archive).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.pdf"
            path.write_bytes(archive)
            document = types.SimpleNamespace(archive_path=path)
            context = {
                "task_id": "task",
                "document_id": 17,
                "operation_id": "operation",
                "archive_sha256": digest,
            }
            payload = {
                "operation_id": "operation",
                "status": "completed",
                "engine": "ocrmypdf-tesseract",
                "text": "BIBLIOTECA DOCUMENTO CENTRAL",
                "artifacts": [
                    {
                        "id": "archive-pdf",
                        "media_type": "application/pdf",
                        "size_bytes": len(archive),
                        "sha256": digest,
                    },
                ],
            }
            client = mock.MagicMock()
            client.__enter__.return_value.get.return_value = types.SimpleNamespace(
                status_code=200,
                json=lambda: payload,
            )
            modules = {
                "documents.models": types.SimpleNamespace(
                    Document=types.SimpleNamespace(
                        objects=types.SimpleNamespace(get=lambda **kwargs: document),
                    ),
                ),
                "paperless_ocr_acl.parser": types.SimpleNamespace(
                    OCRACLConfig=lambda: types.SimpleNamespace(
                        endpoint="http://ocr-mock:8080",
                        api_token="never-log-this",
                    ),
                ),
            }
            with (
                mock.patch.dict(sys.modules, modules),
                mock.patch.dict(os.environ, OCR_E2E_REMOTE_CONTEXT=json.dumps(context)),
                mock.patch.object(self.worker, "bootstrap"),
                mock.patch.object(self.worker.httpx, "Client", return_value=client),
                mock.patch("sys.stdout", new=io.StringIO()) as output,
            ):
                self.worker.verify_remote()
                payload["artifacts"][0]["sha256"] = "0" * 64
                with self.assertRaisesRegex(
                    self.runtime.CheckFailed,
                    "REMOTE_ARCHIVE_SHA256_MISMATCH",
                ):
                    self.worker.verify_remote()
                self.assertNotIn("never-log-this", output.getvalue())

    def test_polling_stops_on_terminal_failure_and_deadline(self):
        manager = mock.Mock()
        manager.filter.return_value.first.return_value = types.SimpleNamespace(
            status="failure",
        )
        model = types.SimpleNamespace(
            objects=manager,
            Status=types.SimpleNamespace(
                FAILURE="failure",
                REVOKED="revoked",
                SUCCESS="success",
            ),
        )
        modules = {
            "documents.models": types.SimpleNamespace(PaperlessTask=model),
            "django.db": types.SimpleNamespace(close_old_connections=lambda: None),
        }
        with (
            mock.patch.dict(sys.modules, modules),
            mock.patch.dict(os.environ, OCR_E2E_TIMEOUT_SECONDS="1"),
        ):
            with self.assertRaisesRegex(
                self.runtime.CheckFailed,
                "TASK_TERMINAL_FAILURE",
            ):
                self.runtime.wait_for_task("task")
            manager.filter.return_value.first.return_value = None
            with mock.patch.object(self.runtime.time, "monotonic", side_effect=[0, 2]):
                with self.assertRaisesRegex(
                    self.runtime.CheckFailed,
                    "TASK_DEADLINE_EXCEEDED",
                ):
                    self.runtime.wait_for_task("task")

    def test_task_relation_precedes_filename_and_ambiguous_fallback_fails(self):
        manager = mock.Mock()
        document = types.SimpleNamespace(
            pk=17,
            original_filename="unique.png",
            archive_path=mock.Mock(),
        )
        manager.filter.return_value.count.return_value = 1
        manager.filter.return_value.get.return_value = document
        modules = {
            "documents.models": types.SimpleNamespace(
                Document=types.SimpleNamespace(objects=manager),
            ),
        }
        with (
            mock.patch.dict(sys.modules, modules),
            mock.patch.dict(os.environ, OCR_E2E_FILENAME="unique.png"),
        ):
            self.runtime.document_for_task(
                types.SimpleNamespace(result_data={"document_id": 17}),
            )
            manager.filter.assert_called_once_with(pk=17)
            manager.filter.return_value.count.return_value = 2
            with self.assertRaisesRegex(
                self.runtime.CheckFailed,
                "DOCUMENT_NOT_UNIQUE",
            ):
                self.runtime.document_for_task(types.SimpleNamespace(result_data={}))

    def test_worker_failure_is_correlated_and_does_not_print_stderr(self):
        failure = {
            "stage": "archive",
            "task_id": "task",
            "document_id": 17,
            "operation_id": "operation",
            "code": "REMOTE_ARCHIVE_SHA256_MISMATCH",
        }
        response = subprocess.CompletedProcess(
            [],
            1,
            "E2E_FAILURE=" + json.dumps(failure),
            "secret body token",
        )
        with mock.patch.object(self.harness.subprocess, "run", return_value=response):
            with self.assertRaises(pytest.fail.Exception) as caught:
                self.harness.compose_run((["docker", "compose"], {}), ["exec"])
        message = str(caught.exception)
        self.assertIn("operation", message)
        self.assertIn("REMOTE_ARCHIVE_SHA256_MISMATCH", message)
        self.assertNotIn("secret body token", message)

    def test_missing_docker_fails_instead_of_skipping(self):
        with mock.patch.object(
            self.harness.subprocess,
            "run",
            side_effect=FileNotFoundError,
        ):
            with self.assertRaisesRegex(
                pytest.fail.Exception,
                "COMPOSE_FILENOTFOUNDERROR",
            ):
                self.harness.compose_run((["docker", "compose"], {}), ["ps"])

    def docker_stub(self, calls, *, owner="isolated-test"):
        def run(command, **kwargs):
            calls.append((command, kwargs))
            project = "isolated-test"
            namespace = project + "-v2"
            if "version" in command:
                output = "29.0.0"
            elif "ps" in command and "--services" in command:
                output = "paperless\ndb\nbroker\nocr-mock\n"
            elif "ps" in command and "-q" in command:
                output = "test-paperless-id\ntest-db-id\n"
            elif "ps" in command:
                # Also cover the newline-delimited Compose output variant.
                output = "\n".join(json.dumps({"Project": project}) for _ in range(4))
            elif "volume" in command:
                output = json.dumps([{"Labels": {"com.docker.compose.project": owner}}])
            elif "inspect" in command:
                output = json.dumps(
                    [
                        {
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.project": project,
                                    "com.docker.compose.project.config_files": str(
                                        self.harness.COMPOSE_FILE,
                                    ),
                                },
                            },
                            "Mounts": [
                                {"Type": "volume", "Name": namespace + "-" + suffix},
                            ],
                        }
                        for suffix in ("data", "db")
                    ],
                )
            elif "exec" in command:
                output = "E2E_RESULT=" + json.dumps(
                    {"task_id": "task", "document_id": 17},
                )
            elif command[-1] == "paperless":
                output = 'paperless | {"event": "ocr_acl_parse", "correlation_id": "task", "status": "completed"}'
            else:
                output = 'ocr | {"event": "http_access", "correlation_id": "task", "route": "/v1/ocr-jobs", "status": 202}'
            return subprocess.CompletedProcess(command, 0, output, "")

        return run

    def test_compose_exec_and_logs_use_only_selected_test_project(self):
        calls = []
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict(
                os.environ,
                OCR_REPO=directory,
                PAPERLESS_OCR_POC_VOLUME_NAMESPACE="isolated-test-v2",
            ),
            mock.patch.object(self.harness, "COMPOSE_PROJECT", "isolated-test"),
            mock.patch.object(
                self.harness.subprocess,
                "run",
                side_effect=self.docker_stub(calls),
            ),
        ):
            compose = self.harness.integration_compose.__wrapped__()
            result = self.harness.run_worker(
                compose,
                "ocr_e2e_worker.py",
                360,
                {
                    "OCR_E2E_USERNAME": "ocr-e2e-" + "a" * 32,
                    "OCR_E2E_PASSWORD": "never-print-secret",
                },
            )
            self.harness.correlated_events(compose, result)
        for command, kwargs in calls:
            self.assertFalse({"up", "create", "restart", "down", "rm"} & set(command))
            self.assertNotIn("never-print-secret", " ".join(command))
            if "compose" in command:
                self.assertEqual(
                    command[command.index("--project-name") + 1],
                    "isolated-test",
                )
                self.assertEqual(
                    command[command.index("-f") + 1],
                    str(self.harness.COMPOSE_FILE),
                )
                self.assertEqual(command[command.index("--env-file") + 1], os.devnull)
            if "--kill-after=10s" in command:
                self.assertEqual(kwargs["timeout"], 450)

    def test_foreign_volume_owner_is_rejected_before_worker(self):
        calls = []
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict(
                os.environ,
                OCR_REPO=directory,
                PAPERLESS_OCR_POC_VOLUME_NAMESPACE="isolated-test-v2",
            ),
            mock.patch.object(self.harness, "COMPOSE_PROJECT", "isolated-test"),
            mock.patch.object(
                self.harness.subprocess,
                "run",
                side_effect=self.docker_stub(calls, owner="personal"),
            ),
        ):
            with self.assertRaisesRegex(
                pytest.fail.Exception,
                "TEST_VOLUME_OWNERSHIP_MISMATCH",
            ):
                self.harness.integration_compose.__wrapped__()
        self.assertFalse(any("exec" in command for command, _ in calls))

    def test_timeout_preserves_context_and_runs_independent_cleanup(self):
        context = {
            "stage": "task_polling",
            "task_id": "task",
            "document_id": None,
            "operation_id": None,
        }
        expired = subprocess.TimeoutExpired(
            "docker",
            450,
            output=("E2E_CONTEXT=" + json.dumps(context)).encode(),
        )
        responses = [expired, subprocess.CompletedProcess([], 0, "", "")]
        with mock.patch.object(
            self.harness.subprocess,
            "run",
            side_effect=responses,
        ) as run:
            with self.assertRaisesRegex(
                pytest.fail.Exception,
                "COMPOSE_TIMEOUTEXPIRED",
            ) as failure:
                self.harness.run_worker(
                    (["docker", "compose"], {}),
                    "ocr_e2e_worker.py",
                    360,
                    {"OCR_E2E_USERNAME": "ocr-e2e-" + "a" * 32},
                )
        self.assertIn('"task_id": "task"', str(failure.exception))
        self.assertEqual(run.call_count, 2)
        self.assertIn(
            "runtime.execute(runtime.cleanup_identity)",
            run.call_args.kwargs["input"],
        )

    def test_mock_target_rejects_tesseract_without_importing_server(self):
        with mock.patch.dict(sys.modules, {"support.ocr_e2e_harness": self.harness}):
            scenario = load(
                "test_mock_scenario",
                ROOT / "tests/integration/test_ocr_acl_e2e.py",
            )
        with mock.patch.dict(os.environ, OCR_ENGINE="tesseract"):
            with self.assertRaisesRegex(
                pytest.fail.Exception,
                "MOCK_SCENARIO_ENGINE_MISMATCH",
            ):
                scenario.mock_archive_sha256()


if __name__ == "__main__":
    unittest.main()
