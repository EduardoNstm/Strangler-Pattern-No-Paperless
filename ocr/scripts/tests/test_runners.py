"""Regressões da orquestração; Docker/uv falsos, nenhum serviço externo iniciado."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash")
if os.name == "nt":
    BASH = str(
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
    )


def native_path(path):
    if os.name == 'nt' and re.match(r'/[a-zA-Z]/', path):
        path = path[1] + ':' + path[2:]
    return Path(path)

FAKE_TOOL = r"""#!/usr/bin/env python
import json, os, re, sys
from pathlib import Path
def native(path):
    if os.name == "nt" and re.match(r"/[a-zA-Z]/", path):
        return path[1] + ":" + path[2:]
    return path
args = sys.argv[1:]
kind = os.environ["FAKE_KIND"]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as stream:
    stream.write(json.dumps(dict(tool=kind, args=args, engine=os.getenv("OCR_ENGINE"),
                                pathconv=os.getenv("FAKE_PARENT_PATHCONV") or None,
                                pythonpath=os.getenv("PYTHONPATH"),
                                autoload=os.getenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD"),
                                django=os.getenv("DJANGO_SETTINGS_MODULE"),
                                override=os.getenv("OCR_E2E_COMPOSE_OVERRIDE"))) + "\n")
if kind == "uv":
    if "acl-prerequisites" in args:
        sys.exit(int(os.getenv("FAKE_PREREQ_STATUS", "0")))
    target = args[args.index("--ocr-junit") + 1]
    status = int(os.getenv("FAKE_TEST_STATUS", "0"))
    selected = [Path(name).name for name in args if name.endswith('.py') and '/' in name]
    failed_target = os.getenv('FAKE_FAIL_TARGET')
    if failed_target: status = int(failed_target in selected)
    tests = int(os.getenv("FAKE_TEST_COUNT", str(len(selected))))
    if not os.getenv("FAKE_NO_REPORT"):
        cases = ''.join('<testcase name="%s.test_scenario">%s</testcase>' %
                        (name, '<failure/>' if status and (not failed_target or name == failed_target) else '') for name in selected)
        Path(native(target)).write_text('<testsuite tests="%d" collected="%d" failures="%d" errors="0" skipped="0">%s</testsuite>' %
                                       (tests, tests, (1 if failed_target else len(selected)) if status else 0, cases if tests else ''))
    sys.exit(status)
if args[0] == "info":
    print("29.0.0")
    sys.exit(int(os.getenv("FAKE_DAEMON_STATUS", "0")))
if args[:2] == ["compose", "version"]:
    print(os.getenv("FAKE_COMPOSE_VERSION", "2.30.0")); sys.exit(0)
if args[0] == "buildx":
    print("buildx v0.17.0"); sys.exit(0)
if args[0] == "build":
    sys.exit(int(os.getenv("FAKE_BUILD_STATUS", "0")))
if args[0] == "run":
    for arg in args:
        if arg.endswith(":/reports"):
            Path(native(arg[:-len(":/reports")]), "junit.xml").write_text('<testsuite tests="2" failures="0" errors="0" skipped="0"/>')
    sys.exit(int(os.getenv("FAKE_TEST_STATUS", "0")))
if args[0] == "volume":
    if args[1] == "ls" and os.getenv("FAKE_FOREIGN_VOLUME"):
        print(os.environ["PAPERLESS_OCR_POC_VOLUME_NAMESPACE"] + "-db")
    elif args[1] == "inspect":
        print(os.getenv("FAKE_VOLUME_OWNER", "another-project"))
    sys.exit(int(os.getenv("FAKE_VOLUME_STATUS", "0")))
if args[0] == "compose":
    if "config" in args:
        context = os.environ["FAKE_CONTEXT"]
        project = args[args.index("--project-name") + 1]
        namespace = os.environ["PAPERLESS_OCR_POC_VOLUME_NAMESPACE"]
        files = [args[index + 1] for index, value in enumerate(args) if value == '-f']
        override = json.loads(Path(native(files[-1])).read_text(encoding='utf-8')) if len(files) > 1 else {}
        acl = override.get('services', {}).get('paperless', {}).get('build', {}).get('additional_contexts', {}).get('ocr_acl', context)
        print(json.dumps(dict(name=project, services={
            "ocr-mock": {"build": {"context": context, "args": {"OCR_ENGINE": os.getenv("OCR_ENGINE", "mock")}}},
            "paperless": {"build": {"context": context, "additional_contexts": {"ocr_acl": acl}},
                          "ports": [{"host_ip": "127.0.0.1", "published": "0", "target": 8000}]},
            "db": {}, "broker": {}}, volumes={"db": {"name": namespace + "-db"}})))
        sys.exit(0)
    if "ps" in args:
        if os.getenv('FAKE_EXISTING_PROJECT'): print('existing-container')
        sys.exit(0)
    if "up" in args:
        sys.exit(int(os.getenv("FAKE_UP_STATUS", "0")))
    if "down" in args:
        sys.exit(int(os.getenv("FAKE_DOWN_STATUS", "0")))
