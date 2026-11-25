"""Host control for TEST-01. Only the runner's exclusive Compose project is accepted."""
# ruff: noqa: INP001, FBT003

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import time
from pathlib import Path

import pytest
from support.ocr_e2e_harness import ROOT_DIR
from support.ocr_e2e_harness import SUPPORT
from support.ocr_e2e_harness import compose_run
from support.ocr_e2e_harness import json_rows
from support.ocr_e2e_harness import require
from support.ocr_e2e_harness import result_fields
from support.ocr_e2e_harness import worker_source
from support.search_e2e_plan import CASES

MODULES = (
    "ocr_e2e_worker",
    "ocr_e2e_real_worker",
    "search_e2e_common",
    "search_e2e_ingestion",
    "search_e2e_lifecycle",
    "search_e2e_resilience",
)


def source_for(case, *, action=None):
    # Reuse the OCR runtime and the existing IAM helper loader verbatim.
    source = worker_source(None, "scenario_main")
    source = source.removesuffix("runtime.execute(scenario_main)\n")
    for name in MODULES:
        contents = (SUPPORT / f"{name}.py").read_text(encoding="utf-8")
        source += (
            f"module = types.ModuleType({name!r})\n"
            "sys.modules[module.__name__] = module\n"
            f"exec({contents!r}, module.__dict__)\n"
        )
    entry = action or case
    preparation = (
        "before_probe=common.activate_external" if entry == "activate_external" else ""
    )
    source += (
        "def scenario_main():\n"
        "    runtime.bootstrap()\n"
        "    runtime.services_available()\n"
        "    from django.conf import settings\n"
        "    import os\n"
        "    runtime.check(settings.SEARCH_MODE == os.environ['SEARCH_E2E_MODE'], 'SEARCH_MODE_MISMATCH')\n"
        "    import search_e2e_common as common\n"
        "    common.validate_ocr_engine()\n"
        "    import search_e2e_ingestion as ingestion\n"
        "    import search_e2e_lifecycle as lifecycle\n"
        "    import search_e2e_resilience as resilience\n"
        f"    with common.clients({preparation}) as (client, user):\n"
        f"        function = next(getattr(module, {entry!r}) for module in (ingestion, lifecycle, resilience) if hasattr(module, {entry!r}))\n"
        "        fields = function(client, user) or {}\n"
        "        common.finish(**fields)\n"
        "runtime.execute(scenario_main)\n"
    )
    return source


