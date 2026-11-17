"""Fixtures compartilhadas para os testes de Contrato e E2E (Lab Semana 8)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
PAPERLESS_ROOT = TESTS_ROOT.parent.parent
COMPOSE_FILE = PAPERLESS_ROOT / "docker/compose/docker-compose.ocr-poc-integration.yml"
ENV_FILE = PAPERLESS_ROOT / ".env.ocr-poc"

DEFAULT_BASE_URL = os.environ.get("PAPERLESS_URL", "http://127.0.0.1:18000").rstrip("/")
DEFAULT_E2E_USER = os.environ.get("PAPERLESS_E2E_USER", "e2e_ocr_user")
DEFAULT_E2E_PASSWORD = os.environ.get("PAPERLESS_E2E_PASSWORD", "E2eOcrPass2026!")


def run_compose(
    *args: str,
    timeout: int = 60,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        "docker",
        "compose",
        "--env-file",
        str(ENV_FILE),
        "-f",
        str(COMPOSE_FILE),
        *args,
    ]
    return subprocess.run(
        cmd,
        cwd=PAPERLESS_ROOT,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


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


def ensure_e2e_user(username: str, password: str) -> dict[str, str]:
    script = (
        "import json; "
        "from django.contrib.auth import get_user_model; "
        "User = get_user_model(); "
        f"u, created = User.objects.get_or_create(username={username!r}, defaults={{'is_staff': True, 'is_superuser': True}}); "
        f"u.set_password({password!r}); "
        "u.is_staff = True; u.is_superuser = True; u.is_active = True; u.save(); "
        "print(json.dumps({'username': u.username, 'created': created}))"
    )
    proc = run_compose("exec", "-T", "paperless", "python3", "manage.py", "shell", "-c", script)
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
    return ensure_e2e_user(DEFAULT_E2E_USER, DEFAULT_E2E_PASSWORD)


@pytest.fixture(scope="session")
def ocr_dev_token() -> str:
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("OCR_MOCK_DEV_TOKEN="):
                return line.split("=", 1)[1].strip()
    return os.environ.get("OCR_MOCK_DEV_TOKEN", "")
