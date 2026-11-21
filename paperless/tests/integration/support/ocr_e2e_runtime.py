# ruff: noqa: INP001, FBT003, T201
"""Common HTTP/ORM mechanics, executed only in the selected test container."""

from __future__ import annotations

import base64
import json
import math
import os
import re
import signal
import sys
import time
from contextlib import contextmanager

import httpx

CONTEXT = {
    "stage": "bootstrap",
    "task_id": None,
    "document_id": None,
    "operation_id": None,
}


class CheckFailed(Exception):
    pass


def check(condition, code):
    if not condition:
        raise CheckFailed(code)


def passed(message):
    print(f"[PASS] E2E {message}", flush=True)


def stage(name):
    CONTEXT["stage"] = name
    print("E2E_CONTEXT=" + json.dumps(CONTEXT), flush=True)


def execute(function):
    timeout = float(os.environ.get("OCR_E2E_TIMEOUT_SECONDS", "360"))
    check(math.isfinite(timeout) and timeout > 0, "INVALID_TIMEOUT")

    def expired(signum, frame):
        raise CheckFailed("DEADLINE_EXCEEDED")

    signal.signal(signal.SIGALRM, expired)
    signal.signal(signal.SIGTERM, expired)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        function()
    except Exception as exc:
        code = str(exc) if isinstance(exc, CheckFailed) else type(exc).__name__
        # Only local stable check codes or exception class names, never bodies.
        code = (
            code
            if re.fullmatch(r"[A-Za-z0-9_]{1,80}", code)
            else "UNCLASSIFIED_FAILURE"
        )
        print("E2E_FAILURE=" + json.dumps({**CONTEXT, "code": code}), flush=True)
        raise SystemExit(1) from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def bootstrap():
    sys.path.insert(0, "/usr/src/paperless/src")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
    import django

    django.setup()
    # The host ships the project's existing helper into runtime images that
    # omit test packages. Import its Django models only after app setup.
    permissions = sys.modules.get("paperless_testing.permissions")
    if permissions is not None and "_source" in permissions.__dict__:
        exec(permissions.__dict__.pop("_source"), permissions.__dict__)


