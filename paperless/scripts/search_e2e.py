"""TEST-01: local images, an exclusive Compose project, real HTTP/Celery, no skips-as-success.

Run with Python >= 3.11 and pytest. No checkout, pull or dependency installation is
performed. The Paperless input image must already contain the OCR ACL/runtime;
the runner layers this checkout's src onto it using an offline Docker build.
"""
# ruff: noqa: INP001, T201

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = ROOT / "tests/integration/support"
sys.path.insert(0, str(SUPPORT))
from search_e2e_plan import CASES  # noqa: E402

BASE = ROOT / "docker/compose/docker-compose.ocr-poc-integration.yml"
SEARCH = ROOT / "docker/compose/docker-compose.search-integration.yml"
ALL_CASES = [name for names in CASES.values() for name in names]
SERVICES = {
    "paperless",
    "broker",
    "db",
    "ocr-mock",
    "search-service",
    "search-backend",
    "search-proxy",
}
PAYLOAD_FIELDS = {
    "source_version",
    "title",
    "content",
    "created_at",
    "modified_at",
    "correspondent_id",
    "document_type_id",
    "tag_ids",
    "owner_id",
}


class RunnerError(Exception):
    def __init__(self, code, status=2):
        self.code, self.status = code, status
        super().__init__(code)


def clean_environment():
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(
            (
                "PAPERLESS_",
                "SEARCH_",
                "OCR_",
                "CELERY_",
                "DJANGO_",
                "PYTEST_",
                "COMPOSE_",
                "PG",
            ),
        )
        and key not in {"PYTHONPATH", "PYTHONHOME", "DATABASE_URL"}
    }


def run(command, *, env, timeout=30, source=None):
    try:
        return subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            input=source,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RunnerError("COMMAND_TIMEOUT") from None
    except OSError:
        raise RunnerError("EXECUTABLE_UNAVAILABLE") from None


def checked(command, *, code="COMMAND_FAILED", **kwargs):
    result = run(command, **kwargs)
    if result.returncode:
        raise RunnerError(code)
    return result.stdout


def contract_blockers(capabilities):
    required = {
        "GET /health/live",
        "GET /health/ready",
        "GET /internal/v1/capabilities",
        "PUT /internal/v1/index/documents/{document_id}",
        "DELETE /internal/v1/index/documents/{document_id}",
        "POST /internal/v1/search",
    }
    missing = sorted(required - set(capabilities.get("operations", [])))
    if missing:
        return ["SEARCH_OPERATIONS_MISSING: " + ", ".join(missing)]
    blockers = []
    fields = set(capabilities.get("upsert_fields", []))
    extra = PAYLOAD_FIELDS - fields
    required_absent = set(capabilities.get("upsert_required", [])) - PAYLOAD_FIELDS
    if required_absent or (extra and capabilities.get("upsert_extra_forbidden")):
        blockers.append(
            "SEARCH_UPSERT_CONTRACT_MISMATCH: missing="
            + ",".join(sorted(required_absent))
            + "; rejected="
            + ",".join(sorted(extra)),
        )
    if set(capabilities.get("delete_parameters", [])) != {"source_version"}:
        blockers.append(
            "SEARCH_DELETE_CONTRACT_MISMATCH: producer requires source_version",
        )
    receipts = set(capabilities.get("receipt_fields", []))
    if receipts != {
        "document_id",
        "source_version",
        "status",
        "payload_checksum",
        "index_generation",
    }:
        blockers.append(
            "SEARCH_RECEIPT_CONTRACT_MISMATCH: producer requires a completed revision, checksum and generation",
        )
    http = capabilities.get("http", {})
    if http.get("startup") in {"failed", "timeout"}:
        blockers.append("SEARCH_HTTP_PROBE_STARTUP_FAILED")
    for operation in ("acl_upsert", "acl_delete"):
        if http.get(operation, {}).get("status") == 422:
            blockers.append("SEARCH_HTTP_" + operation.upper() + "_REJECTED_422")
    if http and http.get("invalid_m2m", {}).get("status") not in {401, 403}:
        blockers.append("SEARCH_M2M_NOT_ENFORCED")
    return blockers


