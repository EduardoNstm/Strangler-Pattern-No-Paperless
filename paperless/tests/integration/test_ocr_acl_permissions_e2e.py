# ruff: noqa: INP001
"""TEST-03: ordinary users across the real HTTP → Celery → ACL OCR path."""

import json
import re
import uuid

from support.ocr_e2e_harness import compose_run
from support.ocr_e2e_harness import correlated_events
from support.ocr_e2e_harness import require
from support.ocr_e2e_harness import run_worker
from test_ocr_acl_real_e2e import real_operation


def test_ocr_preserves_ordinary_user_permissions(
    integration_compose,
    e2e_timeout_seconds,
    e2e_authentication,
):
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
        "ocr_e2e_permissions_worker.py",
        e2e_timeout_seconds,
        {
            "OCR_E2E_FILENAME": f"ocr-acl-permissions-{uuid.uuid4().hex}.png",
            "OCR_E2E_VISUAL_SEED": uuid.uuid4().hex,
            "OCR_E2E_AVAILABLE_LANGUAGES": json.dumps(available),
            "OCR_E2E_USERNAME": e2e_authentication["username"],
            "OCR_E2E_PASSWORD": e2e_authentication["password"],
        },
    )
    acl, remote = correlated_events(integration_compose, result)
    operation = real_operation(acl, remote, result)
    # No consumer may have started for any of these unique rejected filenames.
    # Task publication/DB and transport boundaries are also covered explicitly
    # by fast tests, without assuming global counters in this shared project.
    logs = compose_run(
        integration_compose,
        ["logs", "--no-color", "--since", "10m", "paperless"],
    ).stdout
    require(
        all(filename not in logs for filename in result["rejected_filenames"]),
        "REJECTED_UPLOAD_STARTED_CONSUMPTION",
        task_id=result["task_id"],
        document_id=result["document_id"],
        operation_id=operation,
    )
    run_worker(
        integration_compose,
        "ocr_e2e_real_worker.py",
        30,
        {"OCR_E2E_REMOTE_CONTEXT": json.dumps({**result, "operation_id": operation})},
        entrypoint="verify_remote",
    )
    require(
        not result["validation_failures"],
        "OBJECT_PERMISSION_HTTP_SEARCH_REGRESSION",
        task_id=result["task_id"],
        document_id=result["document_id"],
        operation_id=operation,
        failures=result["validation_failures"],
    )