sys.exit(0)
"""


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp_root = ROOT / "reports" / "runner-checks"
        temp_root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(
            prefix="ocr infra espaços á ", dir=temp_root
        )
        self.base = Path(self.temp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        fake = self.base / "fake_tool.py"
        fake.write_text(FAKE_TOOL, encoding="utf-8", newline="\n")
        for name in ("docker", "uv"):
            path = self.bin / name
            wrapper = (
                '#!/usr/bin/env bash\nexport FAKE_PARENT_PATHCONV="${MSYS_NO_PATHCONV-}"\n'
                + 'if [[ "${FAKE_INTERRUPT:-}" == 1 && "$*" == *--ocr-junit* ]]; then kill -TERM "$PPID"; sleep 1; exit 143; fi\n'
                + "FAKE_KIND="
                + name
                + " MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' "
                + shlex.quote(Path(sys.executable).as_posix())
                + " "
                + shlex.quote(fake.as_posix())
                + ' "$@"\n'
            )
            path.write_text(wrapper, encoding="utf-8", newline="\n")
            path.chmod(0o755)
        self.paperless = self.base / "paperless checkout á"
        for name in (
            "pyproject.toml",
            "uv.lock",
            "src/paperless/parsers/__init__.py",
            "src/documents/parsers.py",
            "Dockerfile",
            "docker/compose/docker-compose.ocr-poc-integration.yml",
            "tests/integration/test_ocr_acl_e2e.py",
            "tests/integration/support/ocr_e2e_worker.py",
            "tests/integration/test_ocr_acl_real_e2e.py",
            "tests/integration/test_ocr_acl_permissions_e2e.py",
            "tests/integration/pytest.ini",
            "tests/integration/conftest.py",
            "tests/integration/support/ocr_e2e_harness.py",
            "tests/integration/support/ocr_e2e_runtime.py",
            "tests/integration/support/ocr_e2e_real_worker.py",
            "tests/integration/support/ocr_e2e_permissions_worker.py",
            "src/paperless_testing/permissions.py",
        ):
            path = self.paperless / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")
        dockerfile = self.paperless / "poc/Dockerfile.paperless-ocr-poc"
        dockerfile.parent.mkdir()
        dockerfile.write_text(
            'COPY --from=ocr_acl /pyproject.toml /tmp/acl/pyproject.toml\n'
            'COPY --from=ocr_acl /src/paperless_ocr_acl/*.py /tmp/acl/src/paperless_ocr_acl/\n', encoding="utf-8")
        # Metadados sintéticos; não criar commits/checkouts para os testes.
        git = self.bin / "git"
        git.write_text(
            '#!/usr/bin/env bash\nif [[ "$*" == *rev-parse* ]]; then printf "%s\\n" ' + "a" * 40 + '; elif [[ "${FAKE_DIRTY:-}" == 1 ]]; then printf " M local.py\\n"; fi\n',
            encoding="utf-8",
            newline="\n",
        )
        git.chmod(0o755)
        self.log = self.base / "calls.jsonl"
        self.envfile = self.base / "config.env"
        self.envfile.write_text("", encoding="utf-8")
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("OCR_", "PAPERLESS_", "FAKE_", "MSYS"))
        }
        self.env.update(
            FAKE_LOG=str(self.log),
            FAKE_CONTEXT=str(self.paperless),
            PAPERLESS_REPO=self.paperless.as_posix(),
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.invocation = 0

    def tearDown(self):
        self.temp.cleanup()

    def run_script(self, *args, script="testar-ocr.sh", linux=True, env=None):
        self.invocation += 1
        reports = self.base / f"reports {self.invocation} á"
        harness = self.base / "invoke.sh"
        command = [str(ROOT / "scripts" / script)]
        if script in ("testar-ocr.sh", "test-ocr-acl.sh"):
            command += ["--env-file", str(self.envfile), "--reports-dir", str(reports)]
        command += list(args)
        lines = [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            "stub_bin=$(cd -- " + shlex.quote(self.bin.as_posix()) + " && pwd)",
            'export PATH="$stub_bin:$PATH"',
            '[[ "$(command -v docker)" == "$stub_bin/docker" ]]',
            '[[ "$(command -v uv)" == "$stub_bin/uv" ]]',
        ]
        if linux:
            # Somente stubs: nenhum lockfile é instalado no Windows.
            lines += ["export OSTYPE=linux-gnu", "unset OS"]
        lines += [
            "exec bash "
            + " ".join(shlex.quote(item.replace("\\", "/")) for item in command)
        ]
        harness.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        result = subprocess.run(
            [BASH, str(harness)],
            check=False,
            env={**self.env, **(env or {})},
            cwd=self.base,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=45,
        )
        return result, reports

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
        ]

    def test_contract_has_no_paperless_or_secrets_requirement(self):
        result, reports = self.run_script(
            "--suite", "contract", env={"PAPERLESS_REPO": ""}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        self.assertEqual([call["args"][0] for call in calls], ["info", "build", "run"])
        self.assertTrue(all(call["pathconv"] is None for call in calls))
        summary = json.loads(
            next(reports.glob("*/contract/summary.json")).read_text(encoding="utf-8")
        )
        self.assertEqual(summary["counts"]["tests"], 2)
        self.assertEqual(summary["engine"], "mock")

    def test_acl_selects_real_checks_with_frozen_paperless_without_docker(self):
        result, reports = self.run_script("--engine", "tesseract", script="test-ocr-acl.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        self.assertEqual([call["tool"] for call in calls], ["uv", "uv"])
        self.assertEqual(calls[-1]["engine"], "mock")
        self.assertIn("--frozen", calls[-1]["args"])
        self.assertIn("src", calls[-1]["pythonpath"])
        self.assertNotIn("test_ocr_acl_e2e.py", " ".join(calls[-1]["args"]))
        for filename in ("test_acl_parser.py", "test_acl_validation.py", "test_acl_real.py",
                         "test_acl_limits.py", "test_acl_circuit.py", "test_acl_comparison.py",
                         "test_acl_contract_mapping.py", "test_acl_schema_mapping.py"):
            self.assertIn(filename, " ".join(calls[-1]["args"]))
        self.assertIn("--ocr-required-target", calls[-1]["args"])
        self.assertIn("--ocr-no-skips", calls[-1]["args"])
        summary = json.loads(next(reports.glob("*/acl/summary.json")).read_text(encoding="utf-8"))
        self.assertEqual(summary["controlled_server_engine"], "mock+tesseract")

    def test_invalid_parameters_do_not_start_tools(self):
        for args in (
            ("--suite", "bad"),
            ("--engine", "bad"),
            ("--project-name", "BAD/name"),
            ("--volume-namespace", "../foreign"),
            ("--suite",),
            ("--unknown",),
        ):
            with self.subTest(args=args):
                result, _ = self.run_script(*args)
                self.assertEqual(result.returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_tesseract_never_runs_mock_e2e(self):
        result, reports = self.run_script(
            "--suite", "integration", "--engine", "tesseract", env=self.integration_env()
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        call = next(call for call in self.calls() if call['tool'] == 'uv')
        targets = [arg for arg in call['args'] if arg.endswith('.py') and '/' in arg]
        self.assertEqual([Path(arg).name for arg in targets], ['test_ocr_acl_real_e2e.py', 'test_ocr_acl_permissions_e2e.py'])
        self.assertEqual(native_path(call['args'][call['args'].index('-c') + 1]), self.paperless / 'tests/integration/pytest.ini')
        self.assertEqual(call['autoload'], '1')
        self.assertIsNone(call['django'])
        self.assertIn('--confcutdir', call['args'])
        self.assertIn('--frozen', call['args'])
        summary = json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8'))
        self.assertEqual(len(summary['selected_targets']), 2)
        self.assertEqual(len(summary['target_results']), 2)
        self.assertEqual(summary['collected'], 2)

    def test_missing_checkout_and_credentials_do_not_start_services(self):
        result, _ = self.run_script("--suite", "acl", env={"PAPERLESS_REPO": ""})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("PAPERLESS_REPO", result.stderr)
        result, _ = self.run_script("--suite", "integration")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("PAPERLESS_OCR_POC_DB_PASSWORD", result.stderr)
        self.assertFalse(any("up" in call["args"] for call in self.calls()))

    @unittest.skipUnless(os.name == "nt", "Windows/Git Bash boundary")
    def test_native_windows_acl_is_rejected_before_uv(self):
        result, _ = self.run_script("--suite", "acl", linux=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("WSL2", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_failure_status_survives_report_generation_and_stops_all(self):
        result, reports = self.run_script(env={"FAKE_TEST_STATUS": "37"})
        self.assertEqual(result.returncode, 37, result.stderr)
        summary = json.loads(
            next(reports.glob("*/contract/summary.json")).read_text(encoding="utf-8")
        )
        self.assertEqual(summary["exit_code"], 37)
        self.assertFalse(list(reports.glob("*/acl")))
        self.assertFalse(any(call["tool"] == "uv" for call in self.calls()))

    def test_dotenv_is_data_and_cli_environment_take_precedence(self):
        marker = self.base / "must-not-exist"
        self.envfile.write_text(
            "OCR_ENGINE=tesseract\nPAPERLESS_OCR_POC_PROJECT_NAME=from-file\n"
            + "OCR_IDIOMA='$(touch "
            + marker.as_posix()
            + ")'\n",
            encoding="utf-8",
        )
        result, _ = self.run_script(
            "--suite",
            "contract",
            "--engine",
            "mock",
            env={"PAPERLESS_OCR_POC_PROJECT_NAME": "from-env"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        build = next(call for call in self.calls() if call["args"][0] == "build")
        self.assertIn("OCR_ENGINE=mock", build["args"])
        self.assertIn("from-env", " ".join(build["args"]))
        self.assertFalse(marker.exists())

    def test_dotenv_cannot_redirect_internal_runner_paths(self):
        self.envfile.write_text(
            "OCR_REPO=/missing\nOCR_SUPPORT=/missing.py\n", encoding="utf-8"
        )
        result, _ = self.run_script("--suite", "contract")
        self.assertEqual(result.returncode, 0, result.stderr)

    def integration_env(self, **extra):
        return dict(
            PAPERLESS_OCR_POC_DB_PASSWORD="private-db",
            PAPERLESS_OCR_POC_SECRET_KEY="private-key",
            OCR_MOCK_DEV_TOKEN="private-token",
            **extra,
        )

    def test_integration_preserves_failure_resources_by_default(self):
        result, _ = self.run_script(
            "--suite", "integration", env=self.integration_env(FAKE_TEST_STATUS="23")
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        calls = self.calls()
        self.assertTrue(any("up" in call["args"] for call in calls))
        self.assertFalse(any("down" in call["args"] for call in calls))

    def test_mock_only_requires_and_selects_mock_files(self):
        for filename in ('test_ocr_acl_real_e2e.py', 'test_ocr_acl_permissions_e2e.py',
                         'support/ocr_e2e_real_worker.py', 'support/ocr_e2e_permissions_worker.py'):
            (self.paperless / 'tests/integration' / filename).unlink()
        result, _ = self.run_script('--suite', 'integration', env=self.integration_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        uv = next(call for call in self.calls() if call['tool'] == 'uv')
        self.assertEqual([Path(arg).name for arg in uv['args'] if arg.endswith('.py') and '/' in arg], ['test_ocr_acl_e2e.py'])

    def test_required_real_files_fail_before_any_docker_resource(self):
        for filename in ('test_ocr_acl_real_e2e.py', 'test_ocr_acl_permissions_e2e.py', 'conftest.py', 'pytest.ini',
                         'support/ocr_e2e_harness.py', 'support/ocr_e2e_runtime.py',
                         'support/ocr_e2e_real_worker.py', 'support/ocr_e2e_permissions_worker.py'):
            with self.subTest(filename=filename):
                path = self.paperless / 'tests/integration' / filename
                path.unlink()
                result, reports = self.run_script('--suite', 'integration', '--engine', 'tesseract', env=self.integration_env())
                path.touch()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(filename, result.stderr)
                self.assertEqual(self.calls(), [])
                summary = json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8'))
                self.assertEqual(summary['tests_executed'], 0)
                self.assertIsNone(summary['counts'])
                self.assertFalse(summary['pytest_invoked'])
                self.assertEqual(len(summary['selected_targets']), 2)

    def test_acl_context_and_override_match_checkout_and_lifecycle(self):
        result, reports = self.run_script('--suite', 'integration', '--cleanup', env=self.integration_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        run = next(reports.glob('run-*'))
        context = run / 'work/acl-build-context'
        source = ROOT / 'packages/paperless-ocr-acl'
        expected = {'pyproject.toml', *(path.relative_to(source).as_posix() for path in (source / 'src/paperless_ocr_acl').glob('*.py'))}
        self.assertEqual({path.relative_to(context).as_posix() for path in context.rglob('*') if path.is_file()}, expected)
        for name in expected:
            self.assertEqual((context / name).read_bytes(), (source / name).read_bytes())
        override = run / 'work/compose.runner.json'
        data = json.loads(override.read_text(encoding='utf-8'))
        self.assertEqual(Path(data['services']['paperless']['build']['additional_contexts']['ocr_acl']), context.resolve())
        self.assertNotIn('context', data['services']['paperless']['build'])
        recipe = Path(data['services']['paperless']['build']['dockerfile'])
        self.assertTrue(recipe.is_relative_to(run))
        for path in (source / 'src/paperless_ocr_acl').glob('*.py'):
            self.assertIn('/src/paperless_ocr_acl/' + path.name, recipe.read_text(encoding='utf-8'))
        calls = [call for call in self.calls() if call['args'][0] == 'compose' and 'version' not in call['args']]
        projects = {call['args'][call['args'].index('--project-name') + 1] for call in calls}
        self.assertEqual(len(projects), 1)
        for call in calls:
            self.assertEqual(native_path(call['args'][call['args'].index('-f', call['args'].index('-f') + 1) + 1]), override)
        uv = next(call for call in self.calls() if call['tool'] == 'uv')
        self.assertEqual(native_path(uv['override']), override)

    def test_each_real_scenario_failure_is_reported_and_fails(self):
        for target in ('test_ocr_acl_real_e2e.py', 'test_ocr_acl_permissions_e2e.py'):
            with self.subTest(target=target):
                result, reports = self.run_script('--suite', 'integration', '--engine', 'tesseract',
                                                  env=self.integration_env(FAKE_FAIL_TARGET=target))
                self.assertEqual(result.returncode, 1, result.stderr)
                summary = json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8'))
                self.assertEqual(summary['counts']['failures'], 1)
                failed = [entry for entry in summary['target_results'] if entry['failures']]
                self.assertEqual(len(failed), 1)
                self.assertTrue(failed[0]['target'].endswith(target))

    def test_term_records_interruption_and_only_cleans_selected_project(self):
        result, reports = self.run_script('--suite', 'integration', '--project-name', 'interrupt-fixture', '--cleanup',
                                          env=self.integration_env(FAKE_INTERRUPT='1'))
        self.assertEqual(result.returncode, 143, result.stderr)
        summary = json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8'))
        self.assertEqual(summary['stage'], 'interrupted')
        self.assertEqual(summary['exit_code'], 143)
        self.assertEqual(summary['tests_executed'], 0)
        down = next(call for call in self.calls() if 'down' in call['args'])
        self.assertIn('interrupt-fixture', down['args'])
        self.assertNotIn('-v', down['args'])

    def test_dirty_flags_and_build_failure_without_tests(self):
        result, reports = self.run_script('--suite', 'integration', env=self.integration_env(FAKE_DIRTY='1'))
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8'))
        self.assertTrue(summary['ocr_dirty'])
        self.assertTrue(summary['paperless_dirty'])
        self.log.unlink()
        result, reports = self.run_script('--suite', 'contract', env={'FAKE_BUILD_STATUS': '29'})
        self.assertEqual(result.returncode, 29, result.stderr)
        self.assertFalse(any(call['args'][0] == 'run' for call in self.calls()))
        summary = json.loads(next(reports.glob('*/contract/summary.json')).read_text(encoding='utf-8'))
        self.assertEqual(summary['tests_executed'], 0)
        self.assertEqual(summary['stage'], 'build')

    def test_build_failure_and_empty_or_missing_reports_never_pass(self):
        for extra, expected, stage in (({'FAKE_UP_STATUS': '19'}, 19, 'build-startup'),
                                       ({'FAKE_TEST_COUNT': '0'}, 2, 'test-reports'),
                                       ({'FAKE_NO_REPORT': '1'}, 2, 'test-reports')):
            with self.subTest(extra=extra):
                if self.log.exists(): self.log.unlink()
                result, reports = self.run_script('--suite', 'integration', env=self.integration_env(**extra))
                self.assertEqual(result.returncode, expected, result.stderr)
                summary = json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8'))
                self.assertEqual(summary['exit_code'], expected)
                self.assertEqual(summary['stage'], stage)
                if 'FAKE_UP_STATUS' in extra:
                    self.assertFalse(any(call['tool'] == 'uv' for call in self.calls()))
                    self.assertEqual(summary['tests_executed'], 0)

    def test_prerequisites_fail_before_acl_pytest(self):
        result, _ = self.run_script('--engine', 'tesseract', script='test-ocr-acl.sh', env={'FAKE_PREREQ_STATUS': '17'})
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertEqual(len(self.calls()), 1)
        self.assertNotIn('--ocr-junit', self.calls()[0]['args'])

    def test_existing_project_and_owned_volumes_are_rejected(self):
        for extra in ({'FAKE_EXISTING_PROJECT': '1'},
                      {'FAKE_FOREIGN_VOLUME': '1', 'FAKE_VOLUME_OWNER': 'fixture'}):
            with self.subTest(extra=extra):
                if self.log.exists(): self.log.unlink()
                result, _ = self.run_script('--suite', 'integration', '--project-name', 'fixture', '--cleanup', env=self.integration_env(**extra))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(any('up' in call['args'] or 'down' in call['args'] for call in self.calls()))

    def test_cleanup_failure_after_success_is_reported(self):
        result, reports = self.run_script('--suite', 'integration', '--cleanup', env=self.integration_env(FAKE_DOWN_STATUS='42'))
        self.assertEqual(result.returncode, 42, result.stderr)
        summary = json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8'))
        self.assertEqual(summary['exit_code'], 42)
        self.assertEqual(summary['stage'], 'cleanup')

    def test_integration_defaults_isolate_projects_namespaces_and_images(self):
        summaries = []
        for _ in range(2):
            result, reports = self.run_script('--suite', 'integration', env=self.integration_env())
            self.assertEqual(result.returncode, 0, result.stderr)
            summaries.append(json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8')))
        for key in ('project', 'namespace', 'images'):
            self.assertNotEqual(summaries[0][key], summaries[1][key])

    @unittest.skipUnless(os.name == 'nt', 'Windows/Git Bash boundary')
    def test_windows_contract_supported_but_full_integration_rejected(self):
        result, _ = self.run_script('--suite', 'contract', linux=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        for call in self.calls():
            self.assertEqual(call['pathconv'], '1')
        self.log.unlink()
        result, _ = self.run_script('--suite', 'integration', linux=False, env=self.integration_env())
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('WSL2', result.stderr)
        self.assertEqual(self.calls(), [])

    def test_explicit_cleanup_cannot_mask_original_failure(self):
        result, reports = self.run_script(
            "--suite",
            "integration",
            "--cleanup",
            env=self.integration_env(FAKE_TEST_STATUS="23", FAKE_DOWN_STATUS="42"),
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        down = next(call for call in self.calls() if "down" in call["args"])
        self.assertNotIn("-v", down["args"])
        summary = json.loads(next(reports.glob('*/integration/summary.json')).read_text(encoding='utf-8'))
        self.assertEqual(summary['stage'], 'tests')
        self.assertEqual(summary['exit_code'], 23)
        self.assertEqual(summary['cleanup_exit_code'], 42)

    def test_all_runs_three_suites_and_reports_each(self):
        result, reports = self.run_script(env=self.integration_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            {p.parent.name for p in reports.glob("*/*/summary.json")},
            {"contract", "acl", "integration"},
        )
        self.assertEqual(sum(call["tool"] == "uv" for call in self.calls()), 3)
        acl = next(call for call in self.calls() if call["tool"] == "uv" and '--ocr-junit' in call['args'])
        self.assertIn("test_acl_validation.py", " ".join(acl["args"]))
        self.assertNotIn("test_acl_real.py", " ".join(acl["args"]))

    def test_volume_api_error_is_not_treated_as_an_unused_namespace(self):
        result, _ = self.run_script(
            "--suite", "integration", env=self.integration_env(FAKE_VOLUME_STATUS="31")
        )
        self.assertEqual(result.returncode, 31, result.stderr)
        self.assertFalse(any("up" in call["args"] for call in self.calls()))

    def test_dev_commands_keep_selected_project_and_engine(self):
        self.envfile.write_text(
            "OCR_ENGINE=tesseract\nOCR_MOCK_DEV_TOKEN=fixture\n", encoding="utf-8"
        )
        env = {
            "OCR_ENV_FILE": self.envfile.as_posix(),
            "PAPERLESS_OCR_POC_PROJECT_NAME": "dev-fixture",
            "PAPERLESS_OCR_POC_VOLUME_NAMESPACE": "dev-fixture-v2",
        }
        for script in ("dev-up.sh", "dev-down.sh"):
            result, _ = self.run_script(script=script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
        up = next(call for call in self.calls() if "up" in call["args"])
        self.assertIn("dev-fixture", up["args"])
        self.assertEqual(up["engine"], "tesseract")
        self.assertTrue(any("exec" in call["args"] for call in self.calls()))

    def test_foreign_namespace_is_rejected_before_up(self):
        result, _ = self.run_script(
            "--suite", "integration", env=self.integration_env(FAKE_FOREIGN_VOLUME="1")
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("outro projeto", result.stderr)
        self.assertFalse(any("up" in call["args"] for call in self.calls()))

    def test_compose_capability_and_daemon_failures(self):
        result, _ = self.run_script(
            "--suite",
            "integration",
            env=self.integration_env(FAKE_COMPOSE_VERSION="2.16.0"),
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        result, _ = self.run_script(
            "--suite", "contract", env={"FAKE_DAEMON_STATUS": "1"}
        )
        self.assertEqual(result.returncode, 2, result.stderr)

    def test_parallel_invocations_use_distinct_image_tags(self):
        for _ in range(2):
            result, _ = self.run_script("--suite", "contract")
            self.assertEqual(result.returncode, 0, result.stderr)
        tags = [
            call["args"][call["args"].index("-t") + 1]
            for call in self.calls()
            if call["args"][0] == "build"
        ]
        self.assertEqual(len(set(tags)), 2)

    def test_checkout_rejects_branch_and_credential_urls_without_fetch(self):
        for revision, url in (
            ("develop", "https://gitlab.example/group/paperless.git"),
            ("a" * 40, "https://user:secret@gitlab.example/group/paperless.git"),
        ):
            result, _ = self.run_script(
                script="ci-checkout-paperless.sh",
                env={
                    "PAPERLESS_CI_REVISION": revision,
                    "PAPERLESS_CI_REPOSITORY_URL": url,
                    "OCR_REPORTS_DIR": (self.base / "ci-reports").as_posix(),
                },
            )
            self.assertEqual(
                result.returncode, 2 if revision == "develop" else 1, result.stderr
            )
            self.assertNotIn("secret", result.stderr)


class ReportTests(unittest.TestCase):
    def support(self):
        spec = importlib.util.spec_from_file_location('report_support', ROOT / 'scripts/ocr_test_support.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_both_junit_roots_have_observed_counts(self):
        support = self.support()
        suite = '<testsuite tests="2" failures="1" errors="0" skipped="0"/>'
        expected = {'tests': 2, 'failures': 1, 'errors': 0, 'skipped': 0}
        self.assertEqual(support.junit_counts(ET.fromstring(suite)), expected)
        self.assertEqual(support.junit_counts(ET.fromstring('<testsuites tests="99">' + suite + '</testsuites>')), expected)

    def test_contract_rejects_empty_observability_or_real_suite(self):
        from unittest import mock
        from types import SimpleNamespace
        support = self.support()
        for empty, engine in (("test_observability.py", "mock"), ("test_engine_real.py", "tesseract")):
            def discover(directory, pattern):
                return unittest.TestSuite([] if pattern == empty else [
                    unittest.FunctionTestCase(lambda: None)])
            with (mock.patch.object(sys, "path", list(sys.path)),
                  mock.patch.object(support.importlib, "import_module", return_value=SimpleNamespace(ENGINE=engine)),
                  mock.patch.object(support.unittest.TestLoader, "discover", side_effect=discover)):
                with self.assertRaisesRegex(support.RunnerConfigError, empty):
                    support.run_contract("unused-report.xml", engine)

    def test_context_allowlist_excludes_caches_and_secrets(self):
        support = self.support()
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            package = base / 'ocr/packages/paperless-ocr-acl'
            names = ('pyproject.toml', 'src/paperless_ocr_acl/__init__.py', 'src/paperless_ocr_acl/parser.py',
                     'src/paperless_ocr_acl/client.py',
                     '.pytest_cache/cache', 'src/paperless_ocr_acl/__pycache__/parser.pyc', '.git/config', '.env',
                     'documents/private.pdf', 'reports/junit.xml', '.venv/secret')
            for name in names:
                path = package / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name, encoding='utf-8')
            dockerfile = base / 'paperless/poc/Dockerfile.paperless-ocr-poc'
            dockerfile.parent.mkdir(parents=True)
            for index, sources in enumerate((
                '/src/paperless_ocr_acl/*.py',
                '/src/paperless_ocr_acl/__init__.py /src/paperless_ocr_acl/parser.py',
            )):
                with self.subTest(sources=sources):
                    dockerfile.write_text('COPY --from=ocr_acl /pyproject.toml /tmp/pyproject.toml\n'
                                          f'COPY --from=ocr_acl {sources} /tmp/src/\n')
                    run = base / f'run á {index}'
                    support.prepare_build(base / 'ocr', base / 'paperless', run, 'fixture', 'unique')
                    context = run / 'work/acl-build-context'
                    self.assertEqual({path.relative_to(context).as_posix() for path in context.rglob('*') if path.is_file()}, set(names[:4]))
                    for name in names[:4]:
                        self.assertEqual((context / name).read_bytes(), (package / name).read_bytes())
                    generated = (run / 'work/Dockerfile.paperless-ocr-acl').read_text(encoding='utf-8')
                    self.assertIn('/src/paperless_ocr_acl/client.py', generated)
                    self.assertEqual(dockerfile.read_text(), 'COPY --from=ocr_acl /pyproject.toml /tmp/pyproject.toml\n'
                                     f'COPY --from=ocr_acl {sources} /tmp/src/\n')
                    self.assertTrue((package / '.pytest_cache/cache').is_file())
            dockerfile.write_text('COPY --from=ocr_acl / /tmp/\n')
            with self.assertRaises(support.RunnerConfigError):
                support.prepare_build(base / 'ocr', base / 'paperless', base / 'another', 'fixture', 'unique')

    def test_pytest_plugin_reports_failures_collection_and_empty_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            config = base / 'pytest.ini'
            config.write_text('[pytest]\n')
            cases = (
                ('def test_ok():\n    assert True\n', 0, 1, 0, 0),
                ('def test_failure():\n    assert False\n', 1, 1, 1, 0),
                ('raise RuntimeError("SECRET-DOCUMENT")\n', 2, 0, 0, 1),
                ('value = 1\n', 5, 0, 0, 0),
            )
            for source, status, collected, failures, errors in cases:
                with self.subTest(status=status):
                    target = base / 'test_case.py'
                    target.write_text(source)
                    report = base / 'junit.xml'
                    env = {**os.environ, 'PYTHONPATH': str(ROOT / 'scripts'), 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1',
                           'PYTHONDONTWRITEBYTECODE': '1'}
                    result = subprocess.run([sys.executable, '-m', 'pytest', '-c', str(config), '-p', 'ocr_test_support',
                                             '--ocr-junit', str(report), str(target)], env=env, capture_output=True, check=False)
                    self.assertEqual(result.returncode, status, result.stderr)
                    root = ET.parse(report).getroot()
                    self.assertEqual(int(root.get('collected')), collected)
                    self.assertEqual(int(root.get('failures')), failures)
                    self.assertEqual(int(root.get('errors')), errors)
                    self.assertNotIn('SECRET-DOCUMENT', report.read_text())

    def test_required_target_and_real_skips_fail_pytest(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'pytest.ini').write_text('[pytest]\n')
            target = base / 'test_real.py'
            env = {**os.environ, 'PYTHONPATH': str(ROOT / 'scripts'), 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'}
            for source, options in (('def test_ok(): pass\n', ['--ocr-required-target', 'test_missing.py']),
                                    ('import pytest\ndef test_real(): pytest.skip("unavailable")\n', ['--ocr-no-skips'])):
                target.write_text(source)
                result = subprocess.run([sys.executable, '-m', 'pytest', '-c', str(base / 'pytest.ini'), '-p', 'ocr_test_support',
                                         '--ocr-junit', str(base / 'junit.xml'), *options, str(target)],
                                        env=env, check=False, capture_output=True)
                self.assertNotEqual(result.returncode, 0, result.stderr)

    def test_ci_matrices_and_artifact_allowlist(self):
        import yaml
        pipeline = yaml.safe_load((ROOT / '.gitlab-ci.yml').read_text(encoding='utf-8'))
        for name in ('ocr-contract', 'ocr-acl'):
            self.assertEqual(pipeline[name]['parallel']['matrix'], [{'OCR_ENGINE': ['mock', 'tesseract']}])
            self.assertNotIn('allow_failure', pipeline[name])
        self.assertEqual(set(pipeline['.ocr-reports']['artifacts']['paths']), {
            'reports/*/run-*/contract/summary.json', 'reports/*/run-*/contract/junit.xml',
            'reports/*/run-*/acl/summary.json', 'reports/*/run-*/acl/junit.xml', 'reports/*/checkout/summary.json'})

    def test_acl_native_tools_and_languages_are_preflight_failures(self):
        from unittest import mock
        support = self.support()
        with mock.patch.dict(sys.modules, {'magic': None}):
            with self.assertRaisesRegex(support.RunnerConfigError, 'libmagic'):
                support.acl_prerequisites('mock')
        with mock.patch.dict(sys.modules, {'magic': mock.Mock()}):
            with mock.patch.object(support.shutil, 'which', return_value=None):
                with self.assertRaisesRegex(support.RunnerConfigError, 'tesseract.*gs.*convert'):
                    support.acl_prerequisites('tesseract')
            with mock.patch.object(support.shutil, 'which', return_value='/tools/executable'), \
                 mock.patch.object(support.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout='eng\n')):
                with self.assertRaisesRegex(support.RunnerConfigError, 'eng e por'):
                    support.acl_prerequisites('tesseract')

    def test_report_generation_failure_never_returns_success(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'junit.xml').write_text('<testsuite tests="1" failures="0" errors="0" skipped="0"/>')
            (base / 'summary.json').mkdir()
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/ocr_test_support.py'), 'summary',
                                     '--directory', str(base), '--suite', 'contract', '--engine', 'mock', '--status', '0',
                                     '--duration', '1', '--ocr-commit', 'a' * 40, '--paperless-commit', 'unavailable',
                                     '--project', 'fixture', '--namespace', 'fixture-v2'], check=False, capture_output=True)
            self.assertEqual(result.returncode, 2)

    def test_compose_json_uses_utf8_despite_native_windows_codepage(self):
        config = {
            "name": "fixture",
            "services": {
                "ocr-mock": {
                    "build": {
                        "context": str(ROOT / "services/ocr-mock"),
                        "args": {"OCR_ENGINE": "mock"},
                    }
                }
            },
        }
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/ocr_test_support.py"),
                "compose-check",
                "mock",
                "fixture",
            ],
            input=json.dumps(config, ensure_ascii=False).encode("utf-8"),
            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            check=False,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_junit_excludes_parameters_exception_text_and_logs(self):
        spec = importlib.util.spec_from_file_location(
            "ocr_support", ROOT / "scripts/ocr_test_support.py"
        )
        support = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(support)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "junit.xml"
            support.write_junit(
                target, [("test_function[SECRET-DOCUMENT]", "failure", 1.0)]
            )
            text = target.read_text(encoding="utf-8")
            self.assertNotIn("SECRET", text)
            self.assertEqual(ET.fromstring(text).get("failures"), "1")

    def test_shell_files_have_lf_and_valid_syntax(self):
        for path in (ROOT / "scripts").rglob("*.sh"):
            self.assertNotIn(b"\r", path.read_bytes(), str(path))
            result = subprocess.run(
                [BASH, "-n", str(path)], check=False, capture_output=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
