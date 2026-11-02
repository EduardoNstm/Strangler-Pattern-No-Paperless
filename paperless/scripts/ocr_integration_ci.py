"""Paperless CI checkout, focused checks and public execution metadata."""
# ruff: noqa: INP001, T201

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker/compose/docker-compose.ocr-poc-integration.yml"
BASE_IMAGE = "ghcr.io/paperless-ngx/paperless-ngx:3.3.1@sha256:cb91bfb468e63025a9d10c01b54c33665113668eee61b490db96de19b860b9c4"
BROKER_IMAGE = "docker.io/valkey/valkey:9-alpine@sha256:48332870af354a799964c0012ae1194a0bf2bf894eb508f945810596dc2d8d11"
DB_IMAGE = "docker.io/postgres:16-alpine@sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685"


class ConfigurationError(Exception):
    """Only controlled messages may reach CI logs/artifacts."""


def checked(args, env, *, timeout=120, capture=True):
    result = subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        check=False,
        timeout=timeout,
        capture_output=capture,
        text=True,
        encoding="utf-8",
    )
    if result.returncode:
        raise ConfigurationError(
            "Comando de infraestrutura falhou; confira ferramentas, rede e a permissão CI_JOB_TOKEN entre projetos.",
        )
    return result.stdout.strip() if capture else ""


def checkout_ocr(target: Path, env: dict[str, str]) -> str:
    revision = env.get("OCR_CI_REVISION", "")
    if not re.fullmatch(r"[0-9a-fA-F]{40}", revision):
        raise ConfigurationError(
            "OCR_CI_REVISION deve ser um SHA completo de 40 caracteres; branches e defaults implícitos não são aceitos.",
        )
    url = env.get("OCR_CI_REPOSITORY_URL", "")
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.path.endswith(".git")
            and not (
                parsed.username or parsed.password or parsed.query or parsed.fragment
            )
        )
        if not valid:
            raise ValueError
        if env.get("CI_JOB_TOKEN"):
            server = urlsplit(env.get("CI_SERVER_URL", ""))
            if (parsed.hostname, parsed.port) != (
                server.hostname,
                server.port,
            ) or server.scheme != "https":
                raise ValueError
    except ValueError:
        raise ConfigurationError(
            "OCR_CI_REPOSITORY_URL deve ser HTTPS .git sem credenciais, no mesmo servidor do CI_JOB_TOKEN.",
        ) from None
    if target.exists():
        raise ConfigurationError(
            "O destino OCR já existe; é necessário um diretório exclusivo do job.",
        )

    git_env = {
        key: value
        for key, value in env.items()
        if not key.startswith(("GIT_TRACE", "GIT_CONFIG_"))
        and key not in {"GIT_CURL_VERBOSE", "GIT_ASKPASS", "SSH_ASKPASS"}
    }
    git_env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
    )
    with tempfile.TemporaryDirectory(prefix="ocr-askpass-") as directory:
        askpass = Path(directory) / "askpass.sh"
        askpass.write_text(
            '#!/usr/bin/env bash\ncase "$1" in\n'
            '  *Username*) printf "%s\\n" gitlab-ci-token ;;\n'
            '  *Password*) printf "%s\\n" "${CI_JOB_TOKEN:-}" ;;\n'
            "  *) exit 1 ;;\nesac\n",
            encoding="utf-8",
            newline="\n",
        )
        askpass.chmod(0o700)
        git_env["GIT_ASKPASS"] = askpass.as_posix()
        git = ["git", "-c", "credential.helper=", "-c", "http.followRedirects=false"]
        checked([*git, "init", "--quiet", str(target)], git_env)
        checked(
            [
                *git,
                "-C",
                str(target),
                "fetch",
                "--quiet",
                "--no-tags",
                "--depth=1",
                url,
                revision,
            ],
            git_env,
            timeout=300,
        )
        resolved = checked(
            [*git, "-C", str(target), "rev-parse", "FETCH_HEAD^{commit}"],
            git_env,
        )
        if resolved != revision.lower():
            raise ConfigurationError("SHA OCR resolvido diverge de OCR_CI_REVISION.")
        checked(
            [*git, "-C", str(target), "checkout", "--quiet", "--detach", resolved],
            git_env,
        )
    print(f"[PASS] OCR SHA={resolved}", flush=True)
    return resolved


