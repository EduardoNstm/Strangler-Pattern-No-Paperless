# ruff: noqa: INP001
"""Explicit real HTTP → Celery → ACL → Tesseract → archive/search scenario."""

from __future__ import annotations

import json
import re
import uuid

from support.ocr_e2e_harness import compose_run
from support.ocr_e2e_harness import correlated_events
from support.ocr_e2e_harness import require
from support.ocr_e2e_harness import run_worker


def real_operation(acl, remote, result):
    context = {
        key: result.get(key) for key in ("task_id", "document_id", "operation_id")
    }
    operation = acl.get("operation_id")
    require(
        isinstance(operation, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", operation),
        "DEV04_OPERATION_ID_REQUIRED",
        **context,
    )
    context["operation_id"] = operation
    completed = [
        event
        for event in remote
        if event.get("event") == "ocr_job_completed"
        and event.get("operation_id") == operation
        and event.get("task_id") == result["task_id"]
        and event.get("status") == "completed"
    ]
    require(len(completed) == 1, "REMOTE_OPERATION_COMPLETION_MISSING", **context)
    require(
        acl.get("engine") == "ocrmypdf-tesseract"
        or completed[0].get("engine") == "ocrmypdf-tesseract",
        "TESSERACT_OPERATION_UNPROVEN",
        **context,
    )
    require(
        all(
            event.get("engine", "ocrmypdf-tesseract") == "ocrmypdf-tesseract"
            for event in [acl, completed[0]]
        ),
        "OPERATION_ENGINE_MISMATCH",
        **context,
    )
    return operation


def test_upload_is_recognized_by_remote_tesseract_and_searchable(
    integration_compose,
    e2e_timeout_seconds,
    e2e_authentication,
):
    # Probe installed languages in the OCR container; do not import its engine.
    languages = compose_run(
        integration_compose,
        ["exec", "-T", "ocr-mock", "tesseract", "--list-langs"],
    )
    available = [
        line.strip()
        for line in languages.stdout.splitlines()
        if re.fullmatch(r"[A-Za-z0-9_/-]+", line.strip())
    ]
    result = run_worker(
        integration_compose,
        "ocr_e2e_real_worker.py",
        e2e_timeout_seconds,
        {
            "OCR_E2E_FILENAME": f"ocr-acl-real-{uuid.uuid4().hex}.png",
            "OCR_E2E_VISUAL_SEED": uuid.uuid4().hex,
            "OCR_E2E_AVAILABLE_LANGUAGES": json.dumps(available),
            "OCR_E2E_USERNAME": e2e_authentication["username"],
            "OCR_E2E_PASSWORD": e2e_authentication["password"],
        },
    )
    acl, remote = correlated_events(integration_compose, result)
    operation = real_operation(acl, remote, result)
    # Authenticated result metadata are fetched from the internal network only.
    run_worker(
        integration_compose,
        "ocr_e2e_real_worker.py",
        30,
        {"OCR_E2E_REMOTE_CONTEXT": json.dumps({**result, "operation_id": operation})},
        entrypoint="verify_remote",
    )
