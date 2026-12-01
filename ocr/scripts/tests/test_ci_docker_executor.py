"""Docker-executor configuration regression tests without a live daemon."""

import importlib.util
import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("runner_editor", ROOT / "scripts/configure_runner_docker.py")
EDITOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EDITOR)
CONFIG = '''concurrent = 4
[[runners]]
name = "docker-runner"
executor = "docker"
token = "synthetic-credential"
[runners.docker]
image = "alpine:latest"
privileged = false
volumes = ["/cache"]
'''


class DockerExecutorTests(unittest.TestCase):
    def test_configuration_preserves_credentials_and_is_idempotent(self):
        result = EDITOR.prepare(CONFIG, "docker-runner")
        runner = tomllib.loads(result)["runners"][0]
        self.assertEqual(runner["token"], "synthetic-credential")
        self.assertFalse(runner["docker"]["privileged"])
        self.assertTrue(runner["custom_build_dir"]["enabled"])
        self.assertEqual(runner["builds_dir"], "/builds")
        self.assertEqual(runner["docker"]["volumes"], [
            "/cache", "/var/run/docker.sock:/var/run/docker.sock", "/builds:/builds"])
        self.assertEqual(EDITOR.prepare(result, "docker-runner"), result)

    def test_other_runner_and_global_configuration_are_preserved(self):
        text = CONFIG + '''
[[runners]]
name = "unrelated"
executor = "shell"
token = "other-synthetic-credential"
'''
        result = tomllib.loads(EDITOR.prepare(text, "docker-runner"))
        original = tomllib.loads(text)
        self.assertEqual(result["concurrent"], original["concurrent"])
        self.assertEqual(result["runners"][1], original["runners"][1])

    def test_conflicting_mount_and_unexpected_runner_are_rejected(self):
        for text, name in (
            (CONFIG.replace('["/cache"]', '["/cache", "other:/builds"]'), "docker-runner"),
            (CONFIG.replace('privileged = false', 'privileged = true'), "docker-runner"),
            (CONFIG, "missing"),
            (CONFIG.replace('volumes = ["/cache"]', 'volumes = [\n"/cache"\n]'), "docker-runner"),
        ):
            with self.subTest(case=name):
                with self.assertRaises(ValueError):
                    EDITOR.prepare(text, name)

    def test_ci_uses_explicit_image_and_concurrent_clone_path(self):
        pipeline = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
        self.assertEqual(pipeline["default"]["image"], {
            "name": (
                "registry.gitlab.com/jala-university1/cohort-3/pt.cssd-365.ga.t2.26.m2/sb/grupo2/"
                "paperless/ci-tools@sha256:fb82a877c4047d699be4fa8d46490f04f38093e5acda6e033b7c8e7da5efbd20"
            ), "entrypoint": [""]})
        self.assertEqual(pipeline["variables"]["GIT_CLONE_PATH"],
                         "$CI_BUILDS_DIR/$CI_CONCURRENT_ID/$CI_PROJECT_PATH")
        self.assertNotIn("OCR_CI_JOB_IMAGE", pipeline["variables"])
        self.assertEqual(pipeline["ocr-contract"]["tags"], ["paperless-runner"])
        self.assertEqual(pipeline["ocr-acl"]["tags"], ["paperless-runner"])


if __name__ == "__main__":
    unittest.main()
