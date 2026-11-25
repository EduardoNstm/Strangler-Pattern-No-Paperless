"""Exercise config/build/start/authentication/recreation using fresh private stores.

No existing resources are reused. Teardown never deletes volumes, including on
failure. A config-only run and an unavailable daemon cannot produce an E2E pass.
"""

# ruff: noqa: INP001, T201
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

import check_search_compose as checks
from dotenv import dotenv_values


class TestFailure(Exception):
    """A diagnostic code without captured command output or secrets."""


def execute(arguments, env, *, source=None, timeout=30, code="COMMAND_FAILED"):
    try:
        result = subprocess.run(
            arguments,
            cwd=checks.ROOT,
            env=env,
            input=source,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise TestFailure(code) from None
    if result.returncode:
        for line in result.stderr.splitlines():
            match = re.fullmatch(r"COMPOSITION_FAILURE=([A-Z0-9_]{1,100})", line)
            if match:
                raise TestFailure(code + ":" + match[1])
        raise TestFailure(code)
    return result.stdout


def environment(project, engine):
    # Configuration selected by explicit env files is loaded by Compose. Ignore
    # personal inherited deployment settings; paths/images can be CLI arguments.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            (
                "OCR_",
                "SEARCH_",
                "PAPERLESS_",
                "COMPOSE_",
                "OPENSEARCH_",
                "DJANGO_",
                "CELERY_",
            ),
        )
        and k not in {"PYTHONPATH", "PYTHONHOME", "DATABASE_URL"}
    }
    token = uuid.uuid4().hex + uuid.uuid4().hex
    env.update(
        PAPERLESS_REVISION=subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=checks.ROOT,
            text=True,
        ).strip(),
        PAPERLESS_OCR_POC_PROJECT_NAME=project,
        PAPERLESS_OCR_POC_VOLUME_NAMESPACE=project,
        PAPERLESS_OCR_POC_HOST_PORT="0",
        PAPERLESS_OCR_POC_URL="http://127.0.0.1",
        PAPERLESS_OCR_POC_DB_PASSWORD=uuid.uuid4().hex,
        PAPERLESS_OCR_POC_SECRET_KEY=uuid.uuid4().hex,
        OCR_MOCK_DEV_TOKEN=uuid.uuid4().hex,
        OCR_ENGINE=engine,
        OCR_ENGINE_LANGUAGE="por+eng",
        OCR_MOCK_RETENTION_SECONDS="3600",
        PAPERLESS_SEARCH_SERVICE_TOKEN=token,
        SEARCH_SERVICE_CREDENTIALS=json.dumps(
            {"paperless": {"token": token, "permissions": sorted(checks.PERMISSIONS)}},
        ),
        SEARCH_OPENSEARCH_INDEX="search-composition-test",
        PAPERLESS_SEARCH_MODE="legacy",
        PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED="true",
    )
    return env


def exclusive_resources(model, env):
    project = model["name"]
    for volume in model["volumes"].values():
        checks.require(
            not volume.get("external") and volume["name"].startswith(project + "-"),
            "Test volumes must be exclusive to the generated project.",
        )
    for network in model["networks"].values():
        checks.require(
            not network.get("external") and network["name"].startswith(project + "_"),
            "Test networks must be exclusive to the generated project.",
        )
    existing = set(
        execute(["docker", "volume", "ls", "--format", "{{.Name}}"], env).splitlines(),
    )
    checks.require(
        not any(v["name"] in existing for v in model["volumes"].values()),
        "Existing test volume refused.",
    )
    for kind in ("ps", "network"):
        args = (
            ["docker", "ps", "-aq"]
            if kind == "ps"
            else ["docker", "network", "ls", "-q"]
        )
        found = execute(
            [*args, "--filter", f"label=com.docker.compose.project={project}"],
            env,
        )
        checks.require(not found.strip(), "Existing project resources refused.")


def snapshot(compose, env, model):
    result = {}
    for name in (
        "paperless",
        "broker",
        "db",
        "ocr-mock",
        "search-service",
        "search-backend",
    ):
        identifier = execute([*compose, "ps", "-q", name], env).strip()
        checks.require(
            identifier and "\n" not in identifier,
            "Expected one container per service.",
        )
        mounts = json.loads(
            execute(["docker", "inspect", "-f", "{{json .Mounts}}", identifier], env),
        )
        for mount in model["services"][name].get("volumes", []):
            if mount["type"] == "volume":
                expected = model["volumes"][mount["source"]]["name"]
                checks.require(
                    any(
                        v.get("Name") == expected
                        and v["Destination"] == mount["target"]
                        for v in mounts
                    ),
                    "Runtime persistent mount differs from config.",
                )
        result[name] = identifier
    return result


