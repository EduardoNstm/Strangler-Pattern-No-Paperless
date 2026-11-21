"""Testes de contrato entre o monólito Paperless-ngx (ACL) e o microsserviço OCR."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import run_compose_python

PROBES_DIR = Path(__file__).resolve().parent / "probes"


def test_ocr_service_health_contract() -> None:
    """Valida schema e campos obrigatórios do endpoint /health do microsserviço OCR."""
    proc = run_compose_python("ocr-mock", PROBES_DIR / "ocr_health_probe.py")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    result = json.loads(proc.stdout.strip())
    body = result["body"]

    assert result["status_code"] == 200
    assert set(body.keys()) == {
        "status",
        "ready",
        "engine",
        "engine_version",
        "contract_version",
    }
    assert body["status"] == "ok"
    assert body["ready"] is True
    assert body["engine"] in {"ocr-mock", "ocrmypdf-tesseract"}
    assert isinstance(body["engine_version"], str) and body["engine_version"]
    assert body["contract_version"] == "1"


def test_ocr_service_rejects_unauthenticated_job_creation() -> None:
    """Valida que POST /v1/ocr-jobs exige Bearer token conforme contrato OpenAPI."""
    proc = run_compose_python("ocr-mock", PROBES_DIR / "ocr_auth_probe.py")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    result = json.loads(proc.stdout.strip())
    assert result["status_code"] in {401, 403}


def test_paperless_acl_routing_contract() -> None:
    """Valida compatibilidade de roteamento entre RasterisedDocumentParser e paperless-ocr-acl."""
    proc = run_compose_python(
        "paperless",
        PROBES_DIR / "acl_routing_probe.py",
        manage_shell=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    # manage.py shell pode emitir banner antes do JSON; pegamos a última linha JSON
    last_line = [line for line in proc.stdout.splitlines() if line.strip().startswith("{")][-1]
    data = json.loads(last_line)
    assert data["remote_allowed"] is True
    for mime in ("application/pdf", "image/png", "image/jpeg"):
        assert data["decisions"][mime] == "Paperless OCR ACL PoC"
