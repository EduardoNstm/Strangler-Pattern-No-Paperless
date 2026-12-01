"""Fixtures compartilhadas para os testes de Contrato e E2E (Lab Semana 8)."""
# ruff: noqa: INP001

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytest_plugins = ["observability"]  # logs estruturados e métricas da execução

TESTS_ROOT = Path(__file__).resolve().parent
PAPERLESS_ROOT = TESTS_ROOT.parent.parent
COMPOSE_FILE = PAPERLESS_ROOT / "docker/compose/docker-compose.ocr-poc-integration.yml"
SEARCH_COMPOSE_FILE = PAPERLESS_ROOT / "docker/compose/docker-compose.search-integration.yml"
ENV_FILE = Path(os.environ.get("PAPERLESS_POC_ENV_FILE") or (PAPERLESS_ROOT / ".env.ocr-poc"))
SEARCH_ENV_FILE = Path(
    os.environ.get("PAPERLESS_SEARCH_ENV_FILE")
    or (PAPERLESS_ROOT / ".env.search-integration"),
)

DEFAULT_BASE_URL = os.environ.get("PAPERLESS_URL", "http://127.0.0.1:18000").rstrip("/")
DEFAULT_E2E_USER = os.environ.get("PAPERLESS_E2E_USER", "e2e_ocr_user")
DEFAULT_E2E_PASSWORD = os.environ.get("PAPERLESS_E2E_PASSWORD", "E2eOcrPass2026!")
DEFAULT_VIEWER_USER = os.environ.get("PAPERLESS_E2E_VIEWER_USER", "e2e_search_viewer")
DEFAULT_VIEWER_PASSWORD = os.environ.get(
    "PAPERLESS_E2E_VIEWER_PASSWORD",
    "E2eViewerPass2026!",
)


def _compose_base_args() -> list[str]:
    args = [
        "docker",
        "compose",
        "--env-file",
        str(ENV_FILE),
        "-f",
        str(COMPOSE_FILE),
    ]
    if SEARCH_ENV_FILE.exists() and SEARCH_COMPOSE_FILE.exists():
        args.extend(
            [
                "--env-file",
                str(SEARCH_ENV_FILE),
                "-f",
                str(SEARCH_COMPOSE_FILE),
            ],
        )
    return args


def run_compose(
    *args: str,
    timeout: int = 60,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [*_compose_base_args(), *args]
    return subprocess.run(
        cmd,
        cwd=PAPERLESS_ROOT,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )


def has_compose_service(service: str) -> bool:
    """Retorna True se o serviço informado estiver em execução no Compose atual."""
    proc = run_compose("ps", "--services", "--status", "running", timeout=20)
    if proc.returncode != 0:
        return False
    running = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    return service in running


def run_compose_python(
    service: str,
    script_path: Path,
    *,
    manage_shell: bool = False,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Executa um arquivo .py dentro de um container via stdin."""
    exec_args = (
        ("exec", "-T", service, "python3", "manage.py", "shell")
        if manage_shell
        else ("exec", "-T", service, "python", "-")
    )
    return run_compose(
        *exec_args,
        timeout=timeout,
        stdin_text=script_path.read_text(encoding="utf-8"),
    )


def ensure_e2e_user(
    username: str,
    password: str,
    *,
    is_superuser: bool = True,
) -> dict[str, str]:
    script = (
        "import json; "
        "from django.contrib.auth import get_user_model; "
        "from django.contrib.auth.models import Permission; "
        "User = get_user_model(); "
        f"u, created = User.objects.get_or_create(username={username!r}, defaults={{'is_staff': {is_superuser!r}, 'is_superuser': {is_superuser!r}}}); "
        f"u.set_password({password!r}); "
        f"u.is_staff = {is_superuser!r}; u.is_superuser = {is_superuser!r}; u.is_active = True; u.save(); "
        "perm = Permission.objects.filter(content_type__app_label='documents', codename='view_document').first(); "
        "u.user_permissions.add(perm) if (perm and not u.is_superuser) else None; "
        "print(json.dumps({'username': u.username, 'created': created}))"
    )
    proc = run_compose(
        "exec",
        "-T",
        "paperless",
        "python3",
        "manage.py",
        "shell",
        "-c",
        script,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Falha ao garantir usuario E2E no container paperless: {proc.stderr or proc.stdout}",
        )
    return {"username": username, "password": password}


@pytest.fixture(scope="session")
def paperless_url() -> str:
    return DEFAULT_BASE_URL


@pytest.fixture(scope="session")
def e2e_credentials() -> dict[str, str]:
    return ensure_e2e_user(DEFAULT_E2E_USER, DEFAULT_E2E_PASSWORD, is_superuser=True)


@pytest.fixture(scope="session")
def e2e_viewer_credentials() -> dict[str, str]:
    return ensure_e2e_user(
        DEFAULT_VIEWER_USER,
        DEFAULT_VIEWER_PASSWORD,
        is_superuser=False,
    )


@pytest.fixture(scope="session")
def ocr_dev_token() -> str:
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("OCR_MOCK_DEV_TOKEN="):
                return line.split("=", 1)[1].strip()
    return os.environ.get("OCR_MOCK_DEV_TOKEN", "")
