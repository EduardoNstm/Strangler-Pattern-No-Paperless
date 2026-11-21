"""HTTP corpus and bounded synchronization, executed inside the isolated runtime.

Reuse OCR authentication, Celery task polling, diagnostics and scanned fixtures.
ORM access prepares administrative fixtures or observes state; document mutations
and user searches use the real public API.
"""
# ruff: noqa: INP001, FBT003

from __future__ import annotations

import io
import os
import time
import uuid
import zlib
from contextlib import contextmanager

import httpx
import ocr_e2e_runtime as rt
from ocr_e2e_real_worker import make_scanned_png
from ocr_e2e_real_worker import validate_real_health
from ocr_e2e_worker import validate_mock_health

DATE_QUERY = "created:[2026-01-01 TO 2026-12-31]"


def validate_ocr_engine():
    with httpx.Client(timeout=15, trust_env=False) as client:
        response = client.get("http://ocr-mock:8080/health")
    rt.check(response.status_code == 200, "OCR_HEALTH_HTTP_FAILED")
    if os.environ["SEARCH_E2E_OCR_KIND"] == "mock":
        validate_mock_health(response.json())
    else:
        validate_real_health(response.json())


def poll(function, code, timeout=None):
    deadline = time.monotonic() + (timeout or float(os.environ["SEARCH_E2E_TIMEOUT"]))
    while time.monotonic() < deadline:
        value = function()
        if value:
            return value
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    rt.check(False, code)


def text_pdf(text):
    """Small deterministic PDF, with searchable text, using no host fonts/tools."""
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 16 Tf 40 740 Td ({safe}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(stream)).encode()
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    ]
    return pdf_from_objects(objects)


def pdf_from_objects(objects):
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        output.extend(f"{offset:010} 00000 n \n".encode())
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode(),
    )
    return bytes(output)


def scanned_pdf(seed):
    from PIL import Image

    # Existing OCR fixture supplies pixels, so the PDF contains no text layer.
    with Image.open(io.BytesIO(make_scanned_png(seed))) as image:
        pixels = zlib.compress(image.tobytes())
        width, height = image.size
    stream = b"q 576 0 0 264 18 400 cm /Im0 Do Q"
    return pdf_from_objects(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>",
            f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(pixels)} >>\nstream\n".encode()
            + pixels
            + b"\nendstream",
            b"<< /Length "
            + str(len(stream)).encode()
            + b" >>\nstream\n"
            + stream
            + b"\nendstream",
        ],
    )


def upload(client, *, title=None, scanned=False, version_of=None, metadata=None):
    from documents.models import Document

    seed = uuid.uuid4().hex
    title = title or "capstone" + seed
    filename = "search-e2e-" + seed + ".pdf"
    data = (
        scanned_pdf(seed)
        if scanned
        else text_pdf("BIBLIOTECA DOCUMENTO CENTRAL " + seed)
    )
    os.environ["OCR_E2E_FILENAME"] = filename
    path = (
        f"/api/documents/{version_of}/update_version/"
        if version_of
        else "/api/documents/post_document/"
    )
    fields = (
        {"created": "2026-06-15", "title": title, **(metadata or {})}
        if not version_of
        else {}
    )
    rt.stage("upload_http")
    response = client.post(
        path,
        data=fields,
        files={"document": (filename, data, "application/pdf")},
    )
    rt.check(response.status_code == 200, "UPLOAD_HTTP_FAILED")
    task_id = response.json()
    rt.check(isinstance(task_id, str) and len(task_id) <= 72, "INVALID_TASK_ID")
    rt.CONTEXT["task_id"] = task_id
    task = rt.wait_for_task(task_id)
    related = (task.result_data or {}).get("document_id")
    documents = Document.objects.filter(original_filename=filename)
    rt.check(documents.count() == 1, "UPLOAD_ORM_DUPLICATED_OR_MISSING")
    document = documents.get()
    if related:
        rt.check(document.pk == related, "TASK_DOCUMENT_MISMATCH")
    root_id = document.root_document_id or document.pk
    rt.CONTEXT["document_id"] = root_id
    if not version_of:
        rt.check(document.root_document_id is None, "UPLOAD_ROOT_MISMATCH")
    else:
        rt.check(root_id == version_of, "VERSION_ROOT_MISMATCH")
    return document


