# ruff: noqa: INP001
"""Deterministic mock assertions, run via stdin in Paperless."""

from __future__ import annotations

import hashlib
import os

import httpx
from ocr_e2e_runtime import authenticated_client
from ocr_e2e_runtime import bootstrap
from ocr_e2e_runtime import check
from ocr_e2e_runtime import document_for_task
from ocr_e2e_runtime import passed
from ocr_e2e_runtime import png_from_environment
from ocr_e2e_runtime import result
from ocr_e2e_runtime import search
from ocr_e2e_runtime import services_available
from ocr_e2e_runtime import stage
from ocr_e2e_runtime import upload
from ocr_e2e_runtime import wait_for_task


def validate_mock_health(payload):
    assert isinstance(payload, dict), "INVALID_MOCK_HEALTH"
    assert payload.get("status") == "ok", "MOCK_UNAVAILABLE"
    if "ready" in payload:
        assert payload["ready"] is True, "MOCK_NOT_READY"
    assert payload.get("engine") == "ocr-mock", "MOCK_ENGINE_MISMATCH"


def main():
    bootstrap()
    stage("prerequisites_mock")
    services_available()
    with httpx.Client(timeout=3, trust_env=False) as health_client:
        response = health_client.get("http://ocr-mock:8080/health")
        check(response.status_code == 200, "MOCK_HEALTH_HTTP_FAILED")
        validate_mock_health(response.json())
    passed("serviços disponíveis; OCR_ACL_ENABLED=True; motor mock")
    with authenticated_client() as client:
        task = wait_for_task(upload(client, png_from_environment()))
        document = document_for_task(task)
        check(document.content == "OCR mock result", "MOCK_CONTENT_MISMATCH")
        check(
            hashlib.sha256(document.archive_path.read_bytes()).hexdigest()
            == os.environ["OCR_E2E_EXPECTED_ARCHIVE_SHA256"],
            "MOCK_ARCHIVE_MISMATCH",
        )
        passed("documento persistido; conteúdo e PDF determinísticos conferidos")
        search(client, document.pk, "OCR mock result")
        result()
