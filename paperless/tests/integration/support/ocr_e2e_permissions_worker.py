# ruff: noqa: INP001
"""TEST-03: real HTTP/Celery/ACL processing with ordinary isolated identities."""

from __future__ import annotations

import hashlib
import os
import signal
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from ocr_e2e_real_worker import WORDS
from ocr_e2e_real_worker import make_scanned_png
from ocr_e2e_real_worker import prerequisites
from ocr_e2e_real_worker import recognized
from ocr_e2e_real_worker import validate_archive
from ocr_e2e_runtime import authenticated_client
from ocr_e2e_runtime import bootstrap
from ocr_e2e_runtime import check
from ocr_e2e_runtime import document_for_task
from ocr_e2e_runtime import passed
from ocr_e2e_runtime import result
from ocr_e2e_runtime import stage
from ocr_e2e_runtime import upload
from ocr_e2e_runtime import wait_for_task


def ordinary(user, expected_permissions):
    check(
        user.is_active and not user.is_superuser and not user.is_staff,
        "PRIVILEGED_TEST_IDENTITY",
    )
    check(not user.groups.exists(), "UNEXPECTED_TEST_GROUPS")
    check(
        user.get_all_permissions() == expected_permissions,
        "UNEXPECTED_TEST_PERMISSIONS",
    )


@contextmanager
def secondary_clients():
    from django.contrib.auth import get_user_model

    from paperless_testing.permissions import grant_global

    users = []
    try:
        for suffix in ("-no-upload", "-viewer"):
            user = get_user_model().objects.create_user(
                username=os.environ["OCR_E2E_USERNAME"] + suffix,
                password=os.environ["OCR_E2E_PASSWORD"],
            )
            users.append(user)
        grant_global(users[1], "documents.view_document")
        ordinary(users[0], set())
        ordinary(users[1], {"documents.view_document"})
        with (
            httpx.Client(
                base_url="http://127.0.0.1:8000",
                timeout=15,
                trust_env=False,
            ) as anonymous,
            httpx.Client(
                base_url="http://127.0.0.1:8000",
                auth=(users[0].username, os.environ["OCR_E2E_PASSWORD"]),
                timeout=15,
                trust_env=False,
            ) as no_upload,
            httpx.Client(
                base_url="http://127.0.0.1:8000",
                auth=(users[1].username, os.environ["OCR_E2E_PASSWORD"]),
                timeout=15,
                trust_env=False,
            ) as viewer,
        ):
            yield anonymous, no_upload, viewer, users[1]
    finally:
        signal.setitimer(signal.ITIMER_REAL, 10)
        for user in users:
            user.set_unusable_password()
            user.is_active = False
            user.save(update_fields=["password", "is_active"])
            user.delete()


def rejected_uploads(clients, png):
    from documents.models import Document

    stage("rejected_uploads")
    filenames = []
    for label, client, expected in zip(
        ("anonymous", "no-upload", "viewer"),
        clients,
        (401, 403, 403),
        strict=True,
    ):
        filename = os.environ["OCR_E2E_FILENAME"].replace(".png", f"-{label}.png")
        filenames.append(filename)
        check(
            not Document.global_objects.filter(original_filename=filename).exists(),
            "DENIED_FIXTURE_ALREADY_EXISTS",
        )
        response = client.post(
            "/api/documents/post_document/",
            files={"document": (filename, png, "image/png")},
        )
        check(response.status_code == expected, "REJECTED_UPLOAD_STATUS_MISMATCH")
        if expected == 401:
            check(
                response.headers.get("www-authenticate") == "Token",
                "AUTHENTICATION_CONTRACT_MISMATCH",
            )
    assert_rejections_unconsumed(filenames)
    return filenames


def assert_rejections_unconsumed(filenames):
    from documents.models import Document
    from documents.models import PaperlessTask

    # before_task_publish records input_data.filename synchronously. This scopes
    # both assertions to our requests, including failed or pending consumption,
    # and does not compare global counts in a shared test project.
    check(
        not PaperlessTask.objects.filter(input_data__filename__in=filenames).exists(),
        "REJECTED_UPLOAD_CREATED_TASK",
    )
    check(
        not Document.global_objects.filter(original_filename__in=filenames).exists(),
        "REJECTED_UPLOAD_CREATED_DOCUMENT",
    )