def override_config(project, args, image):
    return {
        "services": {
            "paperless": {
                "image": image,
                "restart": "no",
                "entrypoint": ["/init"],
                "command": [],
                "environment": {
                    "PAPERLESS_CONFIGURATION_PATH": "/dev/null",
                    "PAPERLESS_SEARCH_SERVICE_URL": "http://search-proxy:8000",
                    "PAPERLESS_SEARCH_SERVICE_TIMEOUT": "3",
                    "PAPERLESS_SEARCH_SERVICE_CONNECT_TIMEOUT": "0.5",
                    "PAPERLESS_SEARCH_EXTERNAL_QUERY_ENABLED": "false",
                    "PAPERLESS_SEARCH_SHADOW_SAMPLE_RATE": "1",
                    "PAPERLESS_SEARCH_SHADOW_TIMEOUT": "1",
                    "PAPERLESS_SEARCH_SHADOW_CONNECT_TIMEOUT": "0.5",
                    "PAPERLESS_TASK_WORKERS": "1",
                    "PAPERLESS_WEBSERVER_WORKERS": "1",
                    "PAPERLESS_ENABLE_FLOWER": "false",
                    "PAPERLESS_ADMIN_USER": "",
                    "PAPERLESS_ADMIN_PASSWORD": "",
                },
            },
            "ocr-mock": {"image": args.ocr_image, "pull_policy": "never"},
            "search-service": {
                "pull_policy": "never",
                "restart": "no",
                "depends_on": {"search-backend": {"condition": "service_healthy"}},
                "environment": {
                    "SEARCH_ENVIRONMENT": "test",
                    "SEARCH_OPENSEARCH_URL": "http://search-backend:9200",
                    "SEARCH_OPENSEARCH_INDEX": project,
                    "SEARCH_SERVICE_CREDENTIALS": "${E2E_SERVICE_CREDENTIALS}",
                    "OTEL_SDK_DISABLED": "true",
                },
            },
            "search-backend": {
                "image": args.backend_image,
                "pull_policy": "never",
                "environment": {
                    "discovery.type": "single-node",
                    "DISABLE_SECURITY_PLUGIN": "true",
                    "DISABLE_INSTALL_DEMO_CONFIG": "true",
                    "OPENSEARCH_JAVA_OPTS": "-Xms512m -Xmx512m",
                },
                "volumes": [f"{project}-search:/usr/share/opensearch/data"],
                "networks": ["ocr-poc-integration"],
                "healthcheck": {
                    "test": [
                        "CMD-SHELL",
                        "curl -fsS http://localhost:9200/_cluster/health >/dev/null",
                    ],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 30,
                },
            },
            "search-proxy": {
                # SEARCH's Python runtime has no Paperless VOLUME declarations;
                # using the monolith image here would create anonymous volumes.
                "image": args.search_image,
                "pull_policy": "never",
                "entrypoint": ["python3"],
                "command": ["/e2e/proxy.py"],
                "environment": {"E2E_CONTROL_TOKEN": "${E2E_CONTROL_TOKEN}"},
                "volumes": [
                    {
                        "type": "bind",
                        "source": str(SUPPORT / "search_fault_proxy.py"),
                        "target": "/e2e/proxy.py",
                        "read_only": True,
                    },
                ],
                "networks": ["ocr-poc-integration"],
                "read_only": True,
                "healthcheck": {
                    "test": [
                        "CMD",
                        "python",
                        "-c",
                        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/__ready', timeout=2).close()",
                    ],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 20,
                },
            },
        },
        "volumes": {f"{project}-search": {"name": f"{project}-search"}},
    }


