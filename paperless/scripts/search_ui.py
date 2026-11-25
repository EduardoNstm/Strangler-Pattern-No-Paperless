"""TEST-03: real browser + INFRA-01 Compose; no shared databases or success mocks."""

# ruff: noqa: INP001, T201
from __future__ import annotations

import argparse
import contextlib
import json
import math
import re
import select
import socket
import socketserver
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import search_e2e as infra

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/integration"))
sys.path.insert(0, str(ROOT / "tests/ui"))
from support.host import invoke  # noqa: E402
from support.search_e2e_harness import wait_paperless  # noqa: E402
from ui import login  # noqa: E402


@contextlib.contextmanager
def loopback_tunnel(compose, project, host_port, environment):
    host, port_str = host_port.split(":", 1)
    port_num = int(port_str)
    try:
        with socket.create_connection((host, port_num), timeout=1):
            reachable = True
    except OSError:
        reachable = False
    if reachable:
        yield
        return
    net = f"{project}_ocr-poc-ui"
    self_id = socket.gethostname()
    cid = infra.checked([*compose, "ps", "-q", "paperless"], env=environment).strip()
    target_ip = infra.checked(
        [
            "docker",
            "inspect",
            "-f",
            f'{{{{(index .NetworkSettings.Networks "{net}").IPAddress}}}}',
            cid,
        ],
        env=environment,
    ).strip()
    infra.run(["docker", "network", "connect", net, self_id], env=environment)

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            with socket.create_connection((target_ip, 8000), timeout=10) as upstream:
                sockets = [self.request, upstream]
                while True:
                    readable, _, _ = select.select(sockets, [], [], 30)
                    if not readable:
                        break
                    for src in readable:
                        data = src.recv(65536)
                        if not data:
                            return
                        dst = upstream if src is self.request else self.request
                        dst.sendall(data)

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = Server((host, port_num), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        infra.run(
            ["docker", "network", "disconnect", "-f", net, self_id],
            env=environment,
        )


def probe_search(image, environment):
    # Reuse TEST-01's offline schema AND HTTP probe. Readiness is insufficient.
    output = infra.checked(
        [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,size=32m",
            "-i",
            "--entrypoint",
            "python",
            image,
            "-",
        ],
        env=environment,
        source=(infra.SUPPORT / "search_image_probe.py").read_text(encoding="utf-8"),
        timeout=45,
        code="SEARCH_IMAGE_PROBE_FAILED",
    )
    capabilities = json.loads(output)
    return capabilities, infra.contract_blockers(capabilities)


def collect(environment):
    output = infra.checked(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(ROOT / "tests/ui/pytest.ini"),
            "--collect-only",
            "-q",
            str(ROOT / "tests/ui"),
        ],
        env=environment,
        code="UI_COLLECTION_FAILED",
    )
    cases = [line.strip() for line in output.splitlines() if "::test_" in line]
    if not cases or len(set(cases)) != len(cases):
        raise infra.RunnerError("UI_TEST_MANIFEST_INVALID")
    return cases


def outcomes(path):
    result = {}
    priority = {"passed": 0, "blocked": 1, "failed": 2}
    for case in ET.parse(path).getroot().iter("testcase"):
        status = "passed"
        if case.find("skipped") is not None:
            status = "blocked"
        if case.find("failure") is not None or case.find("error") is not None:
            status = "failed"
        key = (case.get("classname"), case.get("name"))
        if key not in result or priority[status] > priority[result[key]["status"]]:
            result[key] = {
                "name": case.get("name"),
                "class": case.get("classname"),
                "status": status,
            }
    return list(result.values())


