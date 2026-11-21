"""Regressions for suite selection, isolation, exit codes and public reports."""
# ruff: noqa: INP001

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "search_ci",
    ROOT / "scripts/search_integration_ci.py",
)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


class SearchRunnerTests(unittest.TestCase):
    def test_search_ci_is_mandatory_and_artifacts_are_allowlisted(self):
        import yaml

        pipeline = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
        job = pipeline["paperless-search-integration"]
        self.assertEqual(job["stage"], "test")
        self.assertEqual(job["needs"], [])
        self.assertFalse(job.get("allow_failure", False))
        rules = pipeline[job["extends"]]["rules"]
        self.assertEqual(
            rules[0]["if"],
            '$CI_PIPELINE_SOURCE == "merge_request_event"',
        )
        self.assertEqual(rules[1]["when"], "never")
        self.assertEqual(job["services"][0]["alias"], "search-test-db")
        self.assertEqual(
            job["services"][0]["variables"]["POSTGRES_DB"],
            "paperless_search_ci",
        )
        self.assertEqual(job["artifacts"]["when"], "always")
        self.assertEqual(
            job["artifacts"]["paths"],
            [
                "tmp/test-results/search/run-*/summary.json",
                "tmp/test-results/search/run-*/junit.xml",
            ],
        )
        self.assertEqual(
            job["artifacts"]["reports"]["junit"],
            "tmp/test-results/search/run-*/junit.xml",
        )
        self.assertTrue(
            all("ocr_integration" not in command for command in job["script"]),
        )

    def test_selects_search_status_and_pure_ocr_checks_without_external_checkout(self):
        targets = runner.test_targets()
        self.assertEqual(Path(targets[0]), ROOT / "src/documents/tests/search")
        self.assertIn(str(ROOT / "src/documents/tests/test_api_search.py"), targets)
        self.assertTrue(all(Path(path).is_relative_to(ROOT) for path in targets))
        self.assertIn(str(ROOT / "src/documents/tests/test_api_status.py"), targets)
        self.assertIn(str(ROOT / "src/documents/tests/test_ocr_quality.py"), targets)
        for name in runner.REQUIRED:
            self.assertTrue((Path(targets[0]) / name).is_file())

    def test_inherited_configuration_is_discarded(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict(
                runner.os.environ,
                {
                    "PAPERLESS_DBPASS": "personal-secret",
                    "PAPERLESS_SEARCH_MODE": "external",
                    "PAPERLESS_CONFIGURATION_PATH": ".env",
                    "CELERY_BROKER_URL": "redis://shared",
                    "PGSERVICEFILE": "personal.conf",
                    "PYTEST_ADDOPTS": "--reuse-db --no-migrations -k harmless",
                    "DJANGO_SETTINGS_MODULE": "personal.settings",
                },
            ),
        ):
            work = Path(directory)
            env = runner.isolated_environment(work, "127.0.0.1", 55432)
            self.assertNotIn("personal-secret", env.values())
            for name in (
                "PAPERLESS_SEARCH_MODE",
                "CELERY_BROKER_URL",
                "PGSERVICEFILE",
                "PYTEST_ADDOPTS",
            ):
                self.assertNotIn(name, env)
            self.assertEqual(env["PAPERLESS_DBENGINE"], "postgresql")
            self.assertEqual(env["PAPERLESS_DBUSER"], "paperless_search_ci")
            self.assertEqual(
                Path(env["PAPERLESS_CONFIGURATION_PATH"]).read_bytes(),
                b"",
            )
            self.assertEqual(
                env["DJANGO_SETTINGS_MODULE"],
                "paperless_testing.search_settings",
            )
            for name in (
                "PAPERLESS_DATA_DIR",
                "PAPERLESS_MEDIA_ROOT",
                "PAPERLESS_CONSUMPTION_DIR",
            ):
                self.assertTrue(Path(env[name]).is_relative_to(work))

    def test_public_report_has_outcomes_without_document_or_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "raw.xml"
            public = Path(directory) / "junit.xml"
            raw.write_text(
                '<testsuites><testsuite tests="2"><testcase name="test_x[private-text]">'
                '<failure message="private-text token">request private-text</failure>'
                '<system-out>token private-text</system-out><properties><property value="token"/></properties>'
                '</testcase><testcase name="test_ok"/></testsuite></testsuites>',
                encoding="utf-8",
            )
            counts = runner.public_junit(raw, public, "tests", 1)
            self.assertEqual(
                counts,
                {"tests": 2, "failures": 1, "errors": 0, "skipped": 0},
            )
            self.assertNotIn("private-text", public.read_text(encoding="utf-8"))
            self.assertNotIn("token", public.read_text(encoding="utf-8"))

    def test_failure_codes_and_migration_gate_are_preserved(self):
        for fail_at in (0, 1, 2):
            with (
                self.subTest(fail_at=fail_at),
                tempfile.TemporaryDirectory() as directory,
            ):
                commands = []

                def execute(command, **kwargs):
                    commands.append(command)
                    self.assertNotIn("--reuse-db", command)
                    self.assertEqual(
                        kwargs["env"]["PAPERLESS_DBNAME"],
                        "paperless_search_ci",
                    )
                    return mock.Mock(
                        returncode=37 if len(commands) == fail_at + 1 else 0,
                    )

                with mock.patch.object(runner.subprocess, "run", side_effect=execute):
                    status = runner.main(
                        ["--python", "python", "--reports-dir", directory],
                    )
                self.assertEqual(status, 37)
                self.assertEqual(len(commands), fail_at + 1)
                summary = json.loads(
                    next(Path(directory).glob("run-*/summary.json")).read_text(),
                )
                self.assertEqual(summary["exit_code"], 37)
                self.assertEqual(summary["failures"], 1)
                self.assertEqual(
                    ET.parse(next(Path(directory).glob("run-*/junit.xml")))
                    .find(".//failure")
                    .tag,
                    "failure",
                )
                if fail_at >= 1:
                    self.assertIn("makemigrations", commands[1])
                    self.assertIn("--check", commands[1])
                    self.assertIn("--dry-run", commands[1])

    def test_success_publishes_real_counts(self):
        with tempfile.TemporaryDirectory() as directory:

            def execute(command, **kwargs):
                for argument in command:
                    if argument.startswith("--junitxml="):
                        Path(argument.split("=", 1)[1]).write_text(
                            '<testsuites><testsuite tests="1"><testcase name="test_ok"/></testsuite></testsuites>',
                            encoding="utf-8",
                        )
                return mock.Mock(returncode=0)

            with mock.patch.object(runner.subprocess, "run", side_effect=execute):
                self.assertEqual(
                    runner.main(["--python", "python", "--reports-dir", directory]),
                    0,
                )
            summary = json.loads(
                next(Path(directory).glob("run-*/summary.json")).read_text(),
            )
            self.assertEqual(summary["tests"], 1)
            self.assertEqual(summary["failures"], 0)


if __name__ == "__main__":
    unittest.main()