def audit_config(config, project):
    if set(config.get("services", {})) != SERVICES:
        raise RunnerError("UNEXPECTED_COMPOSE_SERVICES")
    for volume in config.get("volumes", {}).values():
        if volume.get("external") or not volume.get("name", "").startswith(
            project + "-",
        ):
            raise RunnerError("SHARED_VOLUME_REFUSED")
    for network in config.get("networks", {}).values():
        if network.get("external") or not network.get("name", "").startswith(
            project + "_",
        ):
            raise RunnerError("SHARED_NETWORK_REFUSED")
    allowed_binds = {
        "search-proxy": (SUPPORT / "search_fault_proxy.py", "/e2e/proxy.py"),
        "search-service": (
            ROOT / "docker/search_bootstrap.py",
            "/operational/search_bootstrap.py",
        ),
    }
    for service, value in config["services"].items():
        for mount in value.get("volumes", []):
            if mount.get("type") == "bind" and not (
                service in allowed_binds
                and mount.get("read_only") is True
                and mount.get("source")
                and Path(mount["source"]).resolve()
                == allowed_binds[service][0].resolve()
                and mount.get("target") == allowed_binds[service][1]
            ):
                raise RunnerError("SHARED_BIND_MOUNT_REFUSED")
        for port in value.get("ports", []):
            if (
                service != "paperless"
                or port.get("host_ip") != "127.0.0.1"
                or str(port.get("published")) != "0"
            ):
                raise RunnerError("NON_ISOLATED_PORT_REFUSED")


def verify_volume_ownership(config, project, environment, *, must_be_new=False):
    names = checked(
        [
            "docker",
            "volume",
            "ls",
            "--filter",
            "name=" + project,
            "--format",
            "{{.Name}}",
        ],
        env=environment,
    ).split()
    expected = {volume["name"] for volume in config["volumes"].values()}
    existing = sorted(expected.intersection(names))
    if must_be_new and existing:
        raise RunnerError("EXISTING_TEST_VOLUME_REFUSED")
    if existing:
        volumes = json.loads(
            checked(["docker", "volume", "inspect", *existing], env=environment),
        )
        if any(
            volume.get("Labels", {}).get("com.docker.compose.project") != project
            for volume in volumes
        ):
            raise RunnerError("VOLUME_OWNERSHIP_MISMATCH")