def probe(compose, env, engine, phase, state=None):
    source = (checks.ROOT / "scripts/service_composition_probe.py").read_text(
        encoding="utf-8",
    )
    output = execute(
        [
            *compose,
            "exec",
            "-T",
            "--user",
            "paperless",
            "-e",
            "COMPOSITION_OCR_KIND=" + engine,
            "paperless",
            "python3",
            "-c",
            source,
        ],
        env,
        source=json.dumps({"phase": phase, "state": state}),
        timeout=360,
        code="HTTP_AUTH_OCR_SEARCH_OR_PERSISTENCE_FAILED",
    )
    lines = [
        line.removeprefix("COMPOSITION_RESULT=")
        for line in output.splitlines()
        if line.startswith("COMPOSITION_RESULT=")
    ]
    checks.require(len(lines) == 1, "Container probe did not return a result.")
    return json.loads(lines[0])


def probe_backend(compose, env):
    source = """
import base64, os, ssl, urllib.error, urllib.request
url = os.environ['SEARCH_OPENSEARCH_URL'] + '/_cluster/health'
context = ssl.create_default_context(cafile=os.environ['SEARCH_OPENSEARCH_CA_CERTS']) if url.startswith('https:') else None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
if context:
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    for credential in ('', 'invalid:invalid'):
        request = urllib.request.Request(url)
        if credential:
            request.add_header('Authorization', 'Basic ' + base64.b64encode(credential.encode()).decode())
        try:
            opener.open(request, timeout=5).close()
        except urllib.error.HTTPError as error:
            assert error.code == 401
        else:
            raise RuntimeError('backend authentication missing')
request = urllib.request.Request(url)
if context:
    credential = os.environ['SEARCH_OPENSEARCH_USERNAME'] + ':' + os.environ['SEARCH_OPENSEARCH_PASSWORD']
    request.add_header('Authorization', 'Basic ' + base64.b64encode(credential.encode()).decode())
assert opener.open(request, timeout=5).status == 200
"""
    execute(
        [*compose, "exec", "-T", "search-service", "python", "-c", source],
        env,
        code="BACKEND_TLS_OR_AUTH_FAILED",
    )


