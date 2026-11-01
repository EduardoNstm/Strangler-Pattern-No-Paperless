from __future__ import annotations

import base64
import hashlib
import math
import os
import re
import struct
import subprocess
import sys
import uuid
import zlib
from pathlib import Path

import pytest


ROOT_DIR = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT_DIR / "docker/compose/docker-compose.ocr-poc-integration.yml"
COMPOSE_PROJECT = os.environ.get(
    "PAPERLESS_OCR_POC_PROJECT_NAME",
    "paperless-ocr-poc-integration",
)
if os.environ.get("OCR_ENGINE", "mock") != "mock":
    raise pytest.UsageError(
        "Este E2E é exclusivo do mock; Tesseract exige o cenário real da TEST-01, ainda ausente.",
    )
assert os.environ.get("OCR_REPO"), "Defina OCR_REPO para o checkout independente do OCR"
OCR_REPO = Path(os.environ["OCR_REPO"]).expanduser().resolve()
MOCK_DIR = OCR_REPO / "services/ocr-mock"
E2E_HELPER = ROOT_DIR / "tests/integration/support/ocr_e2e_worker.py"
assert OCR_REPO.is_dir(), "Defina OCR_REPO para o checkout independente do OCR"
sys.path.insert(0, str(MOCK_DIR))
import server as ocr_mock_server  # noqa: E402


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    checksum = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)


def _make_png(seed: bytes) -> bytes:
    width = height = 16
    digest = hashlib.sha256(seed).digest()
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            offset = (x * 3 + y * 7) % (len(digest) - 2)
            raw.extend(digest[offset : offset + 3])
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw)))
        + _png_chunk(b"IEND", b"")
    )


def _compose_environment() -> dict[str, str]:
    """Supply only Compose interpolation defaults for read/exec operations.

    The runner never performs `up`, `create`, or `restart`; these values are
    not sent to existing containers and never replace their runtime secrets.
    """
    result = os.environ.copy()
    for name in (
        "PAPERLESS_OCR_POC_DB_PASSWORD",
        "PAPERLESS_OCR_POC_SECRET_KEY",
        "OCR_MOCK_DEV_TOKEN",
    ):
        result.setdefault(name, "compose-cli-interpolation-only")
    return result


