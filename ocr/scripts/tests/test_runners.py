"""Regressões da orquestração; Docker/uv falsos, nenhum serviço externo iniciado."""

from __future__ import annotations

import importlib.util
import json
import os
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
                                pythonpath=os.getenv("PYTHONPATH"))) + "\n")
if kind == "uv":
    target = args[args.index("--ocr-junit") + 1]
    Path(native(target)).write_text('<testsuite tests="3" failures="0" errors="0" skipped="0"/>')
    sys.exit(int(os.getenv("FAKE_TEST_STATUS", "0")))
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
        print("another-project")
    sys.exit(int(os.getenv("FAKE_VOLUME_STATUS", "0")))
if args[0] == "compose":
    if "config" in args:
        context = os.environ["FAKE_CONTEXT"]
        project = args[args.index("--project-name") + 1]
        namespace = os.environ["PAPERLESS_OCR_POC_VOLUME_NAMESPACE"]
        print(json.dumps(dict(name=project, services={
            "ocr-mock": {"build": {"context": context, "args": {"OCR_ENGINE": os.getenv("OCR_ENGINE", "mock")}}},
            "paperless": {"build": {"context": context, "additional_contexts": {"ocr_acl": context}},
                          "ports": [{"host_ip": "127.0.0.1", "published": "0", "target": 8000}]},
            "db": {}, "broker": {}}, volumes={"db": {"name": namespace + "-db"}})))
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
        ):
            path = self.paperless / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")
        # Metadados sintéticos; não criar commits/checkouts para os testes.
        git = self.bin / "git"
        git.write_text(
            "#!/usr/bin/env bash\nprintf '%s\\n' " + "a" * 40 + "\n",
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
        self.assertEqual([call["tool"] for call in calls], ["uv"])
        self.assertEqual(calls[0]["engine"], "mock")
        self.assertIn("--frozen", calls[0]["args"])
        self.assertIn("src", calls[0]["pythonpath"])
        self.assertNotIn("test_ocr_acl_e2e.py", " ".join(calls[0]["args"]))
        for filename in ("test_acl_parser.py", "test_acl_validation.py", "test_acl_real.py"):
            self.assertIn(filename, " ".join(calls[0]["args"]))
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
            "--suite", "integration", "--engine", "tesseract"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("TEST-01", result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertTrue(list(reports.glob("*/integration/summary.json")))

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

    def test_explicit_cleanup_cannot_mask_original_failure(self):
        result, _ = self.run_script(
            "--suite",
            "integration",
            "--cleanup",
            env=self.integration_env(FAKE_TEST_STATUS="23", FAKE_DOWN_STATUS="42"),
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        down = next(call for call in self.calls() if "down" in call["args"])
        self.assertNotIn("-v", down["args"])

    def test_all_runs_three_suites_and_reports_each(self):
        result, reports = self.run_script(env=self.integration_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            {p.parent.name for p in reports.glob("*/*/summary.json")},
            {"contract", "acl", "integration"},
        )
        self.assertEqual(sum(call["tool"] == "uv" for call in self.calls()), 2)
        acl = next(call for call in self.calls() if call["tool"] == "uv")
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
