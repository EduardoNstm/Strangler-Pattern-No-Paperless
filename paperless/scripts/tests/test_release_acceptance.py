"""Release provenance and dependency selection cannot silently accept placeholders."""

# ruff: noqa: INP001

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_acceptance as release
from source_fingerprint import fingerprint


class ReleaseAcceptanceTests(unittest.TestCase):
    def test_fingerprint_changes_with_uncommitted_source_but_never_env_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            (root / "application.py").write_text("version = 1\n", encoding="utf-8")
            (root / ".env").write_text("TOKEN=private-one\n", encoding="utf-8")
            first = fingerprint(root)
            (root / "static").mkdir()
            (root / "static/collected.js").write_text("generated bundle", encoding="utf-8")
            self.assertEqual(first, fingerprint(root))
            (root / ".env").write_text("TOKEN=private-two\n", encoding="utf-8")
            self.assertEqual(first, fingerprint(root))
            (root / "application.py").write_text("version = 2\n", encoding="utf-8")
            self.assertNotEqual(first, fingerprint(root))

    def test_dependencies_require_fixed_revision_and_same_ci_host(self):
        for url, revision in [
            ("https://git.example/ocr.git", "develop"),
            ("https://token:secret@git.example/ocr.git", "a" * 40),
            ("https://another.example/ocr.git", "a" * 40),
        ]:
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "OCR_CI_REPOSITORY_URL": url,
                        "OCR_CI_REVISION": revision,
                        "CI_SERVER_URL": "https://git.example",
                    },
                    clear=True,
                ),
                mock.patch.object(release, "execute") as execute,
            ):
                with self.assertRaises(RuntimeError):
                    release.dependency("ocr", Path("unused"))
                execute.assert_not_called()

    def test_missing_dependency_fails_and_writes_an_actionable_nonsecret_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                mock.patch.object(release, "ROOT", root),
                mock.patch.dict(
                    os.environ,
                    {},
                    clear=True,
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    release.main(["--reports-dir", str(root / "reports")]), 1,
                )
            report = json.loads(
                next((root / "reports").glob("run-*/summary.json")).read_text(),
            )
            self.assertEqual(report["failure"], "PINNED_DEPENDENCY_REQUIRED_OCR")
            self.assertEqual(report["passed"], [])