@pytest.fixture(scope="session")
def integration_compose() -> tuple[list[str], dict[str, str]]:
    """Point every Docker interaction at the dedicated integration project."""
    assert COMPOSE_FILE.is_file(), f"Compose isolado ausente: {COMPOSE_FILE}"
    command = [
        "docker",
        "compose",
        "--env-file",
        os.devnull,
        "--project-name",
        COMPOSE_PROJECT,
        "-f",
        str(COMPOSE_FILE),
    ]
    env = _compose_environment()
    state = subprocess.run(
        [*command, "ps", "--services", "--filter", "status=running"],
        cwd=ROOT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert state.returncode == 0, f"Compose integration indisponível: {state.stderr.strip()}"
    running = set(state.stdout.splitlines())
    required = {"paperless", "db", "broker", "ocr-mock"}
    assert required <= running, (
        "serviços do Compose integration não estão em execução; "
        f"ausentes={','.join(sorted(required - running))}"
    )
    return command, env


@pytest.fixture(scope="session")
def e2e_timeout_seconds() -> float:
    timeout = float(os.environ.get("OCR_E2E_TIMEOUT_SECONDS", "360"))
    assert math.isfinite(timeout) and timeout > 0, "OCR_E2E_TIMEOUT_SECONDS deve ser finito e positivo"
    return timeout


@pytest.fixture()
def e2e_document() -> dict[str, str]:
    """Create a unique valid image fixture for the real HTTP upload."""
    filename = f"ocr-acl-e2e-{uuid.uuid4().hex}.png"
    image = _make_png(uuid.uuid4().bytes)
    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    return {"filename": filename, "png_base64": base64.b64encode(image).decode("ascii")}


@pytest.fixture()
def e2e_authentication() -> dict[str, str]:
    """Create a one-run identity; values are passed privately to the container."""
    username = f"ocr-e2e-{uuid.uuid4().hex}"
    password = uuid.uuid4().hex + uuid.uuid4().hex
    return {"username": username, "password": password}


@pytest.fixture()
def e2e_run(
    integration_compose: tuple[list[str], dict[str, str]],
    e2e_timeout_seconds: float,
    e2e_document: dict[str, str],
    e2e_authentication: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Invoke the Django/ORM half inside Paperless; upload remains HTTPX/HTTP."""
    command, env = integration_compose
    env = env.copy()
    env.update(
        {
            "OCR_E2E_EXPECTED_ARCHIVE_SHA256": ocr_mock_server.PDF_SHA256,
            "OCR_E2E_TIMEOUT_SECONDS": str(e2e_timeout_seconds),
            "OCR_E2E_FILENAME": e2e_document["filename"],
            "OCR_E2E_PNG_BASE64": e2e_document["png_base64"],
            "OCR_E2E_USERNAME": e2e_authentication["username"],
            "OCR_E2E_PASSWORD": e2e_authentication["password"],
        },
    )
    margin = float(os.environ.get("OCR_E2E_PROCESS_MARGIN_SECONDS", "90"))
    assert math.isfinite(margin) and margin > 0, "Margem externa deve ser finita e positiva"
    docker_exec = [
        *command,
        "exec",
        "-T",
        "-e",
        "OCR_E2E_EXPECTED_ARCHIVE_SHA256",
        "-e",
        "OCR_E2E_TIMEOUT_SECONDS",
        "-e",
        "OCR_E2E_FILENAME",
        "-e",
        "OCR_E2E_PNG_BASE64",
        "-e",
        "OCR_E2E_USERNAME",
        "-e",
        "OCR_E2E_PASSWORD",
        "paperless",
        "python3",
        "-",
    ]
    try:
        return subprocess.run(
            docker_exec,
            cwd=ROOT_DIR,
            env=env,
            input=E2E_HELPER.read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
            check=False,
            timeout=e2e_timeout_seconds + margin,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(
            f"E2E excedeu timeout configurado de {e2e_timeout_seconds:g}s "
            f"(+ margem do runner): {exc.stdout or ''}",
        )


def test_upload_is_processed_by_acl_mock_and_searchable(
    e2e_run: subprocess.CompletedProcess[str],
    integration_compose: tuple[list[str], dict[str, str]],
) -> None:
    """One pytest case verifies the complete HTTP→Celery→ACL→Mock→search flow."""
    output = e2e_run.stdout
    if output:
        print(output, end="")
    if e2e_run.stderr:
        print(e2e_run.stderr, file=sys.stderr, end="")
    assert e2e_run.returncode == 0, "rotina E2E no Paperless reportou falha"

    task_match = re.search(r"(?m)^TASK_ID=(\S+)$", output)
    document_match = re.search(r"(?m)^DOCUMENT_ID=(\d+)$", output)
    assert task_match, "E2E não registrou o Task ID retornado pela API"
    assert document_match, "E2E não registrou o Document ID persistido"
    task_id = task_match.group(1)
    document_id = document_match.group(1)
    print(f"[PASS] E2E task Celery: {task_id}")
    print(f"[PASS] E2E documento persistido: {document_id}")

    expected_stages = (
        "serviços disponíveis",
        "autenticação temporária preparada",
        "upload pela API HTTP real",
        "task Celery concluída",
        "documento persistido",
        "busca pela API HTTP",
    )
    for stage in expected_stages:
        assert f"[PASS] E2E {stage}" in output, f"etapa não confirmada: {stage}"
    assert "OCR_ACL_ENABLED=True" in output

    command, env = integration_compose
    logs = subprocess.run(
        [*command, "logs", "--no-color", "--since", "10m", "paperless"],
        cwd=ROOT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert logs.returncode == 0, "não foi possível consultar logs do worker Paperless"
    acl_event = next(
        (
            line
            for line in logs.stdout.splitlines()
            if '"event":"ocr_acl_parse"' in line
            and f'"correlation_id":"{task_id}"' in line
        ),
        None,
    )
    assert acl_event is not None, "nenhum evento da ACL correlacionado à task foi encontrado"
    assert '"status":"completed"' in acl_event, "evento ACL não concluiu com status completed"
    mock_logs = subprocess.run(
        [*command, "logs", "--no-color", "--since", "10m", "ocr-mock"],
        cwd=ROOT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert mock_logs.returncode == 0, "não foi possível consultar logs do OCR Mock"
    mock_submission = next(
        (
            line
            for line in mock_logs.stdout.splitlines()
            if '"event":"http_access"' in line
            and f'"correlation_id":"{task_id}"' in line
            and '"route":"/v1/ocr-jobs"' in line
            and '"status":202' in line
        ),
        None,
    )
    assert mock_submission is not None, "submissão ao OCR Mock não correlacionou com a task"
    print("[PASS] E2E evento ACL completed correlacionado à task")
    print("[PASS] E2E submissão OCR Mock correlacionada; texto e PDF persistidos vieram do mock")
