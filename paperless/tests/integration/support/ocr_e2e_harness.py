# ruff: noqa: INP001, FBT003, T201
"""Host infrastructure for the explicit OCR integration scenarios."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import uuid
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[3]
COMPOSE_FILE = ROOT_DIR / "docker/compose/docker-compose.ocr-poc-integration.yml"
COMPOSE_PROJECT = os.environ.get(
    "PAPERLESS_OCR_POC_PROJECT_NAME",
    "paperless-ocr-poc-integration",
)
SUPPORT = Path(__file__).resolve().parent


def require(condition: object, code: str, **context: object) -> None:
    if not condition:
        fields = {
            "stage": "host",
            "task_id": None,
            "document_id": None,
            "operation_id": None,
            "code": code,
            **context,
        }
        pytest.fail(json.dumps(fields, ensure_ascii=True), pytrace=False)


def compose_run(
    compose,
    arguments,
    *,
    timeout=15,
    env=None,
    source=None,
    failure_code="COMPOSE_COMMAND_FAILED",
):
    command, environment = compose
    try:
        result = subprocess.run(
            [*command, *arguments],
            cwd=ROOT_DIR,
            env={**environment, **(env or {})},
            input=source,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        require(False, "COMPOSE_TIMEOUTEXPIRED", **diagnostic_context(exc.stdout))
    except OSError as exc:
        require(False, f"COMPOSE_{type(exc).__name__.upper()}")
    if result.returncode:
        for line in result.stdout.splitlines():
            if line.startswith("E2E_FAILURE="):
                failure = json.loads(line.removeprefix("E2E_FAILURE="))
                require(False, failure.pop("code"), **failure)
        require(False, failure_code, **diagnostic_context(result.stdout))
    return result


def diagnostic_context(output):
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    context = {}
    for line in (output or "").splitlines():
        if line.startswith(("E2E_CONTEXT=", "E2E_RESULT=")):
            try:
                fields = json.loads(line.split("=", 1)[1])
            except ValueError:
                continue
            context.update(
                {
                    key: fields.get(key)
                    for key in ("stage", "task_id", "document_id", "operation_id")
                },
            )
    return context


@pytest.fixture(scope="session")
def integration_compose():
    require(COMPOSE_FILE.is_file(), "COMPOSE_FILE_MISSING")
    repo = Path(os.environ.get("OCR_REPO", "__missing__")).expanduser().resolve()
    require(repo.is_dir() and repo != ROOT_DIR, "OCR_REPO_REQUIRED")
    require(
        re.fullmatch(r"[a-z0-9][a-z0-9_-]*", COMPOSE_PROJECT),
        "INVALID_TEST_PROJECT",
    )
    env = os.environ.copy()
    # Interpolation only: exec/ps/logs never change container configuration.
    for name in (
        "PAPERLESS_OCR_POC_DB_PASSWORD",
        "PAPERLESS_OCR_POC_SECRET_KEY",
        "OCR_MOCK_DEV_TOKEN",
    ):
        env.setdefault(name, "compose-cli-interpolation-only")
    compose_run(
        (["docker"], env),
        ["version", "--format", "{{.Server.Version}}"],
        failure_code="DOCKER_DAEMON_UNAVAILABLE",
    )
    compose = (
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--project-name",
            COMPOSE_PROJECT,
            "-f",
            str(COMPOSE_FILE),
        ],
        env,
    )
    override = env.get("OCR_E2E_COMPOSE_OVERRIDE")
    if override:
        require(Path(override).is_file(), "COMPOSE_OVERRIDE_MISSING")
        compose[0].extend(["-f", override])
    state = compose_run(compose, ["ps", "--services", "--filter", "status=running"])
    require(
        {"paperless", "db", "broker", "ocr-mock"} <= set(state.stdout.splitlines()),
        "SERVICES_UNAVAILABLE",
    )
    ids = compose_run(compose, ["ps", "-q", "paperless", "db"]).stdout.split()
    require(len(ids) == 2, "TEST_CONTAINERS_MISSING")
    # Inspect only selected project containers, never list or alter personal resources.
    inspection = compose_run(compose, ["ps", "--format", "json"])
    containers = json_rows(inspection.stdout)
    require(len(containers) >= 4, "TEST_PROJECT_UNVERIFIED")
    require(
        all(item.get("Project") == COMPOSE_PROJECT for item in containers),
        "PROJECT_MISMATCH",
    )
    # Verify the actual volume namespace/ownership, not just interpolation values.
    result = compose_run((["docker"], env), ["inspect", *ids])
    namespace = env.get(
        "PAPERLESS_OCR_POC_VOLUME_NAMESPACE",
        "paperless-ocr-poc-integration-v2",
    )
    mounted_volumes = set()
    for container in json.loads(result.stdout):
        labels = container.get("Config", {}).get("Labels", {})
        require(
            labels.get("com.docker.compose.project") == COMPOSE_PROJECT,
            "PROJECT_MISMATCH",
        )
        config_files = labels.get(
            "com.docker.compose.project.config_files",
            "",
        ).replace("\\", "/")
        require(COMPOSE_FILE.name in config_files, "TEST_COMPOSE_UNVERIFIED")
        volumes = [
            mount["Name"]
            for mount in container.get("Mounts", [])
            if mount.get("Type") == "volume"
        ]
        require(
            volumes and all(name.startswith(namespace + "-") for name in volumes),
            "TEST_NAMESPACE_MISMATCH",
        )
        mounted_volumes.update(volumes)
    ownership = compose_run(
        (["docker"], env),
        ["volume", "inspect", *sorted(mounted_volumes)],
    )
    require(
        all(
            volume.get("Labels", {}).get("com.docker.compose.project")
            == COMPOSE_PROJECT
            for volume in json.loads(ownership.stdout)
        ),
        "TEST_VOLUME_OWNERSHIP_MISMATCH",
    )
    return compose


def json_rows(output):
    """Compose versions emit either a JSON array or newline-delimited objects."""
    if output.lstrip().startswith("["):
        return json.loads(output)
    return [json.loads(line) for line in output.splitlines() if line.strip()]


@pytest.fixture(scope="session")
def e2e_timeout_seconds():
    timeout = float(os.environ.get("OCR_E2E_TIMEOUT_SECONDS", "360"))
    assert math.isfinite(timeout) and timeout > 0, (
        "OCR_E2E_TIMEOUT_SECONDS deve ser finito e positivo"
    )
    return timeout


@pytest.fixture
def e2e_authentication():
    return {
        "username": f"ocr-e2e-{uuid.uuid4().hex}",
        "password": uuid.uuid4().hex + uuid.uuid4().hex,
    }


def worker_source(worker, entrypoint):
    runtime = (SUPPORT / "ocr_e2e_runtime.py").read_text(encoding="utf-8")
    scenario = (SUPPORT / worker).read_text(encoding="utf-8") if worker else ""
    # Runtime images omit test packages. Ship the existing permission helper,
    # without installing factory-boy or duplicating guardian/authentication code.
    permissions = (ROOT_DIR / "src/paperless_testing/permissions.py").read_text(
        encoding="utf-8",
    )
    dependencies = ""
    if worker == "ocr_e2e_permissions_worker.py":
        real_worker = (SUPPORT / "ocr_e2e_real_worker.py").read_text(encoding="utf-8")
        dependencies = (
            "real = types.ModuleType('ocr_e2e_real_worker')\n"
            "sys.modules[real.__name__] = real\n"
            f"exec({real_worker!r}, real.__dict__)\n"
        )
    return (
        "import sys, types\n"
        "testing = types.ModuleType('paperless_testing')\n"
        "testing.__path__ = []\n"
        "sys.modules[testing.__name__] = testing\n"
        "permissions = types.ModuleType('paperless_testing.permissions')\n"
        "sys.modules[permissions.__name__] = permissions\n"
        f"permissions._source = {permissions!r}\n"
        "runtime = types.ModuleType('ocr_e2e_runtime')\n"
        "sys.modules[runtime.__name__] = runtime\n"
        f"exec({runtime!r}, runtime.__dict__)\n"
        + dependencies
        + f"exec({scenario!r}, globals())\n"
        f"runtime.execute({entrypoint})\n"
    )


def run_worker(compose, worker, timeout, values, *, entrypoint="main"):
    margin = float(os.environ.get("OCR_E2E_PROCESS_MARGIN_SECONDS", "90"))
    require(
        math.isfinite(margin) and margin >= 30,
        "PROCESS_MARGIN_MUST_BE_AT_LEAST_30_SECONDS",
    )
    values = {**values, "OCR_E2E_TIMEOUT_SECONDS": str(timeout)}
    arguments = ["exec", "-T", "--user", "paperless"]
    for name in values:
        arguments += ["-e", name]
    # The deadline lives inside the container too. Killing the Docker client alone
    # would leave its remote exec alive. TERM runs finally; KILL bounds stuck I/O.
    arguments += [
        "paperless",
        "timeout",
        "--signal=TERM",
        "--kill-after=10s",
        str(timeout + 15),
        "python3",
        "-",
    ]
    failure = None
    context = {}
    try:
        result = compose_run(
            compose,
            arguments,
            timeout=timeout + margin,
            env=values,
            source=worker_source(worker, entrypoint),
        )
        context = result_fields(result.stdout)
        return context
    except BaseException as exc:
        failure = exc
        try:
            context = json.loads(str(exc))
        except ValueError:
            pass
        raise
    finally:
        if "OCR_E2E_USERNAME" in values:
            # Independent recovery also covers a hard timeout before worker finally.
            cleanup = worker_source(None, "runtime.cleanup_identity")
            values["OCR_E2E_TASK_ID"] = context.get("task_id") or ""
            try:
                compose_run(
                    compose,
                    [
                        "exec",
                        "-T",
                        "-e",
                        "OCR_E2E_USERNAME",
                        "-e",
                        "OCR_E2E_TASK_ID",
                        "paperless",
                        "timeout",
                        "--kill-after=3s",
                        "15",
                        "python3",
                        "-",
                    ],
                    env=values,
                    source=cleanup,
                    timeout=20,
                )
            except BaseException:
                if failure is None:
                    raise
                print(
                    "E2E_FAILURE="
                    + json.dumps(
                        {
                            "stage": "cleanup",
                            "task_id": context.get("task_id"),
                            "document_id": context.get("document_id"),
                            "operation_id": context.get("operation_id"),
                            "code": "TEMPORARY_IDENTITY_CLEANUP_FAILED",
                        },
                    ),
                )


def result_fields(output):
    """Only forward allowlisted diagnostics, never stderr or arbitrary logs."""
    fields = {}
    for line in output.splitlines():
        if line.startswith("E2E_RESULT="):
            fields = json.loads(line.removeprefix("E2E_RESULT="))
        elif line.startswith("[PASS] E2E "):
            print(line)
    require(fields, "WORKER_RESULT_MISSING")
    return fields


def events(compose, service):
    output = compose_run(
        compose,
        ["logs", "--no-color", "--since", "10m", service],
    ).stdout
    result = []
    decoder = json.JSONDecoder()
    for line in output.splitlines():
        start = line.find("{")
        if start >= 0:
            try:
                event, _ = decoder.raw_decode(line[start:])
            except ValueError:
                continue
            if isinstance(event, dict):
                result.append(event)
    return result


def correlated_events(compose, result):
    context = {
        key: result.get(key) for key in ("task_id", "document_id", "operation_id")
    }
    acl = [
        event
        for event in events(compose, "paperless")
        if event.get("event") == "ocr_acl_parse"
        and event.get("correlation_id") == result["task_id"]
    ]
    require(
        len(acl) == 1 and acl[0].get("status") == "completed",
        "ACL_COMPLETION_MISSING",
        **context,
    )
    remote = [
        event
        for event in events(compose, "ocr-mock")
        if event.get("correlation_id") == result["task_id"]
    ]
    require(
        any(
            event.get("event") == "http_access"
            and event.get("route") == "/v1/ocr-jobs"
            and event.get("status") == 202
            for event in remote
        ),
        "REMOTE_SUBMISSION_MISSING",
        **context,
    )
    return acl[0], remote