def report(directory, summary):
    cases = summary["scenarios"]
    for status in ("passed", "failed", "blocked"):
        summary[status] = sum(case["status"] == status for case in cases)
    suite = ET.Element(
        "testsuite",
        name="TEST03",
        tests=str(len(cases) + len(summary["blockers"])),
        failures=str(summary["failed"] + len(summary["blockers"])),
        skipped=str(summary["blocked"]),
    )
    for case in cases:
        item = ET.SubElement(
            suite,
            "testcase",
            classname="TEST03." + case["mode"],
            name=case["name"],
        )
        if case["status"] != "passed":
            ET.SubElement(
                item,
                "skipped" if case["status"] == "blocked" else "failure",
                message=case.get(
                    "reason",
                    "See mode-specific JUnit and browser artifacts",
                ),
            )
    for blocker in summary["blockers"]:
        item = ET.SubElement(suite, "testcase", classname="TEST03", name="prerequisite")
        ET.SubElement(item, "failure", message=blocker)
    ET.ElementTree(suite).write(
        directory / "junit.xml",
        encoding="utf-8",
        xml_declaration=True,
    )
    (directory / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n",
        encoding="utf-8",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paperless-image", required=True)
    parser.add_argument("--ocr-image", required=True)
    parser.add_argument("--ocr-kind", choices=("mock", "real"), default="mock")
    parser.add_argument(
        "--search-image",
        required=True,
        help="Current SEARCH image tagged with a full revision or digest",
    )
    parser.add_argument("--backend-image", default="opensearchproject/opensearch:3.2.0")
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=("legacy", "shadow", "external"),
        default=["legacy", "shadow", "external"],
    )
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=ROOT / "tmp/test-results/search-ui",
    )
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or not 10 <= args.timeout <= 1800:
        parser.error("--timeout must be finite and between 10 and 1800 seconds")
    for reference in (
        args.paperless_image,
        args.ocr_image,
        args.search_image,
        args.backend_image,
    ):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/@:-]{0,254}", reference):
            parser.error("Only local Docker image references are accepted")
    args.modes = list(dict.fromkeys(args.modes))
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=args.reports_dir.resolve()))
    project = "test03-" + uuid.uuid4().hex[:16]
    image = project + "-paperless:local"
    environment = infra.clean_environment()
    environment.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1")
    summary = {
        "project": project,
        "modes": args.modes,
        "scenarios": [],
        "blockers": [],
        "cleanup": "not_needed",
        "scope": "TEST-03",
        "ocr_kind": args.ocr_kind,
    }
    started = time.monotonic()
    status, built, up, compose, config = 2, False, False, [], None
    with tempfile.TemporaryDirectory(prefix=project + "-") as temporary:
        work = Path(temporary)
        try:
            manifests = {}
            for mode in args.modes:
                manifests[mode] = collect({**environment, "SEARCH_UI_MODE": mode})
            summary["scenarios"] = [
                {
                    "name": case,
                    "mode": mode,
                    "status": "blocked",
                    "reason": "Prerequisites not established",
                }
                for mode in args.modes
                for case in manifests[mode]
            ]
            infra.checked(
                ["docker", "version", "--format", "{{.Server.Version}}"],
                env=environment,
                code="DOCKER_DAEMON_UNAVAILABLE",
            )
            infra.checked(["docker", "compose", "version"], env=environment)
            external_issues = []
            if set(args.modes) - {"legacy"}:
                print("[preflight] Inspecting real SEARCH operations", flush=True)
                capabilities, external_issues = probe_search(
                    args.search_image,
                    environment,
                )
                summary["search_capabilities"] = capabilities
                summary["blockers"].extend(external_issues)
            from playwright.sync_api import sync_playwright

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                browser.close()
            token = uuid.uuid4().hex
            environment.update(
                OCR_REPO=str(ROOT),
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
                SEARCH_UI_PROJECT=project,
                SEARCH_E2E_TIMEOUT=str(args.timeout),
                OCR_E2E_TIMEOUT_SECONDS=str(args.timeout),
                SEARCH_E2E_OCR_KIND=args.ocr_kind,
                OCR_ENGINE_LANGUAGE="por+eng",
            )
            empty = work / "empty.env"
            environment["SEARCH_SERVICE_CREDENTIALS"] = environment[
                "E2E_SERVICE_CREDENTIALS"
            ]
            empty.touch()
            override = infra.override_config(project, args, image)
            # Serve precisely the compiled frontend in this checkout; no Angular
            # sources or package manifest are present to build a replacement.
            override["services"]["paperless"]["environment"].update(
                PAPERLESS_STATICDIR="/test03-static",
                PAPERLESS_ALLOWED_HOSTS="127.0.0.1,localhost",
            )
            config_file = work / "compose.json"
            config_file.write_text(json.dumps(override), encoding="utf-8")
            compose = [
                "docker",
                "compose",
                "--env-file",
                str(empty),
                "-p",
                project,
                "-f",
                str(infra.BASE),
                "-f",
                str(infra.SEARCH),
                "-f",
                str(config_file),
            ]
            environment["SEARCH_UI_COMPOSE"] = json.dumps(compose)
            environment["PAPERLESS_SEARCH_MODE"] = "legacy"
            config = json.loads(
                infra.checked(
                    [*compose, "config", "--format", "json"],
                    env=environment,
                ),
            )
            infra.audit_config(config, project)
            infra.verify_volume_ownership(
                config,
                project,
                environment,
                must_be_new=True,
            )
            if infra.checked(
                [
                    "docker",
                    "ps",
                    "-aq",
                    "--filter",
                    f"label=com.docker.compose.project={project}",
                ],
                env=environment,
            ).strip():
                raise infra.RunnerError("UI_PROJECT_ALREADY_EXISTS")
            dockerfile = work / "Dockerfile"
            dockerfile.write_text(
                f"FROM {args.paperless_image}\nCOPY --chown=1000:1000 src/ /usr/src/paperless/src/\n"
                "COPY --chown=1000:1000 static/ /test03-static/\n"
                f"LABEL paperless.test03={project}\n",
                encoding="utf-8",
            )
            print(
                "[setup] Building disposable runtime from current checkout",
                flush=True,
            )
            infra.checked(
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
            )
            built = True
            status = 2 if external_issues else 0
            for mode in args.modes:
                manifest = manifests[mode]
                if mode != "legacy" and external_issues:
                    for case in summary["scenarios"]:
                        if case["mode"] == mode:
                            case["reason"] = "SEARCH_IMAGE_INCOMPLETE_OR_INCOMPATIBLE"
                    print(
                        f"[BLOCK] {mode}: SEARCH_IMAGE_INCOMPLETE_OR_INCOMPATIBLE",
                        flush=True,
                    )
                    continue
                environment.update(
                    PAPERLESS_SEARCH_MODE=mode,
                    SEARCH_UI_MODE=mode,
                    PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED="false"
                    if mode == "legacy"
                    else "true",
                )
                for suffix in ("A", "B"):
                    environment["SEARCH_UI_USER_" + suffix] = (
                        "test03-" + uuid.uuid4().hex
                    )
                    environment["SEARCH_UI_PASSWORD_" + suffix] = uuid.uuid4().hex
                up = True
                services = (
                    ["db", "broker", "ocr-mock", "paperless"]
                    if mode == "legacy"
                    else sorted(infra.SERVICES)
                )
                print(f"[{mode}] Starting isolated INFRA-01 services", flush=True)
                infra.checked(
                    [*compose, "up", "-d", "--no-build", "--pull", "never", *services],
                    env=environment,
                    timeout=args.timeout,
                )
                wait_paperless((compose, environment), args.timeout)
                port = infra.checked(
                    [*compose, "port", "paperless", "8000"],
                    env=environment,
                ).strip()
                if not re.fullmatch(r"127\.0\.0\.1:\d+", port):
                    raise infra.RunnerError("UI_NON_LOOPBACK_URL_REFUSED")
                environment["SEARCH_UI_BASE_URL"] = "http://" + port
                print(
                    f"[{mode}] Preparing synthetic corpus and probing real query",
                    flush=True,
                )
                corpus = invoke(compose, environment, "prepare")
                environment["SEARCH_UI_CORPUS"] = json.dumps(corpus)
                with loopback_tunnel(compose, project, port, environment):
                    # Validate the actual SPA and session before selecting UI scenarios.
                    from playwright.sync_api import Error as BrowserError

                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch()
                        context = browser.new_context(
                            base_url=environment["SEARCH_UI_BASE_URL"],
                            locale="en-US",
                        )
                        try:
                            page = context.new_page()
                            login(
                                page,
                                (
                                    environment["SEARCH_UI_USER_A"],
                                    environment["SEARCH_UI_PASSWORD_A"],
                                ),
                            )
                            if page.request.get("/api/documents/").status != 200:
                                raise infra.RunnerError(
                                    "UI_AUTHENTICATED_API_PREREQUISITE_FAILED",
                                )
                            summary["angular_version"] = page.locator(
                                "pngx-root",
                            ).get_attribute("ng-version")
                        except BrowserError:
                            raise infra.RunnerError(
                                "UI_FRONTEND_AUTH_PREREQUISITE_FAILED",
                            ) from None
                        finally:
                            context.close()
                            browser.close()
                    mode_dir = directory / mode
                    mode_dir.mkdir()
                    environment["SEARCH_UI_REPORTS"] = str(mode_dir)
                    junit = mode_dir / "junit.xml"
                    raw_junit = work / (mode + "-raw-junit.xml")
                    print(f"[{mode}] Running Playwright browser scenarios", flush=True)
                    result = infra.run(
                        [
                            sys.executable,
                            "-m",
                            "pytest",
                            "-c",
                            str(ROOT / "tests/ui/pytest.ini"),
                            "-q",
                            "--tb=no",
                            f"--junitxml={raw_junit}",
                            str(ROOT / "tests/ui"),
                        ],
                        env=environment,
                        timeout=args.timeout * len(manifest),
                    )
                (mode_dir / "console.log").write_text(
                    "pytest_exit=" + str(result.returncode) + "\n", encoding="utf-8",
                )
                print(
                    f"[{mode}] pytest exit={result.returncode}; browser report saved",
                    flush=True,
                )
                if not raw_junit.is_file():
                    raise infra.RunnerError("UI_JUNIT_MISSING")
                actual = outcomes(raw_junit)
                raw_junit.unlink()
                safe_xml = ET.Element("testsuite")
                for case in actual:
                    item = ET.SubElement(
                        safe_xml,
                        "testcase",
                        name=case["name"],
                        classname=case["class"] or "ui",
                    )
                    if case["status"] != "passed":
                        ET.SubElement(
                            item,
                            "skipped" if case["status"] == "blocked" else "failure",
                            message="Details withheld to protect document and credential data",
                        )
                ET.ElementTree(safe_xml).write(
                    junit, encoding="utf-8", xml_declaration=True,
                )
                if len(actual) != len(manifest) or {
                    case["name"] for case in actual
                } != {case.rsplit("::", 1)[-1] for case in manifest}:
                    raise infra.RunnerError("UI_REQUIRED_TESTS_NOT_EXECUTED")
                summary["scenarios"] = [
                    case for case in summary["scenarios"] if case["mode"] != mode
                ]
                summary["scenarios"].extend({**case, "mode": mode} for case in actual)
                if result.returncode or any(
                    case["status"] != "passed" for case in actual
                ):
                    status = status or result.returncode or 1
                # Each mode gets fresh volumes, users, corpus and index.
                infra.audit_config(config, project)
                infra.verify_volume_ownership(config, project, environment)
                infra.checked(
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
                up = False
                summary["cleanup"] = "completed"
        except (infra.RunnerError, ValueError, KeyError, ET.ParseError) as error:
            summary["blockers"].append(
                error.code
                if isinstance(error, infra.RunnerError)
                else type(error).__name__,
            )
            status = 2
        except KeyboardInterrupt:
            summary["blockers"].append("INTERRUPTED")
            status = 130
        finally:
            if up:
                try:
                    infra.audit_config(config, project)
                    infra.verify_volume_ownership(config, project, environment)
                    infra.checked(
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
                except (infra.RunnerError, ValueError):
                    summary["blockers"].append("UI_CLEANUP_FAILED")
                    summary["cleanup"] = "failed"
                    status = status or 2
            if built:
                try:
                    infra.checked(["docker", "image", "rm", image], env=environment)
                except infra.RunnerError:
                    summary["blockers"].append("UI_IMAGE_CLEANUP_FAILED")
                    status = status or 2
            summary.update(
                exit_code=status,
                duration_seconds=round(time.monotonic() - started, 3),
            )
            report(directory, summary)
    print(f"[{'PASS' if status == 0 else 'FAIL'}] TEST-03: {directory}", flush=True)
    for blocker in summary["blockers"]:
        print("[BLOCK] " + blocker, flush=True)
    print(
        f"passed={summary['passed']} failed={summary['failed']} blocked={summary['blocked']}",
        flush=True,
    )
    return status


if __name__ == "__main__":
    raise SystemExit(main())