def probe_alert_cycle(compose, env):
    """Stop only this disposable project's OCR, observe firing, then recovery."""
    source = """
import json, sys, time, urllib.request
firing = sys.argv[1] == 'firing'
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
deadline = time.monotonic() + 160
while time.monotonic() < deadline:
    with opener.open('http://prometheus:9090/api/v1/alerts', timeout=5) as response:
        data = json.load(response)
    assert data['status'] == 'success'
    alerts = [a for a in data['data']['alerts']
              if a['labels'].get('alertname') == 'ServiceUnavailable'
              and a['labels'].get('job') == 'ocr' and a['state'] == 'firing']
    with opener.open('http://prometheus:9090/api/v1/query?query=up%7Bjob%3D%22ocr%22%7D', timeout=5) as response:
        samples = json.load(response)['data']['result']
    healthy = len(samples) == 1 and samples[0]['value'][1] == '1'
    if (bool(alerts) if firing else not alerts and healthy):
        break
    time.sleep(2)
else:
    raise RuntimeError('ALERT_STATE_TIMEOUT')
"""
    try:
        execute([*compose, "stop", "ocr-mock"], env, code="ALERT_FAULT_FAILED")
        execute(
            [*compose, "exec", "-T", "paperless", "python3", "-c", source, "firing"],
            env,
            timeout=180,
            code="ALERT_DID_NOT_FIRE",
        )
    finally:
        execute(
            [
                *compose,
                "up",
                "-d",
                "--no-build",
                "--wait",
                "--wait-timeout",
                "120",
                "ocr-mock",
            ],
            env,
            timeout=150,
            code="ALERT_FAULT_RECOVERY_FAILED",
        )
    execute(
        [*compose, "exec", "-T", "paperless", "python3", "-c", source, "recovery"],
        env,
        timeout=180,
        code="ALERT_DID_NOT_RECOVER",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", action="append", default=[])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--build", action="store_true")
    group.add_argument("--prebuilt", action="store_true")
    parser.add_argument("--tls", action="store_true")
    parser.add_argument("--observability", action="store_true")
    parser.add_argument("--config-only", action="store_true")
    parser.add_argument(
        "--ocr-engine",
        choices=("mock", "tesseract"),
        default="tesseract",
    )
    for option in (
        "ocr-repo",
        "search-repo",
        "search-revision",
        "search-image",
        "ocr-image",
        "paperless-image",
    ):
        parser.add_argument("--" + option)
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=checks.ROOT / "tmp/test-results/service-composition",
    )
    args = parser.parse_args(argv)
    project = "composition-" + uuid.uuid4().hex[:20]
    env = environment(project, args.ocr_engine)
    if args.tls:
        for filename in args.env_file:
            env.update(
                {
                    key: value
                    for key, value in dotenv_values(filename).items()
                    if key
                    in {
                        "OPENSEARCH_CONFIG_DIR",
                        "OPENSEARCH_IMAGE",
                        "SEARCH_OPENSEARCH_USERNAME",
                        "SEARCH_OPENSEARCH_PASSWORD",
                    }
                    and value is not None
                },
            )
        env["PAPERLESS_COMPOSITION_TLS"] = "true"
    for name, variable in (
        ("ocr_repo", "OCR_REPO"),
        ("search_repo", "SEARCH_REPO"),
        ("search_revision", "SEARCH_REVISION"),
        ("search_image", "SEARCH_SERVICE_IMAGE"),
        ("ocr_image", "OCR_SERVICE_IMAGE"),
        ("paperless_image", "PAPERLESS_INTEGRATION_IMAGE"),
    ):
        if getattr(args, name):
            env[variable] = getattr(args, name)
    if args.build:
        from source_fingerprint import fingerprint

        ocr_repo = Path(args.ocr_repo or env.get("OCR_REPO", checks.ROOT.parent / "ocr"))
        search_repo = Path(
            args.search_repo
            or env.get("SEARCH_REPO", checks.ROOT.parent / "search"),
        )
        env.setdefault(
            "OCR_REVISION",
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=ocr_repo,
                text=True,
            ).strip(),
        )
        for repo, variable in (
            (checks.ROOT, "PAPERLESS_SOURCE_SHA256"),
            (ocr_repo, "OCR_SOURCE_SHA256"),
            (search_repo, "SEARCH_SOURCE_SHA256"),
        ):
            env[variable] = fingerprint(repo)
    private = checks.ROOT / "tmp/.private-composition"
    private.mkdir(parents=True, exist_ok=True)
    private.chmod(0o700)
    if args.observability:
        registry = json.loads(env["SEARCH_SERVICE_CREDENTIALS"])
        for service in ("paperless", "ocr", "search"):
            value = uuid.uuid4().hex + uuid.uuid4().hex
            filename = private / (project + "-" + service + "-metrics.token")
            filename.write_text(value, encoding="utf-8")
            filename.chmod(0o644)  # Prometheus uid 65534; private parent protects host access.
            env[service.upper() + "_METRICS_TOKEN_FILE"] = filename.resolve().as_posix()
            if service == "paperless":
                env["PAPERLESS_METRICS_TOKEN"] = value
            elif service == "ocr":
                env["OCR_MONITORING_TOKEN"] = value
            else:
                registry["monitoring"] = {"token": value, "permissions": []}
        env["SEARCH_SERVICE_CREDENTIALS"] = json.dumps(registry)
        env["GRAFANA_ADMIN_PASSWORD"] = uuid.uuid4().hex
        env["GRAFANA_PORT"] = "0"
    private_env = private / (project + ".env")
    private_env.touch(exist_ok=False)

    def save_private_environment():
        with private_env.open("w", encoding="utf-8", newline="\n") as output:
            for key, value in env.items():
                if key.startswith(
                    ("PAPERLESS_", "OCR_", "SEARCH_", "OPENSEARCH_", "GRAFANA_"),
                ):
                    output.write(key + "='" + str(value).replace("'", "\\'") + "'\n")
        private_env.chmod(0o600)

    save_private_environment()
    summary = {
        "project": project,
        "phase": "config",
        "integrated_operation_proven": False,
        "passed": [],
        "volumes_removed": False,
    }
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    report_dir = Path(tempfile.mkdtemp(prefix="run-", dir=args.reports_dir.resolve()))
    compose, started = [], False
    status = 2
    try:
        empty = report_dir / "empty.env"
        empty.touch()
        compose = checks.compose_arguments(
            args.env_file or [empty],
            build=args.build,
            prebuilt=args.prebuilt,
            tls=args.tls,
            observability=args.observability,
        )
        # -p also prevents an env file's top-level project setting taking effect.
        compose[2:2] = ["-p", project]
        model = json.loads(
            execute(
                [*compose, "config", "--format", "json"],
                env,
                code="COMPOSE_CONFIG_FAILED",
            ),
        )
        checks.validate(model)
        checks.validate_paths(model)
        if args.build:
            # Disposable builds must not replace tags used by another deployment.
            revision = model["services"]["search-service"]["build"]["labels"][
                "org.opencontainers.image.revision"
            ]
            env.update(
                PAPERLESS_INTEGRATION_IMAGE=project + "-paperless:local",
                OCR_SERVICE_IMAGE=project + "-ocr:" + args.ocr_engine,
                SEARCH_SERVICE_IMAGE=project + "-search:git-" + revision,
            )
            save_private_environment()
            model = json.loads(
                execute(
                    [*compose, "config", "--format", "json"],
                    env,
                    code="COMPOSE_CONFIG_FAILED",
                ),
            )
            checks.validate(model)
            checks.validate_paths(model)
        summary["passed"].append("config")
        if args.config_only:
            summary["phase"] = "config_only"
            status = 0
        else:
            summary["phase"] = "daemon"
            execute(
                ["docker", "info", "--format", "{{.ServerVersion}}"],
                env,
                code="DOCKER_DAEMON_UNAVAILABLE",
            )
            exclusive_resources(model, env)
            if args.build:
                summary["phase"] = "build"
                execute(
                    [*compose, "build", "paperless", "ocr-mock", "search-service"],
                    env,
                    timeout=1800,
                    code="COMPOSE_BUILD_FAILED",
                )
                summary["passed"].append("build")
            summary["phase"] = "startup"
            started = True
            execute(
                [*compose, "up", "-d", "--no-build", "--wait", "--wait-timeout", "600"],
                env,
                timeout=660,
                code="COMPOSE_STARTUP_FAILED",
            )
            summary["passed"].append("startup")
            summary["images"] = {
                name: execute(
                    [
                        "docker",
                        "image",
                        "inspect",
                        "--format",
                        "{{.Id}}",
                        service["image"],
                    ],
                    env,
                    code="RUNTIME_IMAGE_UNAVAILABLE",
                ).strip()
                for name, service in model["services"].items()
            }
            summary["phase"] = "authentication_and_seed"
            before = snapshot(compose, env, model)
            probe_backend(compose, env)
            state = probe(compose, env, args.ocr_engine, "seed")
            summary["passed"].append("authentication_and_real_services")
            summary["phase"] = "recreation"
            execute(
                [
                    *compose,
                    "up",
                    "-d",
                    "--no-build",
                    "--force-recreate",
                    "--wait",
                    "--wait-timeout",
                    "600",
                    *before,
                ],
                env,
                timeout=660,
                code="COMPOSE_RECREATION_FAILED",
            )
            after = snapshot(compose, env, model)
            checks.require(
                all(before[k] != after[k] for k in before),
                "Services were not recreated.",
            )
            summary["phase"] = "persistence"
            probe_backend(compose, env)
            probe(compose, env, args.ocr_engine, "verify", state)
            summary["passed"].append("persistence_after_recreation")
            if args.observability:
                summary["phase"] = "alert_cycle"
                probe_alert_cycle(compose, env)
                summary["passed"].append("runtime_alert_firing_and_recovery")
            summary.update(phase="complete", integrated_operation_proven=True)
            status = 0
    except (TestFailure, checks.ValidationError) as error:
        summary["failure"] = str(error)
        if started and summary["phase"] == "startup":
            try:
                lines = execute([*compose, "ps", "--all", "--format", "json"], env)
                records = (
                    json.loads(lines)
                    if lines.lstrip().startswith("[")
                    else [
                        json.loads(line)
                        for line in lines.splitlines()
                        if line.startswith("{")
                    ]
                )
                summary["service_states"] = [
                    {
                        "service": item["Service"],
                        "state": item["State"],
                        "health": item.get("Health", ""),
                    }
                    for item in records
                    if item["Service"] in model["services"]
                ]
            except (TestFailure, ValueError, KeyError, TypeError):
                pass
    except (ValueError, KeyError, TypeError, OSError):
        summary["failure"] = "INVALID_CONFIG_OR_PROBE_RESULT"
    finally:
        if started:
            try:
                execute([*compose, "down"], env, timeout=120, code="TEARDOWN_FAILED")
                summary["teardown"] = "containers_stopped_volumes_preserved"
            except TestFailure:
                summary["teardown"] = "failed_volumes_preserved"
                status = 2
        summary["exit_code"] = status
        (report_dir / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n",
            encoding="utf-8",
        )
    print(
        f"[{'PASS' if status == 0 else 'FAIL'}] {summary['phase']}; integrated_operation_proven={summary['integrated_operation_proven']}",
    )
    if summary.get("failure"):
        print("[FAIL] " + summary["failure"])
        if summary.get("service_states"):
            print(json.dumps(summary["service_states"]))
    print("[INFO] Report: " + str(report_dir / "summary.json"))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
