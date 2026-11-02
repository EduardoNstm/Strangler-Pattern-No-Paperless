# ruff: noqa: INP001
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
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
            "cli-project-v2",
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
        self.assertTrue(any(value.endswith('reports with spaces') for value in data['args']))
        self.assertIn("cli-project", data["args"])
        self.assertIn("cli-project-v2", data["args"])
        self.assertIn("tesseract", data["args"])
        self.assertEqual(data["args"][-1], "--cleanup")
        self.assertEqual(data["env"]["PAPERLESS_OCR_POC_PROJECT_NAME"], "cli-project")
        self.assertEqual(data['env']['OCR_ENGINE'], 'tesseract')
        self.assertEqual(data['env']['PAPERLESS_OCR_POC_VOLUME_NAMESPACE'], 'cli-project-v2')

    def test_inconsistent_namespace_and_personal_env_are_rejected(self):
        for args in (('--project-name', 'one', '--volume-namespace', 'another-v2'),
                     ('--env-file', '.env'), ('--suite', 'all')):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(self.capture.exists())

    def test_disposable_env_files_are_exclusive_and_empty(self):
        paths = []
        for _ in range(2):
            result = self.invoke(extra={'OCR_COMPOSE_WAIT_SECONDS': '123', 'OCR_E2E_TIMEOUT_SECONDS': '150'})
            self.assertEqual(result.returncode, 0, result.stderr)
            data = self.data()
            path = data['args'][data['args'].index('--env-file') + 1]
            result = subprocess.run([BASH, '-c', 'test -f "$1" && test ! -s "$1"', 'bash', path], check=False)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(data['env']['OCR_COMPOSE_WAIT_SECONDS'], '123')
            self.assertEqual(data['env']['OCR_E2E_TIMEOUT_SECONDS'], '150')
            paths.append(path)
        self.assertNotEqual(*paths)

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

    @unittest.skipIf(os.name == 'nt', 'GNU timeout process groups require the supported POSIX runner')
    def test_external_timeout_propagates_term_and_fails(self):
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        timeout_stub = bin_dir / 'timeout'
        timeout_stub.write_text('#!/usr/bin/env bash\n'
                                '[[ "$1" == --signal=TERM && "$2" == --kill-after=30s ]] || exit 99\n'
                                'shift 3\nexec /usr/bin/timeout --signal=TERM --kill-after=1s 0.5 "$@"\n',
                                encoding='utf-8', newline='\n')
        timeout_stub.chmod(0o755)
        signal_file = self.base / 'signal.txt'
        (self.ocr / 'scripts/test-ocr.sh').write_text('#!/usr/bin/env bash\n'
            'trap \'printf interrupted >"$STUB_SIGNAL"; exit 143\' TERM\nwhile :; do sleep 0.05; done\n',
            encoding='utf-8', newline='\n')
        result = subprocess.run([BASH, '-c', 'export PATH="$1:$PATH"; shift; exec bash "$@"', 'bash',
                                 bin_dir.as_posix(), (ROOT / 'scripts/test-ocr-integration.sh').as_posix()],
                                env={**self.env, 'STUB_SIGNAL': signal_file.as_posix()}, cwd=self.base,
                                check=False, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertEqual(signal_file.read_text(), 'interrupted')


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.harness = load_module(
            "infra_harness",
            ROOT / "tests/integration/support/ocr_e2e_harness.py",
        )
        self.runtime = load_module(
            "infra_runtime",
            ROOT / "tests/integration/support/ocr_e2e_runtime.py",
        )
        with mock.patch.dict(sys.modules, {"ocr_e2e_runtime": self.runtime}):
            self.worker = load_module(
                "infra_worker",
                ROOT / "tests/integration/support/ocr_e2e_worker.py",
            )

    def test_historical_project_default_and_timeout_validation(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            harness = load_module(
                "legacy_defaults",
                ROOT / "tests/integration/support/ocr_e2e_harness.py",
            )
            self.assertEqual(harness.COMPOSE_PROJECT, "paperless-ocr-poc-integration")
            self.assertEqual(harness.e2e_timeout_seconds.__wrapped__(), 360)
            for value in ("nan", "inf", "0", "-1"):
                os.environ["OCR_E2E_TIMEOUT_SECONDS"] = value
                with self.assertRaises(AssertionError):
                    harness.e2e_timeout_seconds.__wrapped__()

    def test_health_contract_engine_extended_and_invalid(self):
        for health in (
            {"status": "ok", "engine": "ocr-mock"},
            {"status": "ok", "engine": "ocr-mock", "extra": 1},
            {"status": "ok", "ready": True, "engine": "ocr-mock", "contract_version": "1"},
        ):
            self.worker.validate_mock_health(health)
        for health in (
            [],
            {},
            {"status": "ok"},
            {"status": "ok", "engine": "mock"},
            {"status": "unavailable"},
            {"status": "ok", "ready": False},
            {"status": "ok", "ready": "true"},
            {"status": "ok", "engine": "tesseract"},
        ):
            with self.subTest(health=health), self.assertRaises(AssertionError):
                self.worker.validate_mock_health(health)

    def test_harness_uses_runner_override_on_same_project(self):
        project = self.harness.COMPOSE_PROJECT
        namespace = project + '-v2'
        with tempfile.TemporaryDirectory() as directory:
            override = Path(directory) / 'compose.runner.json'
            override.write_text('{}')
            labels = {'com.docker.compose.project': project,
                      'com.docker.compose.project.config_files': str(self.harness.COMPOSE_FILE)}
            outputs = ['', 'paperless\ndb\nbroker\nocr-mock', 'container-a\ncontainer-b',
                       json.dumps([{'Project': project}] * 4),
                       json.dumps([{'Config': {'Labels': labels}, 'Mounts': [{'Type': 'volume', 'Name': namespace + '-db'}]}] * 2),
                       json.dumps([{'Labels': labels}])]
            with mock.patch.dict(os.environ, {'OCR_REPO': directory, 'OCR_E2E_COMPOSE_OVERRIDE': str(override),
                                             'PAPERLESS_OCR_POC_VOLUME_NAMESPACE': namespace}), \
                 mock.patch.object(self.harness, 'compose_run', side_effect=[mock.Mock(stdout=value) for value in outputs]) as run:
                compose = self.harness.integration_compose.__wrapped__()
            self.assertEqual(compose[0][-2:], ['-f', str(override)])
            self.assertEqual(compose[0][compose[0].index('--project-name') + 1], project)
            for call in run.call_args_list:
                command = call.args[0][0]
                if 'compose' in command:
                    self.assertIn(str(override), command)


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


class CIExecutionTests(unittest.TestCase):
    def setUp(self):
        self.ci = load_module('execution_ci', ROOT / 'scripts/ocr_integration_ci.py')

    def test_focused_executes_permissions_and_propagates_failure(self):
        with mock.patch.object(self.ci, 'check_toolchain'), mock.patch.object(self.ci.subprocess, 'run', return_value=mock.Mock(returncode=37)) as run:
            env = {'OCR_REPO': '/isolated/ocr', 'OCR_REPORTS_DIR': '/isolated/reports'}
            self.assertEqual(self.ci.focused(env), 37)
        command = run.call_args.args[0]
        for name in ('test_ocr_permissions.py', 'test_ocr_config.py', 'test_remote_ocr_config.py', 'test_consumer.py::TestConsumerACL'):
            self.assertTrue(any(arg.endswith(name) for arg in command), name)
        self.assertIn(str(ROOT / 'scripts/tests'), command)
        self.assertIn('--frozen', command)
        self.assertNotIn(str(ROOT / 'src'), command)

    def test_toolchain_checks_exact_versions_with_observed_values(self):
        for values, valid, observed in ((['uv 0.11.11', '/python', '3.14.8'], True, ''),
                                        (['uv 0.11.10'], False, '0.11.10'),
                                        (['uv 0.11.11 (hash)', '/python', '3.14.5'], False, '3.14.5')):
            with self.subTest(values=values), mock.patch.object(self.ci, 'checked', side_effect=values):
                if valid:
                    self.ci.check_toolchain({})
                else:
                    with self.assertRaises(self.ci.ConfigurationError) as error:
                        self.ci.check_toolchain({})
                    self.assertIn(observed, str(error.exception))
        with mock.patch.object(self.ci, 'checked', side_effect=['uv 0.11.11', self.ci.ConfigurationError('missing')]):
            with self.assertRaisesRegex(self.ci.ConfigurationError, '3.14.8.*indisponível'):
                self.ci.check_toolchain({})

    def test_ci_environment_isolated_per_job_and_disposable(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(self.ci, 'ROOT', Path(directory)):
            envs = []
            for job in ('30', '31'):
                with mock.patch.dict(os.environ, {'CI_PROJECT_ID': '10', 'CI_PIPELINE_ID': '20', 'CI_JOB_ID': job,
                                                   'OCR_MOCK_DEV_TOKEN': 'personal'}, clear=True):
                    envs.append(self.ci.environment())
            for name in ('OCR_REPO', 'OCR_REPORTS_DIR', 'UV_PROJECT_ENVIRONMENT', 'PAPERLESS_OCR_POC_PROJECT_NAME',
                         'PAPERLESS_OCR_POC_VOLUME_NAMESPACE', 'OCR_MOCK_DEV_TOKEN'):
                self.assertNotEqual(envs[0][name], envs[1][name])
            self.assertEqual(envs[0]['UV_PYTHON'], '3.14.8')
            self.assertEqual(envs[0]['UV_PYTHON_DOWNLOADS'], 'never')
            self.assertNotEqual(envs[0]['OCR_MOCK_DEV_TOKEN'], 'personal')

    def test_integrated_functional_failure_reaches_ci_result(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            ocr = base / 'ocr'
            (ocr / 'scripts').mkdir(parents=True)
            for name in ('test-ocr.sh', 'ocr_test_support.py'):
                (ocr / 'scripts' / name).touch()
            env = dict(OCR_REPO=str(ocr), OCR_REPORTS_DIR=str(base), OCR_ENGINE='tesseract',
                       CI_COMMIT_SHA='a' * 40, PAPERLESS_OCR_POC_PROJECT_NAME='unique',
                       PAPERLESS_OCR_POC_VOLUME_NAMESPACE='unique-v2')
            integration = base / 'run-one/integration'
            integration.mkdir(parents=True)
            (integration / 'junit.xml').write_text('<testsuites><testsuite tests="2" failures="1" errors="0" skipped="0"/></testsuites>')
            (integration / 'summary.json').write_text(json.dumps({'exit_code': 1, 'stage': 'tests', 'collected': 2,
                'selected_targets': ['test_ocr_acl_real_e2e.py', 'test_ocr_acl_permissions_e2e.py']}))
            with mock.patch.object(self.ci, 'environment', return_value=env), \
                 mock.patch.object(self.ci, 'checked', return_value='a' * 40), \
                 mock.patch.object(self.ci, 'checkout_ocr', return_value='b' * 40), \
                 mock.patch.object(self.ci, 'check_toolchain'), \
                 mock.patch.object(self.ci.subprocess, 'run', return_value=mock.Mock(returncode=1)), \
                 mock.patch.object(sys, 'argv', ['ocr_integration_ci.py', 'integration']):
                self.assertEqual(self.ci.main(), 1)
            summary = json.loads((base / 'ci-summary.json').read_text())
            self.assertEqual(summary['exit_code'], 1)
            self.assertEqual(summary['test_reports'][0]['failures'], 1)
            self.assertEqual(summary['runner_results'][0]['stage'], 'tests')
            self.assertEqual(summary['tests_executed'], 2)
            # Re-running report generation must not include ci-junit as product tests.
            self.ci.write_result(env, 'integration', 1, 1, {})
            self.assertEqual(json.loads((base / 'ci-summary.json').read_text())['tests_executed'], 2)

    def test_missing_test_report_cannot_make_ci_green(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(OCR_REPORTS_DIR=directory, OCR_ENGINE='mock', PAPERLESS_OCR_POC_PROJECT_NAME='unique',
                       PAPERLESS_OCR_POC_VOLUME_NAMESPACE='unique-v2')
            self.assertEqual(self.ci.write_result(env, 'integration', 0, 1, {}, 'integration'), 2)
            summary = json.loads((Path(directory) / 'ci-summary.json').read_text())
            self.assertEqual(summary['tests_executed'], 0)
            self.assertEqual(summary['stage'], 'test-reports')


class PipelineTests(unittest.TestCase):
    def test_docker_executor_has_explicit_image_and_isolated_checkout(self):
        import yaml

        pipeline = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
        self.assertEqual(pipeline["default"]["image"], {
            "name": (
                "registry.gitlab.com/jala-university1/cohort-3/pt.cssd-365.ga.t2.26.m2/sb/grupo2/"
                "paperless/ci-tools@sha256:fb82a877c4047d699be4fa8d46490f04f38093e5acda6e033b7c8e7da5efbd20"
            ), "entrypoint": [""]})
        self.assertEqual(pipeline["variables"]["GIT_CLONE_PATH"],
                         "$CI_BUILDS_DIR/$CI_CONCURRENT_ID/$CI_PROJECT_PATH")
        self.assertNotIn("OCR_CI_JOB_IMAGE", pipeline["variables"])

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
        self.assertNotIn('allow_failure', real)
        self.assertEqual(real['tags'], ['ocr-docker'])
        # Evaluate this deliberately narrow GitLab rule, including no-match exclusion.
        self.assertEqual(real['rules'], [{'if': '$OCR_CI_ENABLE_TESSERACT == "true"'}])
        for value, included in (('true', True), ('false', False), ('', False), ('TRUE', False)):
            self.assertEqual(value == real['rules'][0]['if'].split('"')[1], included)
        common = pipeline[".ocr-job"]
        self.assertEqual(common["cache"]["key"]["files"], ["uv.lock"])
        self.assertEqual(common["cache"]["paths"], [".cache/uv/"])
        artifacts = common["artifacts"]
        self.assertEqual(artifacts["when"], "always")
        self.assertTrue(
            all(path.endswith((".json", ".xml")) for path in artifacts["paths"]),
        )
        self.assertTrue(all("work/" not in path for path in artifacts["paths"]))
        self.assertEqual(set(artifacts['paths']), {
            'tmp/test-results/*/ci-summary.json', 'tmp/test-results/*/ci-junit.xml',
            'tmp/test-results/*/focused/junit.xml', 'tmp/test-results/*/run-*/integration/summary.json',
            'tmp/test-results/*/run-*/integration/junit.xml'})

    def test_ocr_pipeline_matrix_and_artifacts(self):
        import yaml

        ocr = Path(os.environ.get('OCR_REPO', ROOT.parent / 'ocr'))
        pipeline = yaml.safe_load((ocr / '.gitlab-ci.yml').read_text(encoding='utf-8'))
        for name, tag in (('ocr-contract', 'ocr-docker'), ('ocr-acl', 'ocr-linux')):
            job = pipeline[name]
            self.assertEqual(job['parallel']['matrix'], [{'OCR_ENGINE': ['mock', 'tesseract']}])
            self.assertEqual(job['tags'], [tag])
            self.assertNotIn('allow_failure', job)
            self.assertIn('$OCR_ENGINE', job['script'][-1])
        self.assertTrue(all(path.endswith(('/summary.json', '/junit.xml')) and '/work/' not in path
                            for path in pipeline['.ocr-reports']['artifacts']['paths']))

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
