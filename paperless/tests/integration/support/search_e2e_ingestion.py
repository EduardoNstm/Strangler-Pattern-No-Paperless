"""Real uploads, OCR, public search, IAM, filters and pagination."""
# ruff: noqa: INP001

import os
import uuid

import httpx
import ocr_e2e_runtime as rt
import search_e2e_common as c


def authentication(client, user):
    response = client.get("/api/documents/")
    rt.check(response.status_code == 200, "AUTHENTICATED_DOCUMENTS_FAILED")
    with httpx.Client(timeout=10, trust_env=False) as anonymous:
        response = anonymous.get("http://127.0.0.1:8000/api/documents/")
    rt.check(response.status_code in {401, 403}, "ANONYMOUS_DOCUMENTS_EXPOSED")


def legacy_and_backfill_seed(client, user):
    from django.conf import settings

    from documents.models import SearchSyncState

    rt.check(
        not settings.SEARCH_EXTERNAL_INDEXING_ENABLED,
        "BACKFILL_SEED_INDEXING_ENABLED",
    )
    prefix = os.environ["SEARCH_E2E_PROJECT"].replace("-", "")
    live = c.upload(client, title=prefix + "backfilllive")
    removed = c.upload(client, title=prefix + "backfilldeleted")
    c.expect_ids(client, prefix + "backfilllive", [live.pk], scope=[live.pk])
    c.delete(client, removed)
    rt.check(
        not SearchSyncState.objects.filter(
            document_id__in=[live.pk, removed.pk],
        ).exists(),
        "SEED_WAS_EXTERNALLY_INDEXED",
    )


def backfill(client, user):
    from documents.models import Document

    prefix = os.environ["SEARCH_E2E_PROJECT"].replace("-", "")
    live = Document.objects.get(title=prefix + "backfilllive")
    removed = Document.global_objects.get(title=prefix + "backfilldeleted")
    rt.check(removed.is_deleted, "DELETED_SEED_MISSING")
    c.administrative_sync("backfill")
    c.sync_all()
    c.administrative_sync("reconcile", replay_deletes=True)
    c.sync_all()
    c.ack(live.pk)
    # Shadow preserves the legacy public text response. Confirm the actual
    # remote index through the ACL as well, before the external public phase.
    from documents.search.remote.client import SearchClient
    from documents.search.remote.schemas import SearchAuthorizationScope
    from documents.search.remote.schemas import SearchQuery

    with SearchClient() as remote:
        result = remote.search_documents(
            SearchQuery(query=prefix + "backfilllive"),
            scope=SearchAuthorizationScope(
                user_id=user.pk,
                allowed_document_ids=(live.pk, removed.pk),
            ),
        )
    rt.check(
        [hit.document_id for hit in result.results] == [live.pk]
        and result.pagination.total == 1,
        "BACKFILL_REMOTE_STATE_MISMATCH",
    )
    c.expect_ids(
        client,
        prefix + "backfilllive",
        [live.pk],
        scope=[live.pk, removed.pk],
    )


def shadow_comparison(client, user):
    document = c.upload(client)
    c.ack(document.pk)
    _, request_id = c.expect_ids(
        client,
        c.DATE_QUERY,
        [document.pk],
        scope=[document.pk],
    )
    events = c.proxy_request("/__stats")
    rt.check(
        any(
            item["request_id"] == request_id and item["path"] == "/internal/v1/search"
            for item in events
        ),
        "SHADOW_EXTERNAL_QUERY_MISSING",
    )
    c.shadow_log(request_id)


def shadow_failure(client, user):
    document = c.upload(client)
    c.ack(document.pk)
    with c.fault("unavailable"):
        _, request_id = c.expect_ids(
            client,
            c.DATE_QUERY,
            [document.pk],
            scope=[document.pk],
        )
        c.shadow_log(request_id, error=True)


def shadow_divergence(client, user):
    from documents.search.remote.client import SearchClient

    document = c.upload(client)
    state = c.ack(document.pk)
    try:
        # Controlled missing remote entry; do not change local acknowledgements.
        # A repeated same-revision DELETE can then be repaired by a newer local revision.
        with SearchClient() as remote:
            remote.delete_document(document.pk, version=state.source_version + 1)
        _, request_id = c.expect_ids(
            client,
            c.DATE_QUERY,
            [document.pk],
            scope=[document.pk],
        )
        c.shadow_log(request_id, divergence=True)
    finally:
        c.patch(client, document, title=document.title + "repairone")
        c.patch(client, document, title=document.title + "repairtwo")
        c.ack(document.pk, newer_than=state.source_version + 1)


def upload_text_pdf(client, user):
    from documents.models import Document

    document = c.upload(client)
    keyword = c.expected_ocr(document)
    c.ack(document.pk)
    body = c.get_document(client, document.pk)
    rt.check(
        body["content"] == document.get_effective_content(),
        "PERSISTED_CONTENT_HTTP_MISMATCH",
    )
    c.expect_ids(client, keyword, [document.pk], scope=[document.pk])
    rt.check(
        Document.objects.filter(original_filename=document.original_filename).count()
        == 1,
        "INDEX_CREATED_ORM_DUPLICATE",
    )