def services_available():
    from django.db import connection

    from paperless.celery import app

    check(
        os.getenv("PAPERLESS_OCR_ACL_ENABLED", "false").strip().lower()
        in {"1", "true", "yes", "on"},
        "ACL_DISABLED",
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        check(cursor.fetchone()[0] == 1, "DATABASE_UNAVAILABLE")
    with app.connection_for_read() as broker:
        broker.ensure_connection(max_retries=0)
    check(app.control.ping(timeout=3), "CELERY_WORKER_UNAVAILABLE")


@contextmanager
def authenticated_client(*, before_probe=None):
    from django.contrib.auth import get_user_model
    from django.db import connections

    from paperless_testing.permissions import grant_global

    stage("authentication")
    username = os.environ["OCR_E2E_USERNAME"]
    check(re.fullmatch(r"ocr-e2e-[a-f0-9]{32}", username), "INVALID_TEMPORARY_IDENTITY")
    user = get_user_model().objects.create_user(
        username=username,
        email=f"{username}@example.invalid",
        password=os.environ["OCR_E2E_PASSWORD"],
    )
    try:
        grant_global(user, "documents.add_document", "documents.view_document")
        check(not user.is_superuser and not user.is_staff, "PRIVILEGED_TEST_IDENTITY")
        check(
            user.get_all_permissions()
            == {"documents.add_document", "documents.view_document"},
            "UNEXPECTED_TEST_PERMISSIONS",
        )
        if before_probe is not None:
            before_probe(user)
        with httpx.Client(
            base_url="http://127.0.0.1:8000",
            auth=(username, os.environ["OCR_E2E_PASSWORD"]),
            timeout=15,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = client.get(
                "/api/documents/",
                params={"page_size": 1, "fields": "id"},
            )
            check(response.status_code == 200, "PAPERLESS_HTTP_UNAVAILABLE")
            passed("autenticação temporária preparada")
            yield client
    finally:
        # Reserve bounded time for credential invalidation after deadline/TERM.
        signal.setitimer(signal.ITIMER_REAL, 10)
        user.set_unusable_password()
        user.is_active = False
        user.save(update_fields=["password", "is_active"])
        user.delete()
        cancel_pending_task()
        connections.close_all()


def cleanup_identity():
    bootstrap()
    from django.contrib.auth import get_user_model
    from django.db import connections

    username = os.environ["OCR_E2E_USERNAME"]
    check(re.fullmatch(r"ocr-e2e-[a-f0-9]{32}", username), "INVALID_TEMPORARY_IDENTITY")
    get_user_model().objects.filter(
        username__in=[username, username + "-no-upload", username + "-viewer"],
    ).delete()
    task_id = os.environ.get("OCR_E2E_TASK_ID", "")
    if task_id:
        check(re.fullmatch(r"[A-Za-z0-9_-]{1,72}", task_id), "INVALID_CLEANUP_TASK_ID")
        CONTEXT["task_id"] = task_id
        cancel_pending_task()
    connections.close_all()


def cancel_pending_task():
    """Cancel only this upload if it has not reached a terminal state."""
    from documents.models import PaperlessTask
    from paperless.celery import app

    task_id = CONTEXT["task_id"]
    if task_id:
        task = PaperlessTask.objects.filter(task_id=task_id).first()
        if task is None or task.status not in PaperlessTask.COMPLETE_STATUSES:
            app.control.revoke(task_id, terminate=True, signal="SIGTERM")


def upload(client, png):
    stage("upload_http")
    response = client.post(
        "/api/documents/post_document/",
        files={"document": (os.environ["OCR_E2E_FILENAME"], png, "image/png")},
    )
    check(response.status_code == 200, "UPLOAD_HTTP_FAILED")
    task_id = response.json()
    check(
        isinstance(task_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,72}", task_id),
        "INVALID_TASK_ID",
    )
    CONTEXT["task_id"] = task_id
    passed("upload pela API HTTP real")
    return task_id


def wait_for_task(task_id):
    from django.db import close_old_connections

    from documents.models import PaperlessTask

    stage("task_polling")
    deadline = time.monotonic() + float(os.environ["OCR_E2E_TIMEOUT_SECONDS"])
    delay = 0.1
    while time.monotonic() < deadline:
        close_old_connections()
        task = PaperlessTask.objects.filter(task_id=task_id).first()
        if task and task.status in {
            PaperlessTask.Status.FAILURE,
            PaperlessTask.Status.REVOKED,
        }:
            check(False, "TASK_TERMINAL_FAILURE")
        if task and task.status == PaperlessTask.Status.SUCCESS:
            passed("task Celery concluída com sucesso")
            return task
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        delay = min(delay * 1.6, 1.0)
    check(False, "TASK_DEADLINE_EXCEEDED")


def document_for_task(task):
    from documents.models import Document

    stage("persistence")
    filename = os.environ["OCR_E2E_FILENAME"]
    related_id = (task.result_data or {}).get("document_id")
    candidates = (
        Document.objects.filter(pk=related_id)
        if related_id
        else Document.objects.filter(original_filename=filename)
    )
    check(candidates.count() == 1, "DOCUMENT_NOT_UNIQUE")
    document = candidates.get()
    CONTEXT["document_id"] = document.pk
    check(document.original_filename == filename, "TASK_DOCUMENT_MISMATCH")
    check(
        document.archive_path is not None and document.archive_path.is_file(),
        "ARCHIVE_MISSING",
    )
    return document


def search(client, document_id, query):
    stage("search_http")
    # Restrict to the new ID so old runs cannot crowd it out of page one.
    response = client.get(
        "/api/documents/",
        params={"query": query, "id__in": str(document_id)},
    )
    check(response.status_code == 200, "SEARCH_HTTP_FAILED")
    check(
        document_id in {item["id"] for item in response.json().get("results", [])},
        "SEARCH_DOCUMENT_MISSING",
    )
    passed("busca pela API HTTP encontrou o documento recém-criado")


def png_from_environment():
    png = base64.b64decode(os.environ["OCR_E2E_PNG_BASE64"], validate=True)
    check(png.startswith(b"\x89PNG\r\n\x1a\n"), "INVALID_PNG_FIXTURE")
    return png


def result(**fields):
    print("E2E_RESULT=" + json.dumps({**CONTEXT, **fields}), flush=True)