def environment() -> dict[str, str]:
    env = os.environ.copy()
    identity = "-".join(
        env.get(name, "") for name in ("CI_PROJECT_ID", "CI_PIPELINE_ID", "CI_JOB_ID")
    )
    if not re.fullmatch(r"\d+-\d+-\d+", identity):
        raise ConfigurationError(
            "Execute no GitLab CI com IDs de projeto, pipeline e job disponíveis.",
        )
    project = f"pl-ocr-{identity}"
    if len(project) > 60:
        raise ConfigurationError(
            "Identificador do projeto excede o limite do runner OCR.",
        )
    work = ROOT / ".ci" / project
    reports = ROOT / "tmp/test-results" / env["CI_JOB_ID"]
    work.mkdir(parents=True, exist_ok=False)
    reports.mkdir(parents=True, exist_ok=True)
    config = work / "paperless.conf"
    config.touch()
    env.update(
        CI="true",
        PAPERLESS_REPO=str(ROOT),
        OCR_REPO=str(work / "ocr"),
        OCR_ENGINE=env.get("OCR_ENGINE", "mock"),
        PAPERLESS_OCR_POC_PROJECT_NAME=project,
        PAPERLESS_OCR_POC_VOLUME_NAMESPACE=f"{project}-v2",
        PAPERLESS_OCR_POC_HOST_PORT="0",
        PAPERLESS_OCR_POC_URL="http://127.0.0.1:8000",
        PAPERLESS_OCR_POC_BASE_IMAGE=BASE_IMAGE,
        PAPERLESS_OCR_POC_DB_PASSWORD=secrets.token_urlsafe(48),
        PAPERLESS_OCR_POC_SECRET_KEY=secrets.token_urlsafe(48),
        OCR_MOCK_DEV_TOKEN=secrets.token_urlsafe(48),
        OCR_E2E_TIMEOUT_SECONDS=env.get("OCR_E2E_TIMEOUT_SECONDS", "360"),
        OCR_REPORTS_DIR=str(reports),
        OCR_UV_CACHE_DIR=str(ROOT / ".cache/uv"),
        UV_CACHE_DIR=str(ROOT / ".cache/uv"),
        UV_PROJECT_ENVIRONMENT=str(work / "venv"),
        UV_PYTHON="3.14.8",
        UV_PYTHON_DOWNLOADS="never",
        UV_NO_PROGRESS="1",
        UV_NO_DEFAULT_GROUPS="true",
        PYTHONDONTWRITEBYTECODE="1",
        PAPERLESS_CONFIGURATION_PATH=str(config),
        PAPERLESS_SECRET_KEY=secrets.token_urlsafe(48),
        PAPERLESS_DBENGINE="sqlite",
        PAPERLESS_DB_OPTIONS="",
        PAPERLESS_DISABLE_DBHANDLER="true",
        PAPERLESS_CACHE_BACKEND="django.core.cache.backends.locmem.LocMemCache",
        PAPERLESS_CHANNELS_BACKEND="channels.layers.InMemoryChannelLayer",
    )
    for name, child in (
        ("PAPERLESS_DATA_DIR", "data"),
        ("PAPERLESS_LOGGING_DIR", "log"),
        ("PAPERLESS_MEDIA_ROOT", "media"),
        ("PAPERLESS_CONSUMPTION_DIR", "consume"),
        ("PAPERLESS_SCRATCH_DIR", "scratch"),
    ):
        path = work / child
        path.mkdir()
        env[name] = str(path)
    return env