def wait_service(compose, service, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = json_rows(
            compose_run(compose, ["ps", "--format", "json", service]).stdout,
        )
        if any(
            row.get("Service") == service and row.get("Health") == "healthy"
            for row in rows
        ):
            return
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    require(False, "SERVICE_RESTART_READINESS_TIMEOUT")


def wait_paperless(compose, timeout):
    deadline = time.monotonic() + timeout
    probe = (
        "import sys; sys.path.insert(0, '/usr/src/paperless/src'); "
        "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'paperless.settings'); "
        "import django; django.setup(); "
        "from paperless.celery import app; "
        "assert app.control.ping(timeout=2); "
        "import urllib.request; "
        "r=urllib.request.urlopen('http://127.0.0.1:8000/api/documents/', timeout=2)"
    )
    # An anonymous 401/403 proves Web/API readiness; require the worker too.
    probe = probe.replace(
        "r=urllib.request.urlopen('http://127.0.0.1:8000/api/documents/', timeout=2)",
        "exec(\"try:\\n urllib.request.urlopen('http://127.0.0.1:8000/api/documents/', timeout=2)\\nexcept urllib.error.HTTPError as e:\\n assert e.code in (401,403)\")",
    )
    command, environment = compose
    while time.monotonic() < deadline:
        try:
            result = subprocess.run(
                [
                    *command,
                    "exec",
                    "-T",
                    "paperless",
                    "timeout",
                    "10",
                    "python3",
                    "-c",
                    probe,
                ],
                env=environment,
                cwd=ROOT_DIR,
                capture_output=True,
                timeout=15,
                check=False,
            )
            if result.returncode == 0:
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    require(False, "PAPERLESS_OR_WORKER_READINESS_TIMEOUT")


@pytest.fixture(scope="session")
def search_compose():
    project = os.environ.get("SEARCH_E2E_PROJECT", "")
    require(re.fullmatch(r"test01-[a-f0-9]{16}", project), "USE_SEARCH_E2E_RUNNER")
    require(os.environ.get("SEARCH_E2E_MODE") in CASES, "SEARCH_E2E_MODE_REQUIRED")
    try:
        command = json.loads(os.environ.get("SEARCH_E2E_COMPOSE", "null"))
    except ValueError:
        require(False, "INVALID_RUNNER_COMPOSE")
    require(
        isinstance(command, list) and command[:2] == ["docker", "compose"],
        "RUNNER_COMPOSE_REQUIRED",
    )
    require(command[command.index("-p") + 1] == project, "PROJECT_MISMATCH")
    files = [command[i + 1] for i, arg in enumerate(command) if arg == "-f"]
    require(
        len(files) == 3 and all(Path(path).is_file() for path in files),
        "RUNNER_COMPOSE_FILES_REQUIRED",
    )
    require(
        Path(files[0]).name == "docker-compose.ocr-poc-integration.yml"
        and Path(files[1]).name == "docker-compose.search-integration.yml",
        "INFRA01_COMPOSE_REQUIRED",
    )
    compose = (command, os.environ.copy())
    containers = json_rows(compose_run(compose, ["ps", "--format", "json"]).stdout)
    require(
        containers and all(item.get("Project") == project for item in containers),
        "PROJECT_OWNERSHIP_MISMATCH",
    )
    ids = compose_run(compose, ["ps", "-q"]).stdout.split()
    inspect = json.loads(
        compose_run((["docker"], compose[1]), ["inspect", *ids]).stdout,
    )
    volumes = set()
    for container in inspect:
        require(
            container["Config"]["Labels"].get("com.docker.compose.project") == project,
            "CONTAINER_OWNERSHIP_MISMATCH",
        )
        for mount in container.get("Mounts", []):
            if mount["Type"] == "volume":
                require(
                    mount["Name"].startswith(project + "-"),
                    "SHARED_VOLUME_REFUSED",
                )
                volumes.add(mount["Name"])
    require(volumes, "ISOLATED_VOLUMES_REQUIRED")
    inspection = json.loads(
        compose_run(
            (["docker"], compose[1]),
            ["volume", "inspect", *sorted(volumes)],
        ).stdout,
    )
    require(
        all(
            volume.get("Labels", {}).get("com.docker.compose.project") == project
            for volume in inspection
        ),
        "VOLUME_OWNERSHIP_MISMATCH",
    )
    timeout = float(os.environ["SEARCH_E2E_TIMEOUT"])
    require(math.isfinite(timeout) and timeout > 0, "INVALID_TIMEOUT")
    wait_paperless(compose, timeout)
    return compose


def run_case(compose, case, authentication, *, action=None, values=None):
    timeout = float(os.environ["SEARCH_E2E_TIMEOUT"])
    environment = {
        "SEARCH_E2E_PROJECT": os.environ["SEARCH_E2E_PROJECT"],
        "SEARCH_E2E_MODE": os.environ["SEARCH_E2E_MODE"],
        "SEARCH_E2E_CASE": case,
        "SEARCH_E2E_OCR_KIND": os.environ["SEARCH_E2E_OCR_KIND"],
        "SEARCH_E2E_TIMEOUT": str(timeout),
        "OCR_E2E_TIMEOUT_SECONDS": str(timeout),
        "OCR_E2E_USERNAME": authentication["username"],
        "OCR_E2E_PASSWORD": authentication["password"],
        "E2E_CONTROL_TOKEN": os.environ["E2E_CONTROL_TOKEN"],
        **(values or {}),
    }
    arguments = ["exec", "-T", "--user", "paperless"]
    for key in environment:
        arguments += ["-e", key]
    arguments += [
        "paperless",
        "timeout",
        "--signal=TERM",
        "--kill-after=10s",
        str(timeout + 15),
        "python3",
        "-",
    ]
    result = compose_run(
        compose,
        arguments,
        timeout=timeout + 90,
        env=environment,
        source=source_for(case, action=action),
    )
    return result_fields(result.stdout)
