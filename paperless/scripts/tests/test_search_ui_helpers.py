"""Host/helper checks. These do not count as browser or SEARCH integration passes."""

# ruff: noqa: INP001
from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests/integration"))
sys.path.insert(0, str(ROOT / "tests/ui"))

import search_ui as runner  # noqa: E402
from support import host  # noqa: E402
from ui import safe_trace  # noqa: E402


class SearchUIHelpersTests(unittest.TestCase):
    def test_health_only_image_is_not_an_external_prerequisite(self):
        capabilities = {"operations": ["GET /health/live", "GET /health/ready"]}
        with mock.patch.object(
            runner.infra,
            "checked",
            return_value=json.dumps(capabilities),
        ):
            actual, issues = runner.probe_search("search-service:test", {})
        self.assertEqual(actual, capabilities)
        self.assertIn("POST /internal/v1/search", issues[0])

    def test_runtime_loader_compiles_and_keeps_credentials_out_of_command(self):
        ast.parse(host.runtime_source("prepare", {}))
        environment = {
            "SEARCH_UI_PASSWORD_A": "do-not-print",
            "SEARCH_E2E_TIMEOUT": "30",
        }
        with mock.patch.object(
            host.infrastructure,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout='UI_RESULT={"id":7}\n'),
        ) as command:
            self.assertEqual(
                host.invoke(["docker", "compose"], environment, "prepare"),
                {"id": 7},
            )
        args, kwargs = command.call_args
        self.assertNotIn("do-not-print", " ".join(args[0]))
        self.assertEqual(kwargs["env"]["SEARCH_UI_PASSWORD_A"], "do-not-print")
        self.assertIn("--user", args[0])

    def test_runtime_loader_executes_result_serialization(self):
        # A missing import in the shipped script must fail here, before Docker.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            module_path = root / "tests/ui/support/runtime.py"
            module_path.parent.mkdir(parents=True)
            module_path.write_text("def action(name, values):\n    return {'id': 7}\n")
            bootstrap = (
                "import sys, types\n"
                "runtime = types.SimpleNamespace(bootstrap=lambda: None, execute=lambda fn: fn())\n"
            )
            with (
                mock.patch.object(host, "ROOT", root),
                mock.patch.object(host, "MODULES", ()),
                mock.patch.object(host, "worker_source", return_value=bootstrap),
                mock.patch.dict(sys.modules),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                exec(host.runtime_source("prepare", {}), {})
            self.assertEqual(
                json.loads(output.getvalue().removeprefix("UI_RESULT=")), {"id": 7}
            )

    def test_fixture_failure_is_a_failure_with_actionable_safe_code(self):
        response = SimpleNamespace(
            returncode=1,
            stdout='E2E_FAILURE={"code":"PUBLIC_SEARCH_HTTP_503"}\n',
        )
        with mock.patch.object(host.infrastructure, "run", return_value=response):
            with self.assertRaisesRegex(
                runner.infra.RunnerError,
                "PUBLIC_SEARCH_HTTP_503",
            ):
                host.invoke([], {"SEARCH_E2E_TIMEOUT": "30"}, "prepare")

    def test_missing_fixture_result_cannot_pass(self):
        with mock.patch.object(
            host.infrastructure,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout="healthy"),
        ):
            with self.assertRaisesRegex(
                runner.infra.RunnerError,
                "UI_FIXTURE_RESULT_MISSING",
            ):
                host.invoke([], {"SEARCH_E2E_TIMEOUT": "30"}, "prepare")

    def test_trace_excludes_session_network_snapshots_and_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            source, destination = (
                Path(temporary) / "raw.zip",
                Path(temporary) / "safe.zip",
            )
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr(
                    "trace.network",
                    '{"Cookie":"sessionid=sensitive-cookie"}',
                )
                archive.writestr("resources/body", "csrf-token-sensitive")
                archive.writestr(
                    "trace.trace",
                    '{"type":"before","params":{"value":"secret-password","headers":{"Cookie":"nested-sensitive"}}}\n'
                    '{"type":"frame-snapshot","snapshot":{"cookie":"sensitive-cookie"}}\n'
                    '{"type":"resource-snapshot","snapshot":{"cookie":"sensitive-cookie"}}\n'
                    '{"type":"screencast-frame","sha1":"resources/shot.jpeg"}',
                )
                archive.writestr("resources/shot.jpeg", b"synthetic-screen")
            safe_trace(source, destination, ["secret-password"])
            with zipfile.ZipFile(destination) as archive:
                data = b"".join(archive.read(name) for name in archive.namelist())
                self.assertNotIn("trace.network", archive.namelist())
                for sensitive in (
                    b"secret-password",
                    b"sensitive-cookie",
                    b"csrf-token-sensitive",
                    b"nested-sensitive",
                ):
                    self.assertNotIn(sensitive, data)
                self.assertIn(b"synthetic-screen", data)

    def test_direct_execution_refuses_unowned_environment(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(
                runner.infra.RunnerError,
                "USE_SEARCH_UI_RUNNER",
            ):
                host.from_environment()

    def test_summary_distinguishes_blocked_and_failed_and_has_failed_preflight(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            summary = {
                "blockers": ["SEARCH_OPERATIONS_MISSING"],
                "scenarios": [
                    {"name": "login", "mode": "legacy", "status": "passed"},
                    {"name": "error", "mode": "legacy", "status": "failed"},
                    {"name": "search", "mode": "external", "status": "blocked"},
                ],
            }
            runner.report(directory, summary)
            self.assertEqual(
                (summary["passed"], summary["failed"], summary["blocked"]),
                (1, 1, 1),
            )
            text = (directory / "junit.xml").read_text()
            self.assertIn('failures="2"', text)
            self.assertIn('skipped="1"', text)

    def test_junit_skips_cannot_be_reported_as_passes(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "junit.xml"
            path.write_text(
                '<testsuite><testcase name="external"><skipped/></testcase><testcase name="login"/><testcase name="error"><error/></testcase></testsuite>',
            )
            self.assertEqual(
                [item["status"] for item in runner.outcomes(path)],
                ["blocked", "passed", "failed"],
            )

    def test_teardown_error_overrides_pass_without_losing_executed_scenarios(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "junit.xml"
            path.write_text(
                '<testsuite><testcase classname="upload" name="restore"/><testcase classname="upload" name="restore"><error/></testcase></testsuite>'
            )
            self.assertEqual(
                runner.outcomes(path),
                [{"name": "restore", "class": "upload", "status": "failed"}],
            )

    def test_duplicate_or_empty_test_collection_is_rejected(self):
        for output in ("no tests ran", "test.py::test_x\ntest.py::test_x"):
            with mock.patch.object(runner.infra, "checked", return_value=output):
                with self.assertRaisesRegex(
                    runner.infra.RunnerError,
                    "UI_TEST_MANIFEST_INVALID",
                ):
                    runner.collect({})


if __name__ == "__main__":
    unittest.main()