def ocr_image_pdf(client, user):
    document = c.upload(client, scanned=True)
    keyword = c.expected_ocr(document)
    rt.check(
        document.archive_path is not None and document.archive_path.is_file(),
        "OCR_ARCHIVE_MISSING",
    )
    c.ack(document.pk)
    c.expect_ids(client, keyword, [document.pk], scope=[document.pk])
    c.get_document(client, document.pk)
    # Host asserts the existing OCR task/correlation conventions against logs.
    return {"ocr_kind": os.environ["SEARCH_E2E_OCR_KIND"]}


def title_and_nonmatch(client, user):
    keyword = "capstonetitle" + uuid.uuid4().hex
    match = c.upload(client, title=keyword)
    other = c.upload(client, title="capstoneunrelated" + uuid.uuid4().hex)
    c.ack(match.pk)
    c.ack(other.pk)
    rt.check(
        keyword not in match.get_effective_content(),
        "TITLE_NOT_DISTINCT_FROM_OCR",
    )
    c.expect_ids(client, keyword, [match.pk], scope=[match.pk, other.pk])
    c.expect_ids(client, "absent" + uuid.uuid4().hex, [], scope=[match.pk, other.pk])


def filters_and_pagination(client, user):
    from documents.models import Correspondent
    from documents.models import DocumentType
    from documents.models import Tag

    keyword = "capstonefilter" + uuid.uuid4().hex
    tag = Tag.objects.create(name=keyword)
    correspondent = Correspondent.objects.create(name=keyword)
    doc_type = DocumentType.objects.create(name=keyword)
    documents = []
    for number in range(5):
        selected = number in {2, 4}  # Matching rows must be filtered before slicing.
        metadata = (
            {
                "tags": str(tag.pk),
                "correspondent": str(correspondent.pk),
                "document_type": str(doc_type.pk),
            }
            if selected
            else {}
        )
        document = c.upload(
            client,
            title=keyword + " " + str(number),
            metadata=metadata,
        )
        c.ack(document.pk)
        documents.append(document)
    ids = [doc.pk for doc in documents]
    selected = [ids[2], ids[4]]
    for filters in (
        {"tags__id": tag.pk},
        {"correspondent__id": correspondent.pk},
        {"document_type__id": doc_type.pk},
        {
            "tags__id": tag.pk,
            "correspondent__id": correspondent.pk,
            "document_type__id": doc_type.pk,
            "created__gte": "2026-06-01",
            "created__lte": "2026-06-30",
        },
    ):
        pages = []
        for page in (1, 2):
            payload, _ = c.public_search(
                client,
                keyword,
                ids=ids,
                ordering="id",
                page=page,
                page_size=1,
                **filters,
            )
            rt.check(
                payload["count"] == 2 and len(payload["results"]) == 1,
                "FILTERS_APPLIED_AFTER_PAGINATION",
            )
            rt.check(bool(payload["next"]) == (page == 1), "NEXT_PAGE_LINK_MISMATCH")
            rt.check(
                bool(payload["previous"]) == (page == 2),
                "PREVIOUS_PAGE_LINK_MISMATCH",
            )
            pages += [row["id"] for row in payload["results"]]
        rt.check(pages == selected, "FILTERED_PAGE_IDS_MISMATCH")
    c.expect_ids(client, keyword, list(reversed(ids)), scope=ids, ordering="-id")
    c.expect_ids(client, keyword, ids, scope=ids, ordering="created")
    payload, _ = c.public_search(client, keyword, ids=ids, ordering="-score")
    rt.check(
        payload["count"] == len(ids)
        and {row["id"] for row in payload["results"]} == set(ids),
        "RELEVANCE_RESULTS_MISMATCH",
    )
    scores = [row.get("__search_hit__", {}).get("score") for row in payload["results"]]
    rt.check(
        all(score is not None for score in scores)
        and scores == sorted(scores, reverse=True),
        "RELEVANCE_ORDER_MISMATCH",
    )
    c.expect_ids(client, keyword, [], scope=ids, created__gte="2030-01-01")
    # DRF's existing public contract is 404 for an out-of-range page.
    c.public_search(client, keyword, ids=ids, page=10, page_size=1, expected_status=404)


def authorization(client, user):
    from guardian.shortcuts import remove_perm

    from paperless_testing.permissions import grant_object

    keyword = "capstoneprivate" + uuid.uuid4().hex
    private = c.upload(client, title=keyword + " confidential")
    c.ack(private.pk)
    with c.other_client() as (viewer, other):
        own = c.upload(viewer, title=keyword + " other")
        c.ack(own.pk)
        ids = [private.pk, own.pk]
        c.expect_ids(client, keyword, [private.pk], scope=ids, page_size=1)
        body, _ = c.expect_ids(viewer, keyword, [own.pk], scope=ids, page_size=1)
        rt.check(
            private.title not in str(body)
            and str(private.pk) not in [str(value) for value in body.get("all", [])],
            "PRIVATE_SNIPPET_OR_SELECTION_LEAK",
        )
        response = viewer.get(f"/api/documents/{private.pk}/")
        rt.check(response.status_code in {403, 404}, "PRIVATE_DETAIL_ACCESSIBLE")
        grant_object(other, private, "view_document")
        c.expect_ids(viewer, keyword, ids, scope=ids, ordering="id")
        remove_perm("view_document", other, private)
        c.expect_ids(viewer, keyword, [own.pk], scope=ids)
        c.expect_ids(viewer, private.title, [], scope=[private.pk])