def compose_check(env):
    # Config contains secrets: keep it in memory and send only to OCR's validator.
    config = checked(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--project-name",
            env["PAPERLESS_OCR_POC_PROJECT_NAME"],
            "-f",
            str(COMPOSE),
            "config",
            "--format",
            "json",
        ],
        env,
    )
    result = subprocess.run(
        [
            sys.executable,
            str(Path(env["OCR_REPO"]) / "scripts/ocr_test_support.py"),
            "compose-check",
            env["OCR_ENGINE"],
            env["PAPERLESS_OCR_POC_PROJECT_NAME"],
            env["PAPERLESS_OCR_POC_VOLUME_NAMESPACE"],
        ],
        input=config,
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    if result.returncode:
        raise ConfigurationError(
            "Configuração Compose inválida; confira contextos, motor, projeto e namespace.",
        )
    print("[PASS] Configuração Compose validada; valores omitidos.", flush=True)


def check_toolchain(env):
    try:
        version = checked(["uv", "--version"], env)
    except (ConfigurationError, OSError, subprocess.TimeoutExpired):
        raise ConfigurationError("Pré-requisito uv: requerido 0.11.11; observado indisponível.") from None
    if not re.match(r"^uv 0\.11\.11(?:\s|$)", version):
        raise ConfigurationError(
            f"Pré-requisito uv: requerido 0.11.11; observado {version[:100]}.",
        )
    try:
        interpreter = checked(["uv", "python", "find", "3.14.8"], env)
        observed = checked([interpreter, "-c", "import platform; print(platform.python_version())"], env)
    except (ConfigurationError, OSError):
        raise ConfigurationError("Pré-requisito Python: requerido 3.14.8; observado indisponível (downloads desabilitados).") from None
    if observed != "3.14.8":
        raise ConfigurationError(f"Pré-requisito Python: requerido 3.14.8; observado {observed[:100]}.")


def focused(env):
    check_toolchain(env)
    ocr = Path(env["OCR_REPO"])
    env["PYTHONPATH"] = os.pathsep.join((str(ocr / "scripts"), str(ROOT / "src")))
    report = str(Path(env["OCR_REPORTS_DIR"]) / "focused/junit.xml")
    command = [
        "uv",
        "run",
        "--frozen",
        "--project",
        str(ROOT),
        "--group",
        "testing",
        "python",
        "-m",
        "pytest",
        "-c",
        str(ROOT / "scripts/ocr-focused-pytest.ini"),
        "-p",
        "ocr_test_support",
        "--ocr-junit",
        report,
        "--tb=short",
        "--color=no",
        "-v",
        str(ROOT / "src/documents/tests/test_consumer.py") + "::TestConsumerACL",
        str(ROOT / "src/documents/tests/test_ocr_permissions.py"),
        str(ROOT / "src/paperless/tests/test_ocr_config.py"),
        str(ROOT / "src/paperless/tests/test_remote_ocr_config.py"),
        str(ROOT / "scripts/tests"),
    ]
    result = subprocess.run(command, cwd=ROOT, env=env, check=False, timeout=1800)
    return result.returncode


def junit_counts(root):
    if root.tag == "testsuite":
        return {name: int(root.get(name, "0")) for name in ("tests", "failures", "errors", "skipped")}
    if root.tag != "testsuites":
        raise ConfigurationError("Raiz de relatório JUnit inválida.")
    counts = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    for child in root:
        for name, value in junit_counts(child).items():
            counts[name] += value
    return counts


def write_result(env, job, status, duration, commits, stage="unknown"):
    reports = Path(env["OCR_REPORTS_DIR"])
    images = {"paperless_base": BASE_IMAGE, "broker": BROKER_IMAGE, "db": DB_IMAGE}
    runner_results = []
    for path in reports.glob("run-*/integration/summary.json"):
        result = json.loads(path.read_text(encoding="utf-8"))
        images.update(result.get("images", {}))
        runner_results.append({"path": path.relative_to(reports).as_posix(), **{
            key: result.get(key) for key in ("stage", "exit_code", "selected_targets", "collected", "tests_executed", "target_results")
        }})
        if not status and result.get("exit_code"):
            status = result["exit_code"]
    summary = {
        "job": job,
        "stage": stage,
        "duration_seconds": round(duration, 3),
        **commits,
        "engine": env["OCR_ENGINE"],
        "project": env["PAPERLESS_OCR_POC_PROJECT_NAME"],
        "namespace": env["PAPERLESS_OCR_POC_VOLUME_NAMESPACE"],
        "images": images,
        "runner_results": runner_results,
    }
    summary["test_reports"] = []
    # The synthetic CI infrastructure case is deliberately excluded here.
    for report in sorted([*reports.glob("focused/junit.xml"), *reports.glob("run-*/integration/junit.xml")]):
        suite = ET.parse(report).getroot()
        observed = junit_counts(suite)
        cases = list(suite.iter("testcase"))
        executed = (sum(not case.get("name", "").endswith(".collection") for case in cases)
                    if cases else int(suite.get("collected", str(observed["tests"]))))
        summary["test_reports"].append(
            {
                "path": report.relative_to(reports).as_posix(),
                **observed,
                "collected": int(suite.get("collected", str(observed["tests"]))),
                "executed": executed,
            },
        )
    counts = summary["test_reports"]
    summary["tests_executed"] = sum(item["executed"] for item in counts)
    if not status and job != "compose" and (
        not counts or any(item["tests"] == 0 or item["failures"] or item["errors"] for item in counts)
        or (env["OCR_ENGINE"] == "tesseract" and any(item["skipped"] for item in counts))
    ):
        status = 2
        summary["stage"] = "test-reports"
    summary["exit_code"] = status
    summary["infrastructure_report"] = "ci-junit.xml"
    (reports / "ci-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n",
        encoding="utf-8",
    )
    suite = ET.Element(
        "testsuite",
        name="paperless-infra",
        tests="1",
        failures=str(int(status != 0)),
    )
    case = ET.SubElement(
        suite,
        "testcase",
        classname="infra",
        name=job,
        time=str(round(duration, 3)),
    )
    if status:
        ET.SubElement(
            case,
            "failure",
            message="Infraestrutura/testes falharam; confira o console controlado do job.",
        )
    ET.ElementTree(suite).write(
        reports / "ci-junit.xml",
        encoding="utf-8",
        xml_declaration=True,
    )
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=("compose", "focused", "integration"))
    args = parser.parse_args()
    started = time.monotonic()
    env = None
    status = 2
    stage = "environment"
    commits = {"paperless_commit": "unavailable", "ocr_commit": "unavailable"}
    try:
        env = environment()
        stage = "checkout"
        commits["paperless_commit"] = checked(["git", "rev-parse", "HEAD"], env)
        if commits["paperless_commit"] != env.get("CI_COMMIT_SHA"):
            raise ConfigurationError(
                "O checkout Paperless diverge do SHA deste pipeline.",
            )
        commits["ocr_commit"] = checkout_ocr(Path(env["OCR_REPO"]), env)
        for required in ("scripts/test-ocr.sh", "scripts/ocr_test_support.py"):
            if not (Path(env["OCR_REPO"]) / required).is_file():
                raise ConfigurationError(
                    "Dependência INFRA-02 do OCR ausente na revisão fixada: runner/relatórios não disponíveis.",
                )
        print(f"[INFO] Paperless SHA={commits['paperless_commit']}", flush=True)
        if args.job == "compose":
            stage = "toolchain"
            check_toolchain(env)
            stage = "compose"
            compose_check(env)
            status = 0
        elif args.job == "focused":
            stage = "focused"
            status = focused(env)
        else:
            stage = "toolchain"
            check_toolchain(env)
            stage = "integration"
            result = subprocess.run(
                ["bash", str(ROOT / "scripts/test-ocr-integration.sh")],
                env=env,
                cwd=ROOT,
                check=False,
            )
            status = result.returncode
    except ConfigurationError as error:
        print(f"[FAIL] {error}", file=sys.stderr)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        print(
            "[FAIL] Ferramenta/recurso indisponível ou prazo externo excedido; execução não validada.",
            file=sys.stderr,
        )
    finally:
        if env is not None:
            try:
                status = write_result(env, args.job, status, time.monotonic() - started, commits, stage)
            except (ConfigurationError, OSError, ValueError, KeyError, ET.ParseError):
                print(
                    "[FAIL] Não foi possível concluir os artifacts controlados.",
                    file=sys.stderr,
                )
                if status == 0:
                    status = 2
    return status


if __name__ == "__main__":
    raise SystemExit(main())
