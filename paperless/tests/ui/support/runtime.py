"""Synthetic fixture administration inside TEST-03's disposable Paperless only."""

# ruff: noqa: INP001
from __future__ import annotations

import datetime
import hashlib
import json
import os

CORPUS = "test03corpus"
OCR_WORD = "jabuticabaocr"
UNICODE = "ação café São Luís 日本語"


def prepare():
    import ocr_e2e_runtime as rt
    import search_e2e_common as common
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.core.management import call_command

    from documents.models import Correspondent
    from documents.models import Document
    from documents.models import DocumentType
    from documents.models import Tag
    from documents.models import UiSettings
    from paperless_testing.permissions import grant_global

    rt.check(
        os.environ["SEARCH_UI_PROJECT"].startswith("test03-"),
        "UI_PROJECT_REQUIRED",
    )
    rt.check(os.environ["SEARCH_UI_MODE"] == settings.SEARCH_MODE, "UI_MODE_MISMATCH")
    rt.services_available()
    common.validate_ocr_engine()
    users = []
    for suffix in ("A", "B"):
        user = get_user_model().objects.create_user(
            username=os.environ["SEARCH_UI_USER_" + suffix],
            password=os.environ["SEARCH_UI_PASSWORD_" + suffix],
        )
        grant_global(
            user,
            "documents.view_document",
            "documents.add_document",
            "documents.change_document",
            "documents.delete_document",
            "documents.view_paperlesstask",
            "documents.view_tag",
            "documents.view_correspondent",
            "documents.view_documenttype",
            "documents.view_customfield",
            "documents.view_savedview",
            "documents.add_savedview",
            "documents.change_savedview",
            "documents.delete_savedview",
            "documents.view_uisettings",
            "documents.add_uisettings",
            "documents.change_uisettings",
        )
        rt.check(not user.is_superuser and not user.is_staff, "UI_PRIVILEGED_USER")
        UiSettings.objects.update_or_create(
            user=user,
            defaults={
                "settings": {
                    "language": "en-US",
                    "documentListSize": 10,
                    "tour_complete": True,
                    "update_checking": {"enabled": False},
                },
            },
        )
        users.append(user)
    tag = Tag.objects.create(
        name="test03corpus tag",
        owner=users[0],
        matching_algorithm=0,
    )
    correspondent = Correspondent.objects.create(
        name="test03corpus correspondent",
        owner=users[0],
        matching_algorithm=0,
    )
    kind = DocumentType.objects.create(
        name="test03corpus type",
        owner=users[0],
        matching_algorithm=0,
    )
    documents = []
    # 33 > the explicit 10-document page size. The corpus is preprocessed,
    # NOT evidence that OCR ran. test_upload covers the actual consumer separately.
    for number in range(33):
        content = f"{CORPUS} synthetic body {number:02}"
        if number == 0:
            content += f" {OCR_WORD} {UNICODE} " + "extended content " * 300
            content += '<img src=x onerror="window.test03xss=1"><script>window.test03xss=1</script>'
        document = Document.objects.create(
            title=f"Test03 record {number:02}",
            content=content,
            owner=users[0],
            mime_type="application/pdf",
            checksum=hashlib.sha256(content.encode()).hexdigest(),
            original_filename=f"test03-{number:02}.pdf",
            created=datetime.date(2026, 1, number % 28 + 1),
            page_count=1,
            correspondent=correspondent if number % 2 == 0 else None,
            document_type=kind if number % 3 == 0 else None,
        )
        document.source_path.parent.mkdir(parents=True, exist_ok=True)
        document.source_path.write_bytes(common.text_pdf(f"TEST03 SYNTHETIC {number}"))
        if number % 2 == 0:
            document.tags.add(tag)
        documents.append(
            {
                "id": document.pk,
                "title": document.title,
                "created": str(document.created),
            },
        )
    hidden = Document.objects.create(
        title="Test03 confidential record",
        content="test03secret private synthetic",
        owner=users[0],
        mime_type="application/pdf",
        checksum="test03-private",
    )
    unrelated = Document.objects.create(
        title="Test03 unrelated",
        content="unrelated synthetic body",
        owner=users[0],
        mime_type="application/pdf",
        checksum="test03-unrelated",
    )
    trashed = Document.objects.create(
        title="Test03 trashed fixture",
        content="test03trashfixture synthetic",
        owner=users[0],
        mime_type="application/pdf",
        checksum="test03-trashed",
    )
    from PIL import Image

    for document in Document.objects.all():
        if not document.source_path.exists():
            document.source_path.parent.mkdir(parents=True, exist_ok=True)
            document.source_path.write_bytes(common.text_pdf("TEST03 SYNTHETIC"))
        document.thumbnail_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (200, 280), "white").save(document.thumbnail_path, "WEBP")
    trashed.delete()
    # Use the implemented indexing paths, never write directly into SEARCH.
    call_command("document_index", "reindex", verbosity=0)
    if settings.SEARCH_MODE != "legacy":
        common.administrative_sync("backfill")
        common.sync_all()
    if settings.SEARCH_MODE == "external":
        common.activate_external(users[0])
    common.poll(
        lambda: _search_ready(users[0], len(documents)),
        "UI_REAL_QUERY_PREREQUISITE_FAILED",
    )
    return {
        "documents": documents,
        "tag": tag.pk,
        "correspondent": correspondent.pk,
        "document_type": kind.pk,
        "private_id": hidden.pk,
        "unrelated_id": unrelated.pk,
        "trashed_id": trashed.pk,
        "mode": settings.SEARCH_MODE,
        "ocr_preparation": "preprocessed synthetic content",
    }


