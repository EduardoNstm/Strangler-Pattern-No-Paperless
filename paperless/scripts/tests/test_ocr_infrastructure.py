# ruff: noqa: INP001
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
BASH = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else shutil.which("bash")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(
            prefix="paperless infra spaces ",
            dir=ROOT / "tmp",
        )
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.ocr = self.base / "independent OCR á"
        (self.ocr / "scripts").mkdir(parents=True)
        self.capture = self.base / "invocation.json"
        self.stub = self.base / "runner_stub.py"
        self.stub.write_text(
            "import json, os, pathlib, sys\n"
            'data = {"args": sys.argv[1:], "env": {k: v for k, v in os.environ.items() '
            'if k.startswith(("OCR_", "PAPERLESS_", "PYTHONDONTWRITEBYTECODE"))}}\n'
            'pathlib.Path(os.environ["STUB_CAPTURE"]).write_text(json.dumps(data), encoding="utf-8")\n'
            'sys.exit(int(os.environ.get("STUB_STATUS", "0")))\n',
            encoding="utf-8",
        )
        (self.ocr / "scripts/test-ocr.sh").write_text(
            '#!/usr/bin/env bash\nexec "$STUB_PYTHON" "$STUB_SCRIPT" "$@"\n',
            encoding="utf-8",
            newline="\n",
        )
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("OCR_", "PAPERLESS_", "CI"))
        }
        self.env.update(
            OCR_REPO=self.ocr.as_posix(),
            STUB_CAPTURE=str(self.capture),
            STUB_PYTHON=sys.executable.replace("\\", "/"),
            STUB_SCRIPT=self.stub.as_posix(),
            OCR_REPORTS_DIR=(self.base / "reports á").as_posix(),
            PAPERLESS_REPO="/wrong-inherited-location",
        )

    def invoke(self, *args, extra=None, cwd=None):
        return subprocess.run(
            [BASH, (ROOT / "scripts/test-ocr-integration.sh").as_posix(), *args],
            cwd=cwd or self.base,
            env={**self.env, **(extra or {})},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=20,
        )

    def data(self):
        return json.loads(self.capture.read_text(encoding="utf-8"))

    def test_location_spaces_defaults_and_disposable_secrets(self):
        seen = []
        for cwd in (self.base, ROOT / "src"):
            result = self.invoke(
                cwd=cwd,
                extra={"OCR_MOCK_DEV_TOKEN": "inherited-personal-secret"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = self.data()
            env = data["env"]
            # Git Bash exports a POSIX path; resolve it through Bash itself.
            self.assertTrue(env["PAPERLESS_REPO"].endswith("/paperless"))
            self.assertEqual(env["OCR_E2E_TIMEOUT_SECONDS"], "360")
            self.assertEqual(env["PAPERLESS_OCR_POC_HOST_PORT"], "0")
            self.assertNotEqual(env["OCR_MOCK_DEV_TOKEN"], "inherited-personal-secret")
            self.assertNotIn(env["OCR_MOCK_DEV_TOKEN"], result.stdout + result.stderr)
            self.assertEqual(data["args"][:2], ["--suite", "integration"])
            self.assertNotIn("--cleanup", data["args"])
            seen.append(env)
        self.assertNotEqual(
            seen[0]["OCR_MOCK_DEV_TOKEN"],
            seen[1]["OCR_MOCK_DEV_TOKEN"],
        )
        self.assertNotEqual(
            seen[0]["PAPERLESS_OCR_POC_PROJECT_NAME"],
            seen[1]["PAPERLESS_OCR_POC_PROJECT_NAME"],
        )

    def test_arguments_environment_cleanup_and_exit_status(self):
        result = self.invoke(
            "--engine",
            "tesseract",
            "--project-name",
            "cli-project",
            "--volume-namespace",
            "cli-volumes",
            "--reports-dir",
            "reports with spaces",
            extra={
                "CI": "true",
                "STUB_STATUS": "37",
                "PAPERLESS_OCR_POC_PROJECT_NAME": "env-project",
            },
        )
        self.assertEqual(result.returncode, 37, result.stderr)
        data = self.data()
        self.assertIn("reports with spaces", data["args"])
        self.assertIn("cli-project", data["args"])
        self.assertIn("cli-volumes", data["args"])
        self.assertIn("tesseract", data["args"])
        self.assertEqual(data["args"][-1], "--cleanup")
        self.assertEqual(data["env"]["PAPERLESS_OCR_POC_PROJECT_NAME"], "env-project")

    def test_missing_checkout_or_infra_dependency_fails(self):
        result = self.invoke(extra={"OCR_REPO": ""})
        self.assertEqual(result.returncode, 2)
        self.assertIn("OCR_REPO", result.stderr)
        (self.ocr / "scripts/test-ocr.sh").unlink()
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertIn("INFRA-02", result.stderr)

    def test_invalid_or_insufficient_deadlines_do_not_delegate(self):
        for values in (
            {"OCR_E2E_TIMEOUT_SECONDS": "nan"},
            {"OCR_E2E_TIMEOUT_SECONDS": "inf"},
            {"OCR_E2E_TIMEOUT_SECONDS": "0"},
            {"OCR_INTEGRATION_PROCESS_TIMEOUT_SECONDS": "400"},
        ):
            with self.subTest(values=values):
                result = self.invoke(extra=values)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.capture.exists())


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        server = types.ModuleType("server")
        server.PDF_SHA256 = "synthetic-pdf-sha"
        with mock.patch.dict(
            os.environ,
            OCR_REPO=self.temp.name,
            OCR_ENGINE="mock",
            PAPERLESS_OCR_POC_PROJECT_NAME="isolated-job-123",
        ):
            with mock.patch.dict(sys.modules, {"server": server}):
                self.harness = load_module(
                    "infra_e2e",
                    ROOT / "tests/integration/test_ocr_acl_e2e.py",
                )
        with mock.patch.dict(sys.modules, {"httpx": types.ModuleType("httpx")}):
            self.worker = load_module(
                "infra_worker",
                ROOT / "tests/integration/support/ocr_e2e_worker.py",
            )

    def test_historical_project_default_and_timeout_validation(self):
        with mock.patch.dict(os.environ, {"OCR_REPO": self.temp.name}, clear=True):
            with mock.patch.dict(sys.modules, {"server": types.ModuleType("server")}):
                harness = load_module(
                    "legacy_defaults",
                    ROOT / "tests/integration/test_ocr_acl_e2e.py",
                )
            self.assertEqual(harness.COMPOSE_PROJECT, "paperless-ocr-poc-integration")
            self.assertEqual(harness.e2e_timeout_seconds.__wrapped__(), 360)
            for value in ("nan", "inf", "0", "-1"):
                os.environ["OCR_E2E_TIMEOUT_SECONDS"] = value
                with self.assertRaises(AssertionError):
                    harness.e2e_timeout_seconds.__wrapped__()

    def test_health_legacy_extended_and_invalid(self):
        for health in (
            {"status": "ok"},
            {"status": "ok", "extra": 1},
            {"status": "ok", "ready": True, "engine": "mock", "contract_version": "1"},
        ):
            self.worker.validate_mock_health(health)
        for health in (
            [],
            {},
            {"status": "unavailable"},
            {"status": "ok", "ready": False},
            {"status": "ok", "ready": "true"},
            {"status": "ok", "engine": "tesseract"},
        ):
            with self.subTest(health=health), self.assertRaises(AssertionError):
                self.worker.validate_mock_health(health)

    def test_ps_exec_and_both_logs_share_project_and_compose(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if "ps" in command:
                output = "paperless\ndb\nbroker\nocr-mock\n"
            elif "exec" in command:
                output = (
                    "TASK_ID=synthetic-task\nDOCUMENT_ID=123\nOCR_ACL_ENABLED=True\n"
                )
                for stage in (
                    "serviços disponíveis",
                    "autenticação temporária preparada",
                    "upload pela API HTTP real",
                    "task Celery concluída",
                    "documento persistido",
                    "busca pela API HTTP",
                ):
                    output += f"[PASS] E2E {stage}\n"
            elif command[-1] == "paperless":
                output = '{"event":"ocr_acl_parse","correlation_id":"synthetic-task","status":"completed"}'
            else:
                output = '{"event":"http_access","correlation_id":"synthetic-task","route":"/v1/ocr-jobs","status":202}'
            return subprocess.CompletedProcess(command, 0, output, "")

        with mock.patch.object(self.harness.subprocess, "run", side_effect=run):
            compose = self.harness.integration_compose.__wrapped__()
            result = self.harness.e2e_run.__wrapped__(
                compose,
                360,
                {"filename": "synthetic.png", "png_base64": "fixture"},
                {"username": "disposable", "password": "test-only"},
            )
            with mock.patch("sys.stdout", new=io.StringIO()):
                self.harness.test_upload_is_processed_by_acl_mock_and_searchable(
                    result,
                    compose,
                )
        self.assertEqual(len(calls), 4)
        for command, _ in calls:
            self.assertEqual(
                command[command.index("--project-name") + 1],
                "isolated-job-123",
            )
            self.assertEqual(
                command[command.index("-f") + 1],
                str(self.harness.COMPOSE_FILE),
            )
            self.assertEqual(command[command.index("--env-file") + 1], os.devnull)
        self.assertEqual(calls[1][1]["timeout"], 450)
        self.assertNotIn("test-only", " ".join(calls[1][0]))

    def test_tesseract_cannot_collect_deterministic_mock_case(self):
        import pytest

        with mock.patch.dict(os.environ, OCR_ENGINE="tesseract"):
            with self.assertRaisesRegex(pytest.UsageError, "TEST-01"):
                load_module(
                    "invalid_real_e2e",
                    ROOT / "tests/integration/test_ocr_acl_e2e.py",
                )


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.ci = load_module("infra_ci", ROOT / "scripts/ocr_integration_ci.py")

    def test_revision_and_authentication_url_rejected_before_git(self):
        with mock.patch.object(self.ci, "checked") as checked:
            for revision, url in (
                ("main", "https://gitlab.example/group/ocr.git"),
                ("a" * 40, "https://user:secret@gitlab.example/group/ocr.git"),
                ("a" * 40, "https://other.example/group/ocr.git"),
            ):
                env = dict(
                    OCR_CI_REVISION=revision,
                    OCR_CI_REPOSITORY_URL=url,
                    CI_JOB_TOKEN="private",
                    CI_SERVER_URL="https://gitlab.example",
                )
                with self.assertRaises(self.ci.ConfigurationError) as error:
                    self.ci.checkout_ocr(Path("absent-checkout"), env)
                self.assertNotIn("secret", str(error.exception))
            checked.assert_not_called()

    def test_checkout_pins_sha_and_uses_ephemeral_askpass(self):
        calls = []
        revision = "a" * 40

        def checked(command, env, **kwargs):
            calls.append(command)
            self.assertNotIn("private-token", " ".join(command))
            self.assertNotIn("GIT_TRACE", env)
            askpass = Path(env["GIT_ASKPASS"])
            self.assertTrue(askpass.is_file())
            self.assertNotIn("private-token", askpass.read_text())
            self.assertIn("credential.helper=", command)
            self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
            return revision if "rev-parse" in command else ""

        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(self.ci, "checked", side_effect=checked):
                self.assertEqual(
                    self.ci.checkout_ocr(
                        Path(directory) / "new",
                        dict(
                            OCR_CI_REVISION=revision,
                            OCR_CI_REPOSITORY_URL="https://gitlab.example/group/ocr.git",
                            CI_SERVER_URL="https://gitlab.example",
                            CI_JOB_TOKEN="private-token",
                            GIT_TRACE="1",
                        ),
                    ),
                    revision,
                )
        self.assertTrue(any("--detach" in call for call in calls))
        self.assertFalse(any("remote" in call for call in calls))


class PipelineTests(unittest.TestCase):
    def test_pipeline_structure_and_artifact_allowlist(self):
        import yaml

        pipeline = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
        self.assertEqual(pipeline["stages"], ["validate", "test"])
        for name in (
            "paperless-ocr-compose",
            "paperless-ocr-focused",
            "paperless-ocr-e2e-mock",
        ):
            job = pipeline[name]
            self.assertEqual(job["extends"], ".ocr-job")
            self.assertIn(job["stage"], pipeline["stages"])
            self.assertIsInstance(job["script"], list)
            self.assertTrue(all(isinstance(line, str) for line in job["script"]))
            self.assertNotIn("services", job)
            self.assertNotIn("allow_failure", job)
        real = pipeline["paperless-ocr-e2e-tesseract"]
        self.assertEqual(real["variables"]["OCR_ENGINE"], "tesseract")
        self.assertIn("OCR_CI_ENABLE_TESSERACT", real["rules"][0]["if"])
        common = pipeline[".ocr-job"]
        self.assertEqual(common["cache"]["key"]["files"], ["uv.lock"])
        self.assertEqual(common["cache"]["paths"], [".cache/uv/"])
        artifacts = common["artifacts"]
        self.assertEqual(artifacts["when"], "always")
        self.assertTrue(
            all(path.endswith((".json", ".xml")) for path in artifacts["paths"]),
        )
        self.assertTrue(all("work/" not in path for path in artifacts["paths"]))

    def test_controlled_metadata_has_counts_and_no_credentials(self):
        ci = load_module("metadata_ci", ROOT / "scripts/ocr_integration_ci.py")
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            (reports / "focused").mkdir()
            (reports / "focused/junit.xml").write_text(
                '<testsuite tests="3" failures="1" errors="0" skipped="0"/>',
                encoding="utf-8",
            )
            env = dict(
                OCR_REPORTS_DIR=directory,
                OCR_ENGINE="mock",
                PAPERLESS_OCR_POC_PROJECT_NAME="isolated",
                PAPERLESS_OCR_POC_VOLUME_NAMESPACE="isolated-v2",
                OCR_MOCK_DEV_TOKEN="private-token",
                PAPERLESS_OCR_POC_DB_PASSWORD="private-password",
            )
            ci.write_result(
                env,
                "focused",
                37,
                1.5,
                dict(paperless_commit="a" * 40, ocr_commit="b" * 40),
            )
            text = (reports / "ci-summary.json").read_text(encoding="utf-8")
            self.assertNotIn("private", text)
            summary = json.loads(text)
            self.assertEqual(summary["exit_code"], 37)
            self.assertEqual(summary["test_reports"][0]["tests"], 3)
            self.assertEqual(summary["test_reports"][0]["failures"], 1)
            self.assertEqual(
                ET.parse(reports / "ci-junit.xml").getroot().get("failures"),
                "1",
            )

    def test_shell_syntax_and_lf(self):
        script = ROOT / "scripts/test-ocr-integration.sh"
        self.assertNotIn(b"\r", script.read_bytes())
        result = subprocess.run(
            [BASH, "-n", script.as_posix()],
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
