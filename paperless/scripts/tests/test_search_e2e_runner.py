"""TEST-01 runner regressions; these are host tests, not functional E2E evidence."""
# ruff: noqa: INP001

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "search_e2e_runner",
    ROOT / "scripts/search_e2e.py",
)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


def capabilities():
    return {
        "operations": [
            "GET /health/live",
            "GET /health/ready",
            "GET /internal/v1/capabilities",
            "PUT /internal/v1/index/documents/{document_id}",
            "DELETE /internal/v1/index/documents/{document_id}",
            "POST /internal/v1/search",
        ],
        "upsert_fields": sorted(runner.PAYLOAD_FIELDS),
        "upsert_required": sorted(runner.PAYLOAD_FIELDS),
        "upsert_extra_forbidden": True,
        "receipt_fields": [
            "document_id",
            "source_version",
            "status",
            "payload_checksum",
            "index_generation",
        ],
        "delete_parameters": ["source_version"],
    }


def normalized_config(project):
    return {
        "services": {service: {} for service in runner.SERVICES},
        "volumes": {"db": {"name": project + "-db"}},
        "networks": {"internal": {"name": project + "_internal"}},
    }


class SearchE2ERunnerTests(unittest.TestCase):
    def test_existing_volumes_require_exclusive_ownership_and_cannot_be_reused(self):
        config = normalized_config("test01-owned")
        with mock.patch.object(runner, "checked", return_value="test01-owned-db\n"):
            with self.assertRaisesRegex(
                runner.RunnerError,
                "EXISTING_TEST_VOLUME_REFUSED",
            ):
                runner.verify_volume_ownership(
                    config,
                    "test01-owned",
                    {},
                    must_be_new=True,
                )
        with mock.patch.object(
            runner,
            "checked",
            side_effect=[
                "test01-owned-db\n",
                json.dumps([{"Labels": {"com.docker.compose.project": "personal"}}]),
            ],
        ):
            with self.assertRaisesRegex(
                runner.RunnerError,
                "VOLUME_OWNERSHIP_MISMATCH",
            ):
                runner.verify_volume_ownership(config, "test01-owned", {})

    def test_health_only_scaffold_is_a_blocker(self):
        issues = runner.contract_blockers(
            {"operations": ["GET /health/live", "GET /health/ready"]},
        )
        self.assertEqual(len(issues), 1)
        self.assertIn("SEARCH_OPERATIONS_MISSING", issues[0])
        self.assertIn("POST /internal/v1/search", issues[0])

    def test_legacy_search_payload_receipt_and_delete_mismatch_are_distinct(self):
        contract = capabilities()
        contract.update(
            upsert_fields=[
                "document_id",
                "version",
                "title",
                "content",
                "created",
                "modified",
                "correspondent",
                "document_type",
                "tags",
            ],
            upsert_required=["document_id", "version", "title", "content", "created"],
            receipt_fields=["document_id", "version"],
            delete_parameters=["version"],
        )
        self.assertEqual(
            [issue.split(":")[0] for issue in runner.contract_blockers(contract)],
            [
                "SEARCH_UPSERT_CONTRACT_MISMATCH",
                "SEARCH_DELETE_CONTRACT_MISMATCH",
                "SEARCH_RECEIPT_CONTRACT_MISMATCH",
            ],
        )
        self.assertEqual(runner.contract_blockers(capabilities()), [])

    def test_shared_resources_and_published_ports_are_refused(self):
        for mutation in ("volume", "network", "bind", "port"):
            with self.subTest(mutation=mutation):
                config = normalized_config("test01-isolated")
                if mutation == "volume":
                    config["volumes"]["db"]["name"] = "personal-db"
                elif mutation == "network":
                    config["networks"]["internal"]["external"] = True
                elif mutation == "bind":
                    config["services"]["paperless"] = {
                        "volumes": [{"type": "bind", "source": str(ROOT / "data")}],
                    }
                else:
                    config["services"]["paperless"] = {
                        "ports": [{"host_ip": "0.0.0.0", "published": "8000"}],
                    }
                with self.assertRaises(runner.RunnerError):
                    runner.audit_config(config, "test01-isolated")

    def test_only_expected_readonly_script_mounts_are_allowed(self):
        for service, source, target in (
            (
                "search-service",
                ROOT / "docker/search_bootstrap.py",
                "/operational/search_bootstrap.py",
            ),
            (
                "search-proxy",
                runner.SUPPORT / "search_fault_proxy.py",
                "/e2e/proxy.py",
            ),
        ):
            mount = {
                "type": "bind",
                "source": str(source),
                "target": target,
                "read_only": True,
            }
            config = normalized_config("test01-isolated")
            config["services"][service]["volumes"] = [mount]
            runner.audit_config(config, "test01-isolated")
            for changes in (
                {"source": str(ROOT / "data")},
                {"source": ""},
                {"target": "/unexpected.py"},
                {"read_only": False},
                {"read_only": None},
            ):
                with self.subTest(service=service, changes=changes):
                    config["services"][service]["volumes"] = [mount | changes]
                    with self.assertRaisesRegex(
                        runner.RunnerError,
                        "SHARED_BIND_MOUNT_REFUSED",
                    ):
                        runner.audit_config(config, "test01-isolated")
            config["services"][service].pop("volumes")
            config["services"]["paperless"]["volumes"] = [mount]
            with self.assertRaisesRegex(
                runner.RunnerError,
                "SHARED_BIND_MOUNT_REFUSED",
            ):
                runner.audit_config(config, "test01-isolated")

    def test_environment_discards_personal_configuration_and_pytest_selection(self):
        with mock.patch.dict(
            os.environ,
            {
                "PAPERLESS_DBPASS": "production-secret",
                "SEARCH_OPENSEARCH_URL": "https://production",
                "OCR_REPO": "/personal",
                "CELERY_BROKER_URL": "redis://personal",
                "DJANGO_SETTINGS_MODULE": "personal",
                "COMPOSE_FILE": "personal.yml",
                "PYTEST_ADDOPTS": "-k nonexistent",
                "PGSERVICE": "personal",
                "PYTHONPATH": "/personal",
            },
        ):
            env = runner.clean_environment()
        self.assertNotIn("production-secret", env.values())
        for key in (
            "OCR_REPO",
            "COMPOSE_FILE",
            "PYTEST_ADDOPTS",
            "CELERY_BROKER_URL",
            "PYTHONPATH",
            "PGSERVICE",
        ):
            self.assertNotIn(key, env)

    def test_timeout_and_readiness_failure_are_nonzero_errors(self):
        with mock.patch.object(
            runner.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("docker", 1),
        ):
            with self.assertRaisesRegex(runner.RunnerError, "COMMAND_TIMEOUT"):
                runner.run(["docker"], env={})
        with (
            mock.patch.object(runner.time, "monotonic", side_effect=[0, 0.1, 0.2, 1.1]),
            mock.patch.object(runner.time, "sleep"),
        ):
            with self.assertRaisesRegex(runner.RunnerError, "READINESS_TIMEOUT"):
                runner.poll_ready(lambda: False, 1)

    def test_artifacts_preserve_correlations_without_secrets_or_content(self):
        output = "\n".join(
            [
                "ordinary sensitive log",
                json.dumps(
                    {
                        "event": "upsert",
                        "request_id": "secret-token",
                        "content": "private",
                        "status": 200,
                    },
                ),
                json.dumps(
                    {
                        "event": "http_access",
                        "request_id": "0d596c89-ffec-47b6-ab0c-07a9977918f2",
                        "status": 202,
                    },
                ),
            ],
        )
        events = runner.safe_events(output, ["secret-token"])
        self.assertNotIn("private", json.dumps(events))
        self.assertNotIn("secret-token", json.dumps(events))
        self.assertEqual(events[1]["status"], 202)

    def simulate(
        self,
        directory,
        *,
        probe=None,
        pytest_status=0,
        skip=False,
        fail_up=False,
        interrupt=False,
        no_xml=False,
        failure=False,
        fail_build=False,
        wrong_base=False,
    ):
        calls = []

        def fake_run(command, **kwargs):
            calls.append((list(command), dict(kwargs["env"])))
            output = ""
            status = 0
            if command[:3] == ["docker", "image", "inspect"]:
                output = "sha256:" + "a" * 64
                if wrong_base and command[3].endswith("-paperless-base:local"):
                    output = "sha256:" + "b" * 64
            elif command[:2] == ["docker", "build"]:
                dockerfile = Path(command[command.index("-f") + 1]).read_text()
                tag_command = next(
                    c for c, _ in calls if c[:3] == ["docker", "image", "tag"]
                )
                self.assertEqual(dockerfile.splitlines()[0], "FROM " + tag_command[4])
                status = 1 if fail_build else 0
            elif command[:2] == ["docker", "inspect"]:
                status = 1  # --rm already removed the offline probe container.
            elif command[:2] == ["docker", "run"]:
                output = json.dumps(probe if probe is not None else capabilities())
            elif command[:2] == ["docker", "compose"]:
                if command == ["docker", "compose", "version"]:
                    return SimpleNamespace(returncode=0, stdout="v5", stderr="")
                project = command[command.index("-p") + 1]
                if "config" in command:
                    output = json.dumps(normalized_config(project))
                elif "up" in command:
                    if interrupt:
                        raise KeyboardInterrupt
                    if fail_up:
                        status = 19
                elif "ps" in command:
                    output = json.dumps(
                        [
                            {"Service": service, "Health": "healthy"}
                            for service in (
                                "db",
                                "broker",
                                "ocr-mock",
                                "search-service",
                                "search-backend",
                                "search-proxy",
                            )
                        ],
                    )
            elif "-m" in command and "pytest" in command:
                status = pytest_status
                if not no_xml:
                    path = Path(
                        next(
                            arg.split("=", 1)[1]
                            for arg in command
                            if arg.startswith("--junitxml=")
                        ),
                    )
                    root = ET.Element("testsuite")
                    for name in runner.CASES[kwargs["env"]["SEARCH_E2E_MODE"]]:
                        case = ET.SubElement(
                            root,
                            "testcase",
                            name=f"test_search_e2e[{name}]",
                            time="0.01",
                        )
                        if skip:
                            ET.SubElement(case, "skipped", message="prerequisite")
                        if failure:
                            ET.SubElement(
                                case,
                                "failure",
                            ).text = '{"code": "PUBLIC_SEARCH_HTTP_400", "content": "private-synthetic-text", "token": "private-test-token"}'
                    ET.ElementTree(root).write(path)
            return SimpleNamespace(returncode=status, stdout=output, stderr="")

        with (
            mock.patch.object(runner.shutil, "which", return_value="docker"),
            mock.patch.object(runner, "run", side_effect=fake_run),
            mock.patch.object(
                runner,
                "poll_ready",
                side_effect=lambda probe, timeout: probe(),
            ),
        ):
            status = runner.main(
                [
                    "--search-image",
                    "search-test:git-" + "a" * 40,
                    "--paperless-image",
                    "paperless-test:local",
                    "--ocr-image",
                    "ocr-test:mock",
                    "--reports-dir",
                    str(directory),
                ],
            )
        report = next(Path(directory).glob("run-*/summary.json"))
        return status, json.loads(report.read_text(encoding="utf-8")), calls

    def test_base_tag_is_verified_and_removed_on_success_and_failure(self):
        for kwargs, blocker in (
            ({}, None),
            ({"fail_build": True}, "TEST_IMAGE_BUILD_FAILED"),
            ({"wrong_base": True}, "BASE_IMAGE_TAG_MISMATCH"),
        ):
            with (
                self.subTest(kwargs=kwargs),
                tempfile.TemporaryDirectory() as directory,
            ):
                status, summary, calls = self.simulate(directory, **kwargs)
                tag = next(c for c, _ in calls if c[:3] == ["docker", "image", "tag"])
                self.assertEqual(tag[3], summary["images"]["paperless_base"]["id"])
                self.assertIn(
                    (["docker", "image", "rm", tag[4]]), [c for c, _ in calls],
                )
                if blocker:
                    self.assertNotEqual(status, 0)
                    self.assertIn(blocker, summary["blockers"])
                else:
                    self.assertEqual(status, 0)
                if kwargs.get("wrong_base"):
                    self.assertFalse(
                        any(c[:2] == ["docker", "build"] for c, _ in calls),
                    )

    def test_missing_docker_creates_a_failing_report_without_start_or_cleanup(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(runner.shutil, "which", return_value=None),
        ):
            status = runner.main(
                [
                    "--search-image",
                    "search-test:git-" + "a" * 40,
                    "--paperless-image",
                    "p:local",
                    "--ocr-image",
                    "o:mock",
                    "--reports-dir",
                    directory,
                ],
            )
            summary = json.loads(
                next(Path(directory).glob("run-*/summary.json")).read_text(),
            )
        self.assertEqual(status, 2)
        self.assertEqual(summary["blocked"], len(runner.ALL_CASES))
        self.assertEqual(summary["passed"], 0)
        self.assertEqual(summary["cleanup"], "not_needed")

    def test_incomplete_image_fails_before_build_or_compose_up(self):
        with tempfile.TemporaryDirectory() as directory:
            status, summary, calls = self.simulate(
                directory,
                probe={"operations": ["GET /health/live", "GET /health/ready"]},
            )
        self.assertEqual(status, 2)
        self.assertEqual(summary["blocked"], len(runner.ALL_CASES))
        self.assertFalse(
            any(
                "build" in command or "up" in command or "down" in command
                for command, _ in calls
            ),
        )

    def test_success_requires_every_scenario_and_each_modes_actual_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            status, summary, calls = self.simulate(directory)
        self.assertEqual(status, 0)
        self.assertEqual(summary["passed"], len(runner.ALL_CASES))
        self.assertEqual(summary["blocked"], 0)
        modes = [
            env for command, env in calls if "-m" in command and "pytest" in command
        ]
        self.assertEqual(
            [env["PAPERLESS_SEARCH_MODE"] for env in modes],
            ["legacy", "shadow", "external"],
        )
        self.assertEqual(
            [env["PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED"] for env in modes],
            ["false", "true", "true"],
        )
        self.assertTrue(
            all(env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1" for env in modes),
        )
        down = [command for command, _ in calls if "down" in command]
        self.assertEqual(len(down), 1)
        self.assertEqual(down[0][down[0].index("-p") + 1], summary["project"])
        self.assertEqual(summary["cleanup"], "completed")

    def test_nonzero_pytest_exit_is_preserved_even_with_all_passing_xml(self):
        with tempfile.TemporaryDirectory() as directory:
            status, summary, _ = self.simulate(directory, pytest_status=37)
        self.assertEqual(status, 37)
        self.assertEqual(summary["exit_code"], 37)

    def test_failing_mandatory_scenario_cannot_pass_even_if_pytest_exits_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            status, summary, _ = self.simulate(directory, failure=True)
            public = next(Path(directory).glob("run-*/junit.xml")).read_text()
        self.assertEqual(status, 1)
        self.assertEqual(summary["failed"], len(runner.ALL_CASES))
        self.assertEqual(
            summary["scenarios"]["upload_text_pdf"]["code"],
            "PUBLIC_SEARCH_HTTP_400",
        )
        self.assertNotIn("private-synthetic-text", public)
        self.assertNotIn("private-test-token", public)

    def test_skips_missing_xml_and_partial_up_cannot_pass(self):
        for kwargs in (
            {"skip": True},
            {"no_xml": True},
            {"fail_up": True},
            {"interrupt": True},
        ):
            with (
                self.subTest(kwargs=kwargs),
                tempfile.TemporaryDirectory() as directory,
            ):
                status, summary, calls = self.simulate(directory, **kwargs)
                self.assertNotEqual(status, 0)
                self.assertTrue(any("down" in command for command, _ in calls))
                self.assertEqual(summary["cleanup"], "completed")
                if kwargs.get("interrupt"):
                    self.assertEqual(status, 130)

    def test_worker_source_compiles_and_all_planned_cases_have_implementations(self):
        import ast
        import sys

        with mock.patch.object(
            sys,
            "path",
            [str(ROOT / "tests/integration"), *sys.path],
        ):
            from support.search_e2e_harness import source_for

            functions = set()
            for module in ("ingestion", "lifecycle", "resilience"):
                tree = ast.parse(
                    (runner.SUPPORT / f"search_e2e_{module}.py").read_text(
                        encoding="utf-8",
                    ),
                )
                functions.update(
                    node.name for node in tree.body if isinstance(node, ast.FunctionDef)
                )
            self.assertTrue(
                set(runner.ALL_CASES) - {"search_restart", "worker_restart"}
                <= functions,
            )
            for name in runner.ALL_CASES:
                compile(source_for(name), "<container-worker>", "exec")


if __name__ == "__main__":
    unittest.main()