def ack(document_id, *, operation="UPSERT", newer_than=0):
    from documents.models import SearchSyncState

    rt.stage("index_ack_polling")

    def complete():
        state = SearchSyncState.objects.filter(document_id=document_id).first()
        if state and state.last_error in {
            "SearchAuthenticationError",
            "SearchAuthorizationError",
            "SearchContractError",
            "SearchResponseError",
        }:
            rt.check(False, "SYNC_PERMANENT_ERROR_" + state.last_error)
        return (
            state
            if state
            and state.desired_operation == operation
            and state.source_version > newer_than
            and state.last_synced_version == state.source_version
            and not state.last_error
            else None
        )

    return poll(complete, "INDEX_ACK_TIMEOUT")


def sync_all():
    from django.db.models import F

    from documents.models import SearchSyncState

    poll(
        lambda: (
            not SearchSyncState.objects.exclude(
                last_synced_version=F("source_version"),
            ).exists()
        ),
        "BACKFILL_ACK_TIMEOUT",
    )


def administrative_sync(operation, **options):
    from django.core.management import call_command

    # Invoke the implemented management command, which publishes real Celery tasks.
    call_command(
        "search_index_sync",
        operation,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        **options,
    )


def activate_external(user):
    """Use the production integrity audit and transition command, without mocks."""
    from django.core.management import call_command

    from documents.search.remote.audit import run_remote_audit
    from documents.search.remote.client import SearchClient
    from documents.search.remote.reconciliation import SyncBusyError

    administrative_sync("reconcile", replay_deletes=True)
    sync_all()
    with SearchClient() as remote:
        generation = remote.get_capabilities().index_generation
        audit = None

        def verified():
            nonlocal audit
            try:
                audit = run_remote_audit(
                    remote,
                    resume=audit.pk if audit else None,
                    repair=True,
                    batch_size=100,
                    max_batches=100,
                )
            except SyncBusyError:
                return False
            rt.check(audit.phase != "diverged", "CUTOVER_AUDIT_DIVERGED")
            if audit.phase == "waiting":
                sync_all()
            return audit.phase == "completed" and audit.verified_at is not None

        poll(verified, "CUTOVER_AUDIT_FAILED")
    call_command(
        "search_cutover",
        "external",
        apply=True,
        generation=generation,
        probe_user_id=user.pk,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    return generation


def proxy_request(path, *, mode=None):
    with httpx.Client(timeout=5, trust_env=False) as client:
        response = client.request(
            "PUT" if mode is not None else "GET",
            "http://search-proxy:8000" + path,
            headers={"X-E2E-Control": os.environ["E2E_CONTROL_TOKEN"]},
            json={"mode": mode} if mode is not None else None,
        )
    rt.check(
        response.status_code == (204 if mode is not None else 200),
        "FAULT_CONTROL_FAILED",
    )
    return response.json() if response.content else None


@contextmanager
def fault(mode):
    proxy_request("/__fault", mode=mode)
    try:
        yield
    finally:
        proxy_request("/__fault", mode="healthy")


def public_search(
    client,
    query,
    *,
    ids=None,
    expected_status=200,
    external=None,
    **filters,
):
    request_id = str(uuid.uuid4())
    params = {"query": query, **filters}
    if ids is not None:
        params["id__in"] = ",".join(map(str, ids))
    rt.stage("search_http")
    response = client.get(
        "/api/documents/",
        params=params,
        headers={"X-Request-ID": request_id},
    )
    rt.check(
        response.status_code == expected_status,
        "PUBLIC_SEARCH_HTTP_" + str(response.status_code),
    )
    if expected_status != 200:
        rt.check("results" not in response.json(), "ERROR_CONTAINS_FAKE_RESULTS")
        return response.json(), request_id
    payload = response.json()
    rt.check(
        isinstance(payload, dict)
        and {"count", "next", "previous", "results"} <= payload.keys(),
        "PUBLIC_JSON_CONTRACT_CHANGED",
    )
    rt.check(
        isinstance(payload["count"], int) and isinstance(payload["results"], list),
        "PUBLIC_JSON_TYPES_CHANGED",
    )
    returned = [item["id"] for item in payload["results"]]
    rt.check(len(returned) == len(set(returned)), "SEARCH_DUPLICATED_IDS")
    rt.check(
        all(
            {"id", "title", "content", "owner"} <= item.keys()
            for item in payload["results"]
        ),
        "PUBLIC_DOCUMENT_CONTRACT_CHANGED",
    )
    if external is None:
        external = os.environ["SEARCH_E2E_MODE"] == "external"
    if external:
        events = proxy_request("/__stats")
        rt.check(
            any(
                item["request_id"] == request_id
                and item["path"] == "/internal/v1/search"
                for item in events
            ),
            "EXTERNAL_QUERY_NOT_OBSERVED",
        )
    return payload, request_id


def expect_ids(client, query, expected, *, scope=None, **filters):
    payload, request_id = public_search(client, query, ids=scope, **filters)
    rt.check(payload["count"] == len(expected), "SEARCH_AUTHORIZED_COUNT_MISMATCH")
    rt.check(
        [item["id"] for item in payload["results"]] == list(expected),
        "SEARCH_IDS_OR_ORDER_MISMATCH",
    )
    return payload, request_id


def get_document(client, pk):
    response = client.get(f"/api/documents/{pk}/")
    rt.check(response.status_code == 200, "DOCUMENT_NOT_ACCESSIBLE")
    rt.check(response.json()["id"] == pk, "PUBLIC_DOCUMENT_ID_MISMATCH")
    return response.json()


def patch(client, document, **fields):
    response = client.patch(f"/api/documents/{document.pk}/", json=fields)
    rt.check(response.status_code == 200, "DOCUMENT_PATCH_FAILED")
    document.refresh_from_db()


def delete(client, document):
    response = client.delete(f"/api/documents/{document.pk}/")
    rt.check(response.status_code == 204, "DOCUMENT_DELETE_FAILED")


def trash(client, document, action):
    response = client.post(
        "/api/trash/",
        json={"documents": [document.pk], "action": action},
    )
    rt.check(response.status_code == 200, "DOCUMENT_TRASH_ACTION_FAILED")


def expected_ocr(document):
    text = get_effective_content(document)
    if os.environ["SEARCH_E2E_OCR_KIND"] == "mock":
        rt.check(text == "OCR mock result", "MOCK_TEXT_MISMATCH")
        return "OCR mock result"
    rt.check(
        {"BIBLIOTECA", "DOCUMENTO", "CENTRAL"} <= set(text.upper().split()),
        "REAL_OCR_WORDS_MISSING",
    )
    return "BIBLIOTECA"


def get_effective_content(document):
    document.refresh_from_db()
    return document.get_effective_content() or ""


def shadow_log(request_id, *, error=False, divergence=False):
    from django.conf import settings

    def observed():
        path = settings.LOGGING_DIR / "paperless.log"
        if not path.is_file():
            return False
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if (
                "Search shadow comparison" in line
                and f"request_id={request_id}" in line
            ):
                rt.check(
                    ("external_status=error" in line) == error,
                    "SHADOW_STATUS_MISMATCH",
                )
                if divergence:
                    rt.check(
                        "divergence_count=0 " not in line,
                        "SHADOW_DIVERGENCE_NOT_RECORDED",
                    )
                return True
        return False

    poll(observed, "SHADOW_CORRELATION_LOG_MISSING", timeout=10)


@contextmanager
def clients(*, before_probe=None):
    from django.contrib.auth import get_user_model

    from paperless_testing.permissions import grant_global

    with rt.authenticated_client(before_probe=before_probe) as client:
        user = get_user_model().objects.get(username=os.environ["OCR_E2E_USERNAME"])
        grant_global(user, "documents.change_document", "documents.delete_document")
        yield client, user


@contextmanager
def other_client():
    from django.contrib.auth import get_user_model

    from paperless_testing.permissions import grant_global

    name = os.environ["OCR_E2E_USERNAME"] + "-viewer"
    password = uuid.uuid4().hex
    user = get_user_model().objects.create_user(username=name, password=password)
    grant_global(user, "documents.add_document", "documents.view_document")
    try:
        with httpx.Client(
            base_url="http://127.0.0.1:8000",
            auth=(name, password),
            timeout=15,
            trust_env=False,
        ) as client:
            yield client, user
    finally:
        user.delete()


def finish(**fields):
    rt.result(**fields)