def _search_ready(user, count):
    import httpx
    import search_e2e_common as common

    with httpx.Client(
        base_url="http://127.0.0.1:8000",
        auth=(user.username, os.environ["SEARCH_UI_PASSWORD_A"]),
        trust_env=False,
        timeout=10,
    ) as client:
        payload, _ = common.public_search(
            client,
            CORPUS,
            external=os.environ["SEARCH_UI_MODE"] == "external",
        )
        return payload["count"] == count


def action(name, values):
    import search_e2e_common as common
    from django.contrib.auth import get_user_model
    from guardian.shortcuts import assign_perm
    from guardian.shortcuts import remove_perm

    from documents.models import Document

    if name == "prepare":
        return prepare()
    user = get_user_model().objects.get(username=os.environ["SEARCH_UI_USER_A"])
    if name == "revocable":
        doc = Document.objects.create(
            title="Test03 revocable",
            content="test03revocable",
            owner=get_user_model().objects.get(username=os.environ["SEARCH_UI_USER_B"]),
            mime_type="application/pdf",
            checksum="test03-revocable",
        )
        assign_perm("documents.view_document", user, doc)
        doc.source_path.parent.mkdir(parents=True, exist_ok=True)
        doc.source_path.write_bytes(common.text_pdf("TEST03 REVOCABLE"))
        synchronize(doc)
        return {"id": doc.pk}
    if name == "revoke":
        doc = Document.objects.get(pk=values["id"], checksum="test03-revocable")
        remove_perm("documents.view_document", user, doc)
        return {}
    if name == "cleanup":
        from documents.models import SavedView

        corpus = json.loads(os.environ["SEARCH_UI_CORPUS"])
        retained = [doc["id"] for doc in corpus["documents"]] + [
            corpus["private_id"],
            corpus["unrelated_id"],
        ]
        if corpus.get("trashed_id"):
            retained.append(corpus["trashed_id"])
        Document.global_objects.exclude(pk__in=retained).hard_delete()
        SavedView.objects.filter(owner=user, name__startswith="Test03 view ").delete()
        return {}
    if name == "synchronize":
        synchronize(Document.objects.get(pk=values["id"]))
        return {}
    if name == "fault":
        common.proxy_request("/__fault", mode=values["mode"])
        return {}
    if name == "stats":
        return {"events": common.proxy_request("/__stats")}
    if name == "observed":
        common.poll(
            lambda: any(
                event["request_id"] == values["request_id"]
                and event["path"] == "/internal/v1/search"
                for event in common.proxy_request("/__stats")
            ),
            "UI_BROWSER_REMOTE_QUERY_NOT_OBSERVED",
            timeout=10,
        )
        return {}
    raise ValueError("UNKNOWN_UI_ACTION")


def synchronize(document):
    import search_e2e_common as common
    from django.conf import settings
    from django.core.management import call_command

    if settings.SEARCH_MODE != "legacy":
        common.administrative_sync("backfill")
        common.sync_all()
    call_command("document_index", "reindex", verbosity=0)
