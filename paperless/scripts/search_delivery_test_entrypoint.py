"""Run process tests and publish only content-free JUnit outcomes."""

# ruff: noqa: INP001, T201
import contextlib
import json
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from pathlib import PureWindowsPath

import pytest


class SafeFailureLocations:
    def __init__(self):
        self.locations = {}
        self.categories = {}
        self.frames = {}

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        result = yield
        report = result.get_result()
        if report.failed and call.excinfo:
            self.categories[report.nodeid] = type(call.excinfo.value).__name__
            self.locations[report.nodeid] = [
                entry.lineno + 1
                for entry in call.excinfo.traceback
                if Path(str(entry.path)).name.startswith("test_")
            ]

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.frames[report.nodeid] = [
                {
                    "file": PureWindowsPath(Path(entry.reprfileloc.path).name).name,
                    "line": entry.reprfileloc.lineno,
                }
                for entry in getattr(
                    getattr(report.longrepr, "reprtraceback", None), "reprentries", [],
                )
                if getattr(entry, "reprfileloc", None)
            ][-4:]
            crash = getattr(report.longrepr, "reprcrash", None)
            line = getattr(crash, "lineno", None)
            if isinstance(line, int):
                print("SAFE_TEST_FAILURE_LINE=" + str(line))
            print(
                "SAFE_TEST_STACK_LINES="
                + json.dumps(self.locations.get(report.nodeid, [])),
            )


def main():
    args = [arg for arg in sys.argv[1:] if not arg.startswith("--junitxml=")]
    if os.environ.get("SEARCH_INGESTION_REGRESSIONS") == "1":
        args = [
            "-o",
            "addopts=",
            "-q",
            "--randomly-seed=0",
            "src/documents/tests/test_tasks.py::TestUpdateContent",
            "src/documents/tests/test_tasks.py::TestUpdateContentRemoteOCR",
            "src/documents/tests/test_consumer.py::TestConsumerRemoteOCR",
            "src/documents/tests/test_consumer.py::TestConsumerACL",
            "src/documents/tests/test_consumer.py::TestConsumer::test_consume_version_creates_new_version",
            "src/documents/tests/test_consumer.py::TestConsumer::test_external_search_sync_consumed_version_uses_root",
        ]
    if os.environ.get("SEARCH_FILESYSTEM_REGRESSIONS") == "1":
        # These inherited TestCase suites assume SQLite's rollback of generated
        # IDs (several assert literal 0000001.pdf). Delivery tests above retain
        # PostgreSQL; run this compatibility suite with its original database.
        os.environ["PAPERLESS_DBENGINE"] = "sqlite"
        os.environ["DJANGO_SETTINGS_MODULE"] = "paperless.settings"
        os.environ["PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED"] = "false"
        # Legacy assertLogs checks exact warning messages. Their output stays
        # private in this wrapper and is never included in exported CI results.
        os.environ["PAPERLESS_SAFE_LOGS_ONLY"] = "false"
        args = [
            "-o",
            "addopts=",
            "-q",
            "--randomly-seed=0",
            "src/documents/tests/test_file_handling.py",
            "src/documents/tests/test_admin.py",
            "src/documents/tests/test_ingestion_consistency.py",
            "src/documents/tests/test_api_documents.py::TestDocumentApi::test_create_note",
            "src/documents/tests/test_api_documents.py::TestDocumentApi::test_delete_note",
            "src/documents/tests/test_api_documents.py::TestDocumentApi::test_document_history_logs_version_deletion",
            "src/documents/tests/test_bulk_edit.py::TestBulkEdit::test_delete",
        ]
    with tempfile.TemporaryDirectory(prefix="search-test-results-") as directory:
        raw = Path(directory) / "raw.xml"
        plugin = SafeFailureLocations()
        with (
            (Path(directory) / "output.private").open(
                "w",
                encoding="utf-8",
            ) as captured,
            contextlib.redirect_stdout(captured),
            contextlib.redirect_stderr(captured),
        ):
            unprivileged = os.environ.get("SEARCH_FILESYSTEM_REGRESSIONS") == "1" and os.geteuid() == 0
            if unprivileged:
                import pwd

                account = pwd.getpwnam("paperless")
                os.chown(directory, account.pw_uid, account.pw_gid)
                os.setegid(account.pw_gid)
                os.seteuid(account.pw_uid)
            try:
                result = pytest.main(
                    [
                        *args,
                        "--junitxml=" + str(raw),
                        "--basetemp=" + str(Path(directory) / "pytest"),
                        "--show-capture=no",
                        "--tb=short",
                        "--disable-warnings",
                        "-p", "no:cacheprovider",
                    ],
                    plugins=[plugin],
                )
            finally:
                if unprivileged:
                    # Only the parent runner writes the sanitized host report.
                    os.seteuid(0)
                    os.setegid(0)
        print("SAFE_TEST_RESULT=" + str(int(result)))
        for lines in plugin.locations.values():
            print("SAFE_TEST_STACK_LINES=" + json.dumps(lines))
        for category in plugin.categories.values():
            if re.fullmatch(r"[A-Za-z0-9_]{1,80}", category):
                print("SAFE_TEST_ERROR_CATEGORY=" + category)
        for frames in plugin.frames.values():
            print("SAFE_TEST_FAILURE_FRAMES=" + json.dumps(frames))
        root = ET.Element("testsuite")
        if raw.exists():
            for index, case in enumerate(ET.parse(raw).getroot().iter("testcase")):
                match = re.match(r"test_[A-Za-z0-9_]+", case.get("name", ""))
                safe = ET.SubElement(
                    root,
                    "testcase",
                    name=(match[0] if match else "case") + "_" + str(index),
                    time=case.get("time", "0"),
                )
                for category in ("failure", "error", "skipped"):
                    if case.find(category) is not None:
                        ET.SubElement(
                            safe,
                            category,
                            message="Details withheld to protect document and credential data",
                        )
        destination = Path("/reports/junit.xml")
        destination.parent.mkdir(parents=True, exist_ok=True)
        ET.ElementTree(root).write(destination, encoding="utf-8", xml_declaration=True)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