def poll_ready(probe, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    raise RunnerError("READINESS_TIMEOUT")


def safe_events(output, secrets=()):
    """Keep correlations and outcomes, discarding source bodies and free-form logs."""
    result = []
    for line in output.splitlines():
        start = line.find("{")
        if start < 0:
            continue
        try:
            event = json.loads(line[start:])
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        item = {}
        for key in (
            "event",
            "operation",
            "status",
            "status_code",
            "request_id",
            "correlation_id",
            "document_id",
            "task_id",
            "error_code",
        ):
            value = event.get(key)
            if isinstance(value, str) and any(
                secret and secret in value for secret in secrets
            ):
                continue
            if isinstance(value, int) or (
                isinstance(value, str)
                and re.fullmatch(r"[A-Za-z0-9_./:-]{1,100}", value)
            ):
                item[key] = value
        if item:
            result.append(item)
    return result


def pytest_outcomes(path):
    if not path.is_file():
        raise RunnerError("PYTEST_REPORT_MISSING")
    outcomes = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        name = case.get("name", "").removeprefix("test_search_e2e[").removesuffix("]")
        if name not in ALL_CASES:
            raise RunnerError("UNEXPECTED_TEST_SELECTION")
        if name in outcomes:
            raise RunnerError("DUPLICATE_REQUIRED_TEST")
        state = "passed"
        for tag in ("failure", "error", "skipped"):
            if case.find(tag) is not None:
                state = "blocked" if tag == "skipped" else "failed"
        details = "".join(case.itertext())
        code = re.search(r'"code":\s*"([A-Z][A-Za-z0-9_]{0,79})"', details)
        outcomes[name] = {
            "status": state,
            "duration_seconds": float(case.get("time", "0")),
            "code": code.group(1) if code else None,
        }
    return outcomes


def write_reports(directory, summary, outcomes, blockers):
    cases = []
    if blockers:
        infrastructure_case = (
            "preflight"
            if summary["phase"] == "preflight"
            else "runner_" + summary["phase"]
        )
        cases.append((infrastructure_case, "failed", 0, " | ".join(blockers)))
    for name in ALL_CASES:
        item = outcomes.get(name, {"status": "blocked", "duration_seconds": 0})
        cases.append(
            (
                name,
                item["status"],
                item["duration_seconds"],
                item.get("code")
                or (
                    "PREREQUISITE_UNAVAILABLE"
                    if item["status"] == "blocked"
                    else "SCENARIO_FAILED"
                ),
            ),
        )
    counts = {"tests": len(cases), "passed": 0, "failed": 0, "blocked": 0}
    for _, status, _, _ in cases:
        counts[status] += 1
    root = ET.Element("testsuites")
    suite = ET.SubElement(
        root,
        "testsuite",
        name="search.e2e",
        tests=str(len(cases)),
        failures=str(counts["failed"]),
        skipped=str(counts["blocked"]),
        time=str(summary["duration_seconds"]),
    )
    for name, status, duration, code in cases:
        case = ET.SubElement(
            suite,
            "testcase",
            classname="TEST01",
            name=name,
            time=str(duration),
        )
        if status != "passed":
            ET.SubElement(
                case,
                "skipped" if status == "blocked" else "failure",
                message=code,
            )
    ET.ElementTree(root).write(
        directory / "junit.xml",
        encoding="utf-8",
        xml_declaration=True,
    )
    summary.update(
        counts,
        blockers=blockers,
        scenarios={
            name: outcomes.get(name, {"status": "blocked"}) for name in ALL_CASES
        },
    )
    (directory / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n",
        encoding="utf-8",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--search-image",
        required=True,
        help="Current SEARCH image tagged with a full revision or digest",
    )
    parser.add_argument(
        "--paperless-image",
        required=True,
        help="Local runtime image with OCR ACL; current src is layered onto it",
    )
    parser.add_argument("--ocr-image", required=True)
    parser.add_argument("--ocr-kind", choices=("mock", "real"), default="mock")
    parser.add_argument("--backend-image", default="opensearchproject/opensearch:3.2.0")
    parser.add_argument("--timeout", type=float, default=360)
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=ROOT / "tmp/test-results/search-e2e",
    )
    args = parser.parse_args(argv)
    for reference in (
        args.search_image,
        args.paperless_image,
        args.ocr_image,
        args.backend_image,
    ):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/@:-]{0,254}", reference):
            parser.error(
                "Image references must be local Docker image names, tags or digests",
            )
    if not math.isfinite(args.timeout) or not 10 <= args.timeout <= 1800:
        parser.error("--timeout must be finite and between 10 and 1800 seconds")
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    reports = Path(tempfile.mkdtemp(prefix="run-", dir=args.reports_dir.resolve()))
    project = "test01-" + uuid.uuid4().hex[:16]
    image = project + "-paperless:local"
    base_image = project + "-paperless-base:local"
    base_tagged = False
    started = time.monotonic()
    environment = clean_environment()
    status, outcomes, blockers = 2, {}, []
    compose, started_services, built = [], False, False
    summary = {
        "project": project,
        "ocr_kind": args.ocr_kind,
        "images": {},
        "worker": "Celery bundled in Paperless (real broker, non-eager)",
        "phase": "preflight",
    }
    with tempfile.TemporaryDirectory(prefix=project + "-") as temporary:
        work = Path(temporary)
        try:
            if shutil.which("docker") is None:
                raise RunnerError("DOCKER_NOT_INSTALLED")
            if run([sys.executable, "-c", "import pytest"], env=environment).returncode:
                raise RunnerError("PYTEST_NOT_INSTALLED")
            checked(
                ["docker", "version", "--format", "{{.Server.Version}}"],
                env=environment,
                code="DOCKER_DAEMON_UNAVAILABLE",
            )
            checked(
                ["docker", "compose", "version"],
                env=environment,
                code="DOCKER_COMPOSE_UNAVAILABLE",
            )
            # Probe SEARCH before any environment initialization or build. Health-only
            # scaffolds must never turn the mandatory scenarios into a green suite.
            search_id = checked(
                [
                    "docker",
                    "image",
                    "inspect",
                    args.search_image,
                    "--format",
                    "{{.Id}}",
                ],
                env=environment,
                code="SEARCH_IMAGE_NOT_AVAILABLE_LOCALLY",
            ).strip()
            summary["images"]["search"] = {
                "reference": args.search_image,
                "id": search_id,
            }
            probe_name = project + "-probe"
            try:
                probe = run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--pull=never",
                        "--name",
                        probe_name,
                        "--label",
                        f"paperless.test01={project}",
                        "--network",
                        "none",
                        "--read-only",
                        "--tmpfs",
                        "/tmp:rw,nosuid,nodev,noexec,size=32m",
                        "-i",
                        "--entrypoint",
                        "python",
                        args.search_image,
                        "-",
                    ],
                    env=environment,
                    source=(SUPPORT / "search_image_probe.py").read_text(
                        encoding="utf-8",
                    ),
                    timeout=30,
                )
                if probe.returncode:
                    raise RunnerError("SEARCH_IMAGE_CONTRACT_UNINSPECTABLE")
                capabilities = json.loads(probe.stdout)
                summary["search_capabilities"] = capabilities
                blockers.extend(contract_blockers(capabilities))
                if blockers:
                    raise RunnerError("SEARCH_IMAGE_INCOMPLETE_OR_INCOMPATIBLE")
            finally:
                # A name collision must never authorize deleting someone else's container.
                ownership = run(
                    [
                        "docker",
                        "inspect",
                        "--format",
                        '{{index .Config.Labels "paperless.test01"}}',
                        probe_name,
                    ],
                    env=environment,
                )
                if ownership.returncode == 0:
                    if ownership.stdout.strip() != project:
                        raise RunnerError("PROBE_CONTAINER_OWNERSHIP_MISMATCH")
                    checked(["docker", "rm", "-f", probe_name], env=environment)
            for service, reference in (
                ("paperless_base", args.paperless_image),
                ("ocr", args.ocr_image),
                ("backend", args.backend_image),
                (
                    "db",
                    "docker.io/postgres:16-alpine@sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685",
                ),
                (
                    "broker",
                    "docker.io/valkey/valkey:9-alpine@sha256:48332870af354a799964c0012ae1194a0bf2bf894eb508f945810596dc2d8d11",
                ),
            ):
                identifier = checked(
                    ["docker", "image", "inspect", reference, "--format", "{{.Id}}"],
                    env=environment,
                    code=service.upper() + "_IMAGE_NOT_AVAILABLE_LOCALLY",
                ).strip()
                summary["images"][service] = {"reference": reference, "id": identifier}
            token = uuid.uuid4().hex + uuid.uuid4().hex
            environment.update(
                OCR_REPO=str(
                    ROOT,
                ),  # Interpolation only. No OCR checkout is built/read.
                PAPERLESS_OCR_POC_PROJECT_NAME=project,
                PAPERLESS_OCR_POC_VOLUME_NAMESPACE=project,
                PAPERLESS_OCR_POC_DB_PASSWORD=uuid.uuid4().hex,
                PAPERLESS_OCR_POC_SECRET_KEY=uuid.uuid4().hex,
                OCR_MOCK_DEV_TOKEN=uuid.uuid4().hex,
                PAPERLESS_OCR_POC_HOST_PORT="0",
                PAPERLESS_OCR_POC_URL="http://127.0.0.1",
                PAPERLESS_SEARCH_SERVICE_TOKEN=token,
                SEARCH_SERVICE_IMAGE=args.search_image,
                E2E_SERVICE_CREDENTIALS=json.dumps(
                    {
                        "paperless": {
                            "token": token,
                            "permissions": [
                                "search:read",
                                "search:index",
                                "search:delete",
                            ],
                        },
                    },
                ),
                E2E_CONTROL_TOKEN=uuid.uuid4().hex,
                SEARCH_E2E_PROJECT=project,
                SEARCH_E2E_OCR_KIND=args.ocr_kind,
                SEARCH_E2E_TIMEOUT=str(args.timeout),
                OCR_ENGINE_LANGUAGE="por+eng",
                OCR_E2E_TIMEOUT_SECONDS=str(args.timeout),
                PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                PYTHONDONTWRITEBYTECODE="1",
            )
            empty = work / "empty.env"
            environment["SEARCH_SERVICE_CREDENTIALS"] = environment[
                "E2E_SERVICE_CREDENTIALS"
            ]
            empty.touch()
            override = work / "compose.json"
            override.write_text(
                json.dumps(override_config(project, args, image)),
                encoding="utf-8",
            )
            compose = [
                "docker",
                "compose",
                "--env-file",
                str(empty),
                "-p",
                project,
                "-f",
                str(BASE),
                "-f",
                str(SEARCH),
                "-f",
                str(override),
            ]
            config = json.loads(
                checked([*compose, "config", "--format", "json"], env=environment),
            )
            audit_config(config, project)
            verify_volume_ownership(config, project, environment, must_be_new=True)
            if checked(
                [
                    "docker",
                    "ps",
                    "-aq",
                    "--filter",
                    f"label=com.docker.compose.project={project}",
                ],
                env=environment,
            ).strip():
                raise RunnerError("PROJECT_ALREADY_EXISTS")
            dockerfile = work / "Dockerfile"
            # BuildKit treats a bare image ID in FROM as a registry name.
            # Give the verified local image a name scoped to this execution.
            checked(
                [
                    "docker",
                    "image",
                    "tag",
                    summary["images"]["paperless_base"]["id"],
                    base_image,
                ],
                env=environment,
                code="BASE_IMAGE_TAG_FAILED",
            )
            base_tagged = True
            base_id = checked(
                ["docker", "image", "inspect", base_image, "--format", "{{.Id}}"],
                env=environment,
                code="BASE_IMAGE_TAG_INSPECT_FAILED",
            ).strip()
            if base_id != summary["images"]["paperless_base"]["id"]:
                raise RunnerError("BASE_IMAGE_TAG_MISMATCH")
            # No RUN/download; compatible compiled dependencies and ACL come from
            # the selected runtime, all backend source comes from this checkout.
            dockerfile.write_text(
                f"FROM {base_image}\nCOPY --chown=1000:1000 src/ /usr/src/paperless/src/\nLABEL paperless.test01={project}\n",
                encoding="utf-8",
            )
            checked(
                [
                    "docker",
                    "build",
                    "--network",
                    "none",
                    "--pull=false",
                    "-t",
                    image,
                    "-f",
                    str(dockerfile),
                    str(ROOT),
                ],
                env=environment,
                timeout=300,
                code="TEST_IMAGE_BUILD_FAILED",
            )
            built = True
            summary["images"]["paperless_test"] = {
                "reference": image,
                "id": checked(
                    ["docker", "image", "inspect", image, "--format", "{{.Id}}"],
                    env=environment,
                ).strip(),
            }
            status = 0
            for mode in CASES:
                summary["phase"] = mode
                environment.update(
                    PAPERLESS_SEARCH_MODE=mode,
                    PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED="false"
                    if mode == "legacy"
                    else "true",
                    SEARCH_E2E_MODE=mode,
                )
                # Re-evaluate interpolations for both Web and its bundled worker.
                started_services = True  # Also clean up a partially failed up.
                checked(
                    [
                        *compose,
                        "up",
                        "-d",
                        "--no-build",
                        "--pull",
                        "never",
                        *sorted(SERVICES - {"paperless"}),
                    ],
                    env=environment,
                    timeout=60,
                )

                def ready():
                    result = run([*compose, "ps", "--format", "json"], env=environment)
                    rows = (
                        json.loads(result.stdout)
                        if result.stdout.lstrip().startswith("[")
                        else [
                            json.loads(line)
                            for line in result.stdout.splitlines()
                            if line.strip()
                        ]
                    )
                    healthy = {
                        item["Service"]
                        for item in rows
                        if item.get("Health") == "healthy"
                    }
                    return {
                        "db",
                        "broker",
                        "ocr-mock",
                        "search-service",
                        "search-backend",
                        "search-proxy",
                    } <= healthy

                poll_ready(ready, args.timeout)
                checked(
                    [
                        *compose,
                        "up",
                        "-d",
                        "--no-build",
                        "--pull",
                        "never",
                        "paperless",
                    ],
                    env=environment,
                    timeout=60,
                )
                environment["SEARCH_E2E_COMPOSE"] = json.dumps(compose)
                environment["SEARCH_E2E_REPORT_DIR"] = str(reports)
                raw = work / f"{mode}.xml"
                result = run(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "-c",
                        str(ROOT / "tests/integration/pytest.ini"),
                        "--tb=no",
                        "-q",
                        f"--junitxml={raw}",
                        str(ROOT / "tests/integration/test_search_e2e.py"),
                    ],
                    env=environment,
                    timeout=args.timeout * (len(CASES[mode]) + 2),
                )
                phase_outcomes = pytest_outcomes(raw)
                outcomes.update(phase_outcomes)
                if set(phase_outcomes) != set(CASES[mode]):
                    raise RunnerError("REQUIRED_TESTS_NOT_EXECUTED")
                if result.returncode or any(
                    item["status"] != "passed" for item in phase_outcomes.values()
                ):
                    status = status or result.returncode or 1
                    if result.returncode and all(
                        item["status"] == "passed" for item in phase_outcomes.values()
                    ):
                        blockers.append(
                            "PYTEST_PROCESS_EXIT_CODE_" + str(result.returncode),
                        )
                print(
                    f"[{mode}] "
                    + ", ".join(
                        f"{name}={item['status']}"
                        for name, item in phase_outcomes.items()
                    ),
                    flush=True,
                )
            if len(outcomes) != len(ALL_CASES) or any(
                item["status"] != "passed" for item in outcomes.values()
            ):
                status = status or 1
        except RunnerError as error:
            if error.code not in blockers:
                blockers.append(error.code)
            status = error.status
        except (ValueError, KeyError, ET.ParseError):
            blockers.append("INVALID_TOOL_OR_TEST_REPORT")
            status = 2
        except KeyboardInterrupt:
            blockers.append("INTERRUPTED")
            status = 130
        finally:
            summary["cleanup"] = "not_needed"
            if started_services:
                try:
                    logs = run(
                        [*compose, "logs", "--no-color", "--tail", "2000"],
                        env=environment,
                    )
                    secrets = [
                        environment.get(name, "")
                        for name in (
                            "PAPERLESS_SEARCH_SERVICE_TOKEN",
                            "OCR_MOCK_DEV_TOKEN",
                            "E2E_CONTROL_TOKEN",
                            "PAPERLESS_OCR_POC_SECRET_KEY",
                            "PAPERLESS_OCR_POC_DB_PASSWORD",
                        )
                    ]
                    (reports / "events.json").write_text(
                        json.dumps(safe_events(logs.stdout, secrets), indent=2),
                        encoding="utf-8",
                    )
                    # Only the generated configuration/project/volumes can be removed.
                    config = json.loads(
                        checked(
                            [*compose, "config", "--format", "json"],
                            env=environment,
                        ),
                    )
                    audit_config(config, project)
                    verify_volume_ownership(config, project, environment)
                    checked(
                        [
                            *compose,
                            "down",
                            "--volumes",
                            "--remove-orphans",
                            "--timeout",
                            "15",
                        ],
                        env=environment,
                        timeout=90,
                    )
                    summary["cleanup"] = "completed"
                except (RunnerError, ValueError):
                    blockers.append("ISOLATED_PROJECT_CLEANUP_FAILED")
                    status = status or 2
                    summary["cleanup"] = "failed"
            if built:
                try:
                    checked(["docker", "image", "rm", image], env=environment)
                except RunnerError:
                    blockers.append("TEST_IMAGE_CLEANUP_FAILED")
                    status = status or 2
            if base_tagged:
                try:
                    checked(["docker", "image", "rm", base_image], env=environment)
                except RunnerError:
                    blockers.append("BASE_IMAGE_TAG_CLEANUP_FAILED")
                    status = status or 2
            summary.update(
                exit_code=status if status >= 0 else 128 - status,
                duration_seconds=round(time.monotonic() - started, 3),
            )
            write_reports(reports, summary, outcomes, blockers)
    print(
        f"[{'PASS' if status == 0 else 'FAIL'}] TEST-01; reports: {reports}",
        flush=True,
    )
    for blocker in blockers:
        print("[BLOCK] " + blocker, flush=True)
    print(
        f"tests={summary['tests']} passed={summary['passed']} failed={summary['failed']} "
        f"blocked={summary['blocked']} exit_code={summary['exit_code']} "
        f"duration_seconds={summary['duration_seconds']}",
        flush=True,
    )
    return summary["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
