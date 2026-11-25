"""Run Paperless SEARCH tests with disposable settings and public CI reports."""
# ruff: noqa: INP001, T201

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = (
    "test_remote.py",
    "test_remote_sync.py",
    "test_remote_lifecycle.py",
    "test_remote_reconciliation.py",
    "test_remote_authorization.py",
    "test_remote_documents.py",
    "test_remote_consumers.py",
    "test_routing.py",
    "test_search_infrastructure.py",
)


def test_targets() -> list[str]:
    directory = ROOT / "src/documents/tests/search"
    if any(not (directory / name).is_file() for name in REQUIRED):
        raise RuntimeError("A required SEARCH test module is missing.")
    api = sorted((ROOT / "src/documents/tests").glob("test_api_search*.py"))
    if not api:
        raise RuntimeError("Legacy search API regression tests are missing.")
    # Collect the whole directory, including future SEARCH and legacy regressions.
    return [
        str(directory),
        *(str(path) for path in api),
        str(ROOT / "src/documents/tests/test_api_status.py"),
        str(ROOT / "src/documents/tests/test_ocr_quality.py"),
        str(ROOT / "src/documents/tests/test_ocr_integration.py"),
        str(ROOT / "src/paperless/tests/test_integration_telemetry.py"),
    ]


def isolated_environment(work: Path, host: str, port: int) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PAPERLESS_", "CELERY_", "DJANGO_", "PYTEST_", "PG"))
        and key
        not in {
            "PYTHONPATH",
            "PYTHONHOME",
            "DATABASE_URL",
            "PNGX_CONTAINERIZED",
            "KUBERNETES_SERVICE_HOST",
        }
    }
    config = work / "empty.conf"
    config.touch()
    environment.update(
        PAPERLESS_CONFIGURATION_PATH=str(config),
        PAPERLESS_SECRET_KEY="search-ci-only-do-not-use-in-production",
        PAPERLESS_DBENGINE="postgresql",
        PAPERLESS_DBHOST=host,
        PAPERLESS_DBPORT=str(port),
        PAPERLESS_DBNAME="paperless_search_ci",
        PAPERLESS_DBUSER="paperless_search_ci",
        PAPERLESS_DBPASS="search-ci-only",
        PAPERLESS_DB_OPTIONS='{"sslmode":"disable","connect_timeout":10}',
        PAPERLESS_DISABLE_DBHANDLER="true",
        PAPERLESS_CACHE_BACKEND="django.core.cache.backends.locmem.LocMemCache",
        PAPERLESS_CHANNELS_BACKEND="channels.layers.InMemoryChannelLayer",
        PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED="false",
        PAPERLESS_SEARCH_EXTERNAL_QUERY_ENABLED="false",
        PAPERLESS_SEARCH_LEGACY_INDEX_WRITES_ENABLED="true",
        PAPERLESS_SEARCH_SERVICE_URL="https://search.invalid/",
        PAPERLESS_SEARCH_SERVICE_TOKEN="search-ci-dummy-token",
        PAPERLESS_SEARCH_SERVICE_TIMEOUT="2",
        PAPERLESS_SEARCH_SERVICE_CONNECT_TIMEOUT="1",
        PAPERLESS_TOKEN_THROTTLE_RATE="1000/min",
        PAPERLESS_MATCH_REGEX_TIMEOUT_SECONDS="5",
        DJANGO_SETTINGS_MODULE="paperless_testing.search_settings",
        SEARCH_TEST_RUN_ID=uuid.uuid4().hex,
        PYTHONPATH=str(ROOT / "src"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        UV_NO_PROGRESS="1",
    )
    for name, child in (
        ("PAPERLESS_DATA_DIR", "data"),
        ("PAPERLESS_MEDIA_ROOT", "media"),
        ("PAPERLESS_CONSUMPTION_DIR", "consume"),
        ("PAPERLESS_SCRATCH_DIR", "scratch"),
        ("PAPERLESS_LOGGING_DIR", "log"),
        ("PAPERLESS_STATICDIR", "static"),
    ):
        directory = work / child
        directory.mkdir()
        environment[name] = str(directory)
    return environment


def public_junit(raw: Path, output: Path, phase: str, status: int) -> dict[str, int]:
    if raw.is_file():
        tree = ET.parse(raw)
        root = tree.getroot()
        for case in root.iter("testcase"):
            name = case.get("name", "")
            if "[" in name:
                base, parameters = name.split("[", 1)
                digest = hashlib.sha256(parameters.encode()).hexdigest()[:12]
                case.set("name", f"{base}[{digest}]")
        # Do not publish document contents, request bodies, logs or credentials,
        # including those interpolated into assertion messages and parameter IDs.
        for parent in root.iter():
            for child in list(parent):
                if child.tag in {"system-out", "system-err", "properties"}:
                    parent.remove(child)
                elif child.tag in {"failure", "error", "skipped"}:
                    child.attrib.clear()
                    child.set("message", f"SEARCH {child.tag}; see job log.")
                    child.text = "Details are available in the job log."
    else:
        root = ET.Element("testsuites")
        suite = ET.SubElement(
            root,
            "testsuite",
            name="search.infrastructure",
            tests="1",
            failures="1",
        )
        case = ET.SubElement(suite, "testcase", classname="search.ci", name=phase)
        ET.SubElement(case, "failure", message=f"SEARCH {phase} failed ({status}).")
        tree = ET.ElementTree(root)
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for case in root.iter("testcase"):
        counts["tests"] += 1
        for outcome in ("failures", "errors", "skipped"):
            tag = {"failures": "failure", "errors": "error", "skipped": "skipped"}[
                outcome
            ]
            counts[outcome] += case.find(tag) is not None
    tree.write(output, encoding="utf-8", xml_declaration=True)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db-host",
        choices=("127.0.0.1", "localhost", "search-test-db"),
        default="127.0.0.1",
    )
    parser.add_argument("--db-port", type=int, default=55432)
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=ROOT / "tmp/test-results/search",
    )
    parser.add_argument("--seed", type=int, default=0, help="pytest-randomly seed")
    parser.add_argument(
        "--python",
        type=Path,
        help="Use an already provisioned interpreter instead of uv --frozen",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.db_port <= 65535:
        parser.error("--db-port must be between 1 and 65535")
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    reports = Path(tempfile.mkdtemp(prefix="run-", dir=args.reports_dir.resolve()))
    started = time.monotonic()
    status = 2
    phase = "prerequisites"
    targets: list[str] = []
    with tempfile.TemporaryDirectory(prefix="paperless-search-") as directory:
        work = Path(directory)
        raw = work / "junit.xml"
        try:
            targets = test_targets()
            environment = isolated_environment(work, args.db_host, args.db_port)
            if args.python:
                command = [str(args.python.resolve())]
            else:
                if not shutil.which("uv"):
                    raise RuntimeError(
                        "uv >= 0.9 is required; see scripts/test-search-integration.md.",
                    )
                command = [
                    "uv",
                    "run",
                    "--frozen",
                    "--project",
                    str(ROOT),
                    "--no-default-groups",
                    "--group",
                    "testing",
                    "--extra",
                    "postgres",
                    "python",
                ]
            prerequisite = (
                "import sys; assert sys.version_info >= (3, 11); "
                "import django, pytest, pytest_django, pytest_httpx, pytest_randomly, psycopg"
            )
            result = subprocess.run(
                [*command, "-c", prerequisite],
                env=environment,
                cwd=ROOT,
                check=False,
                timeout=900,
            )
            status = result.returncode
            if status == 0:
                phase = "migrations"
                result = subprocess.run(
                    [
                        *command,
                        str(ROOT / "src/manage.py"),
                        "makemigrations",
                        "--check",
                        "--dry-run",
                        "--noinput",
                    ],
                    env=environment,
                    cwd=ROOT,
                    check=False,
                    timeout=180,
                )
                status = result.returncode
            if status == 0:
                phase = "tests"
                result = subprocess.run(
                    [
                        *command,
                        "-m",
                        "pytest",
                        "-c",
                        str(ROOT / "pyproject.toml"),
                        "-o",
                        "addopts=",
                        "-o",
                        "junit_family=xunit2",
                        "-o",
                        "junit_logging=no",
                        "-o",
                        "junit_log_passing_tests=false",
                        "-o",
                        f"cache_dir={work / 'pytest-cache'}",
                        "-p",
                        "paperless_testing.search_plugin",
                        f"--randomly-seed={args.seed}",
                        f"--junitxml={raw}",
                        "--basetemp",
                        str(work / "pytest"),
                        "--tb=short",
                        "--color=no",
                        *targets,
                    ],
                    env=environment,
                    cwd=ROOT,
                    check=False,
                    timeout=1800,
                )
                status = result.returncode
                if status == 0 and not raw.is_file():
                    status = 2
        except RuntimeError as error:
            print(f"[FAIL] {error}", file=sys.stderr)
            status = 2
        except (OSError, subprocess.TimeoutExpired):
            print(
                f"[FAIL] SEARCH {phase}: runtime unavailable or timeout.",
                file=sys.stderr,
            )
            status = 2
        except KeyboardInterrupt:
            status = 130
        counts = public_junit(raw, reports / "junit.xml", phase, status)
        summary = {
            "phase": phase,
            "exit_code": status,
            "seed": args.seed,
            "duration_seconds": round(time.monotonic() - started, 3),
            "database": "postgresql",
            "celery": "memory (non-eager)",
            "targets": [str(Path(path).relative_to(ROOT)) for path in targets],
            **counts,
        }
        (reports / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n",
            encoding="utf-8",
        )
    print(
        f"[{'PASS' if status == 0 else 'FAIL'}] SEARCH {phase}; reports: {reports}",
        flush=True,
    )
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    raise SystemExit(main())