def access(client, document, png, *, allowed, phase):
    stage(phase)
    failures = []
    root = f"/api/documents/{document.pk}/"
    routes = (
        (root, 404, None),
        (root + "preview/", 403, document.archive_path),
        (root + "download/?original=true", 403, document.source_path),
        (root + "download/", 403, document.archive_path),
        (root + "thumb/", 403, document.thumbnail_path),
    )
    private = (WORDS[0], document.title, document.original_filename, document.content)
    for url, denied_status, path in routes:
        response = client.get(url)
        check(
            response.status_code == (200 if allowed else denied_status),
            "RESULT_ROUTE_STATUS_MISMATCH",
        )
        if allowed:
            if path is None:
                payload = response.json()
                check(
                    payload["id"] == document.pk
                    and payload["owner"] == document.owner_id,
                    "API_OWNER_MISMATCH",
                )
                recognized(payload.get("content", ""))
            else:
                check(
                    response.content == Path(path).read_bytes(),
                    "PROTECTED_FILE_CONTENT_MISMATCH",
                )
                if "original=true" in url:
                    check(response.content == png, "ORIGINAL_UPLOAD_MISMATCH")
        else:
            check(
                all(
                    value.lower().encode() not in response.content.lower()
                    for value in private
                    if value
                ),
                "PRIVATE_RESULT_LEAK",
            )
    for operation, params in (
        ("list", {"id__in": document.pk}),
        ("body_search", {"id__in": document.pk, "query": f"content:{WORDS[0]}"}),
    ):
        stage(f"{phase}_{operation}")
        response = client.get("/api/documents/", params=params)
        # Tantivy readers in the web process observe commits from the consumer
        # (and the permission updater) asynchronously. Only wait for positive
        # search visibility; denials and ordinary lists must hold immediately.
        deadline = time.monotonic() + 10
        while (
            allowed
            and operation == "body_search"
            and response.status_code == 200
            and response.json().get("results") == []
            and time.monotonic() < deadline
        ):
            time.sleep(0.1)
            response = client.get("/api/documents/", params=params)
        check(response.status_code == 200, "RESULT_LIST_HTTP_FAILED")
        payload = response.json()
        ids = [item["id"] for item in payload.get("results", [])]
        if phase == "granted_viewer" and operation == "body_search" and ids == []:
            # Keep this regression fatal at the host assertion, after verifying
            # revocation and remote evidence as well. Never skip or accept it.
            failures.append("GRANTED_HTTP_BODY_SEARCH_MISSING")
            continue
        check(
            ids == ([document.pk] if allowed else []),
            "RESULT_VISIBILITY_MISMATCH",
        )
        if allowed:
            recognized(payload["results"][0].get("content", ""))
        else:
            check(
                payload.get("count") == 0 and payload.get("all", []) == [],
                "PRIVATE_RESULT_ID_LEAK",
            )
            check(
                all(
                    value.lower().encode() not in response.content.lower()
                    for value in private
                    if value
                ),
                "PRIVATE_SEARCH_SNIPPET_LEAK",
            )
    return failures


def main():
    bootstrap()
    from django.contrib.auth import get_user_model
    from guardian.core import ObjectPermissionChecker
    from guardian.shortcuts import get_perms
    from guardian.shortcuts import remove_perm

    from documents.permissions import has_perms_owner_aware
    from documents.search import get_backend
    from documents.signals.handlers import add_to_index
    from paperless_testing.permissions import grant_object

    png = make_scanned_png(os.environ["OCR_E2E_VISUAL_SEED"])
    prerequisites(os.environ["OCR_E2E_FILENAME"], png)
    # The owner authenticates with real BasicAuthentication on every HTTP call.
    with authenticated_client() as owner_client, secondary_clients() as secondary:
        anonymous, no_upload, viewer_client, viewer = secondary
        owner = get_user_model().objects.get(username=os.environ["OCR_E2E_USERNAME"])
        ordinary(owner, {"documents.add_document", "documents.view_document"})
        rejected = rejected_uploads((anonymous, no_upload, viewer_client), png)
        task = wait_for_task(upload(owner_client, png))
        document = document_for_task(task)
        check(document.owner_id == owner.pk, "INGESTION_OWNER_NOT_PRESERVED")
        check(task.owner_id == owner.pk, "TASK_OWNER_NOT_PRESERVED")
        check(
            has_perms_owner_aware(owner, "view_document", document),
            "OWNER_EFFECTIVE_VIEW_MISSING",
        )
        check(
            not has_perms_owner_aware(viewer, "view_document", document),
            "PRIVATE_OBJECT_ALREADY_VISIBLE",
        )
        check(get_perms(viewer, document) == [], "UNEXPECTED_OBJECT_PERMISSIONS")
        recognized(document.content)
        check(
            all(
                word.lower()
                not in (document.title + document.original_filename).lower()
                for word in WORDS
            ),
            "OCR_QUERY_PRESENT_IN_PUBLIC_FIELDS",
        )
        validate_archive(Path(document.archive_path))
        access(owner_client, document, png, allowed=True, phase="owner")
        passed("proprietário acessa texto, arquivos e busca pelo corpo reconhecido")
        access(viewer_client, document, png, allowed=False, phase="private_viewer")
        grant_object(viewer, document, "view_document")
        # Match DocumentViewSet.update's index refresh after a permission
        # change. This only updates permission visibility, never OCR output.
        add_to_index(sender=type(document), document=document)
        check(
            set(get_perms(viewer, document)) == {"view_document"},
            "EXCESSIVE_OBJECT_GRANT",
        )
        # Recreate the checker/user, as the project tests do; HTTP requests also
        # authenticate a fresh User, so no permission cache crosses requests.
        fresh = get_user_model().objects.get(pk=viewer.pk)
        check(
            ObjectPermissionChecker(fresh).has_perm("view_document", document),
            "OBJECT_GRANT_INEFFECTIVE",
        )
        check(
            document.pk in get_backend().search_ids(f"content:{WORDS[0]}", user=fresh),
            "GRANTED_DOCUMENT_MISSING_FROM_UPDATED_INDEX",
        )
        failures = access(
            viewer_client,
            document,
            png,
            allowed=True,
            phase="granted_viewer",
        )
        remove_perm("view_document", viewer, document)
        add_to_index(sender=type(document), document=document)
        fresh = get_user_model().objects.get(pk=viewer.pk)
        check(
            not ObjectPermissionChecker(fresh).has_perm("view_document", document),
            "OBJECT_REVOCATION_INEFFECTIVE",
        )
        access(viewer_client, document, png, allowed=False, phase="revoked_viewer")
        document.refresh_from_db()
        check(document.owner_id == owner.pk, "OBJECT_GRANT_CHANGED_OWNER")
        assert_rejections_unconsumed(rejected)
        passed(
            "upload, owner, bloqueios, arquivos e grant/revoke de detalhe/listagem verificados",
        )
        result(
            archive_sha256=hashlib.sha256(
                document.archive_path.read_bytes(),
            ).hexdigest(),
            rejected_filenames=rejected,
            validation_failures=failures,
        )
