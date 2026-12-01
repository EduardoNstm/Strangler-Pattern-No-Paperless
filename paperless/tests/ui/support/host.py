"""Reuse TEST-01's runtime loader, Compose audits and bounded command execution."""

# ruff: noqa: INP001
from __future__ import annotations

import json
import os
from pathlib import Path

import search_e2e as infrastructure
from support.ocr_e2e_harness import worker_source
from support.search_e2e_harness import MODULES

ROOT = Path(__file__).resolve().parents[3]


def runtime_source(action, values):
    source = worker_source(None, "scenario_main").removesuffix(
        "runtime.execute(scenario_main)\n",
    )
    source += "import json\n"
    for name in (*MODULES, "ui_runtime"):
        path = (
            ROOT / "tests/ui/support/runtime.py"
            if name == "ui_runtime"
            else infrastructure.SUPPORT / f"{name}.py"
        )
        source += (
            f"module = types.ModuleType({name!r})\n"
            "sys.modules[module.__name__] = module\n"
            f"exec({path.read_text(encoding='utf-8')!r}, module.__dict__)\n"
        )
    source += (
        "def scenario_main():\n"
        "    runtime.bootstrap()\n"
        f"    result = ui_runtime.action({action!r}, {values!r})\n"
        "    print('UI_RESULT=' + json.dumps(result), flush=True)\n"
        "runtime.execute(scenario_main)\n"
    )
    # Module loading sets sys.modules but doesn't bind the final module name.
    return source.replace(
        "result = ui_runtime.action",
        "result = sys.modules['ui_runtime'].action",
    )


def invoke(compose, environment, action, values=None):
    keys = [
        key
        for key in environment
        if key.startswith(("SEARCH_UI_", "SEARCH_E2E_", "OCR_E2E_", "E2E_"))
    ]
    command = [*compose, "exec", "-T", "--user", "paperless"]
    for key in keys:
        command += ["-e", key]
    command += [
        "paperless",
        "timeout",
        "--signal=TERM",
        "--kill-after=10s",
        str(float(environment["SEARCH_E2E_TIMEOUT"]) + 15),
        "python3",
        "-",
    ]
    result = infrastructure.run(
        command,
        env=environment,
        timeout=float(environment["SEARCH_E2E_TIMEOUT"]) + 30,
        source=runtime_source(action, values or {}),
    )
    if result.returncode:
        for line in result.stdout.splitlines():
            if line.startswith("E2E_FAILURE="):
                failure = json.loads(line.removeprefix("E2E_FAILURE="))
                raise infrastructure.RunnerError(
                    "UI_FIXTURE_FAILED: " + failure["code"],
                )
        raise infrastructure.RunnerError("UI_FIXTURE_PROCESS_FAILED")
    for line in result.stdout.splitlines():
        if line.startswith("UI_RESULT="):
            return json.loads(line.removeprefix("UI_RESULT="))
    raise infrastructure.RunnerError("UI_FIXTURE_RESULT_MISSING")


def from_environment():
    project = os.environ.get("SEARCH_UI_PROJECT", "")
    if not project.startswith("test03-"):
        raise infrastructure.RunnerError("USE_SEARCH_UI_RUNNER")
    compose = json.loads(os.environ["SEARCH_UI_COMPOSE"])
    if compose[compose.index("-p") + 1] != project:
        raise infrastructure.RunnerError("UI_PROJECT_MISMATCH")
    config = json.loads(
        infrastructure.checked(
            [*compose, "config", "--format", "json"], env=os.environ,
        ),
    )
    infrastructure.audit_config(config, project)
    infrastructure.verify_volume_ownership(config, project, os.environ)
    identifiers = infrastructure.checked([*compose, "ps", "-q"], env=os.environ).split()
    if not identifiers:
        raise infrastructure.RunnerError("UI_CONTAINERS_MISSING")
    containers = json.loads(
        infrastructure.checked(["docker", "inspect", *identifiers], env=os.environ),
    )
    for container in containers:
        if container["Config"]["Labels"].get("com.docker.compose.project") != project:
            raise infrastructure.RunnerError("UI_CONTAINER_OWNERSHIP_MISMATCH")
        for mount in container.get("Mounts", []):
            if mount["Type"] == "volume" and not mount["Name"].startswith(
                project + "-",
            ):
                raise infrastructure.RunnerError("UI_SHARED_MOUNT_REFUSED")
    return compose
