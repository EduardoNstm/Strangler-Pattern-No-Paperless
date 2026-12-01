"""Real uploads, OCR, public search, IAM, filters and pagination."""
# ruff: noqa: INP001

import hashlib
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import ocr_e2e_runtime as rt
import search_e2e_common as c
from benchmark_metrics import public_search_cases
from benchmark_metrics import summarize_latencies


def activate_external(client, user):
    return {"activated_generation": c.activate_external(user)}


def concurrent_uploads(client, user):
    from documents.models import Document

    def submit(number):
        seed = uuid.uuid4().hex
        filename = "parallel-" + seed + ".pdf"
        started = time.perf_counter()
        with httpx.Client(
            base_url="http://127.0.0.1:8000",
            trust_env=False,
            timeout=60,
            auth=(os.environ["OCR_E2E_USERNAME"], os.environ["OCR_E2E_PASSWORD"]),
        ) as connection:
            response = connection.post(
                "/api/documents/post_document/",
                data={"title": "parallel" + seed},
                files={
                    "document": (
                        filename,
                        c.text_pdf("BIBLIOTECA " + seed),
                        "application/pdf",
                    ),
                },
            )
        rt.check(response.status_code == 200, "CONCURRENT_UPLOAD_HTTP_FAILED")
        task_id = response.json()
        rt.check(isinstance(task_id, str), "CONCURRENT_UPLOAD_TASK_MISSING")
        return filename, task_id, time.perf_counter() - started

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=10) as pool:
        submitted = list(pool.map(submit, range(10)))
    rt.check(len({item[1] for item in submitted}) == 10, "CONCURRENT_TASK_DUPLICATION")
    identifiers, queue_waits, ingestion_times, indexing_lags, visibility = (
        [],
        [],
        [],
        [],
        [],
    )
    for filename, task_id, _ in submitted:
        # Wait and inspect ORM on the main thread; no shared diagnostic context
        # or Django connections are used by the upload threads.
        rt.CONTEXT["task_id"] = task_id
        task = rt.wait_for_task(task_id)
        rt.check(task.status.upper() == "SUCCESS", "CONCURRENT_CONSUMPTION_FAILED")
        rt.check(
            task.date_created and task.date_started and task.date_done,
            "CONCURRENT_TIMING_MISSING",
        )
        queue_waits.append((task.date_started - task.date_created).total_seconds())
        ingestion_times.append((task.date_done - task.date_created).total_seconds())
        document = Document.objects.get(original_filename=filename, owner=user)
        rt.check(document.source_path.is_file(), "CONCURRENT_ORIGINAL_MISSING")
        receipt = c.ack(document.pk)
        indexing_lags.append((receipt.last_synced_at - document.added).total_seconds())
        c.expect_ids(client, document.title, [document.pk], scope=[document.pk])
        visibility.append(time.perf_counter() - started)
        identifiers.append(document.pk)
    rt.check(len(set(identifiers)) == 10, "CONCURRENT_DOCUMENT_DUPLICATION")
    return {
        "concurrency": 10,
        "documents": len(identifiers),
        "upload_http_seconds": [item[2] for item in submitted],
        "end_to_end_seconds": time.perf_counter() - started,
        "queue_wait_seconds": queue_waits,
        "ingestion_seconds": ingestion_times,
        "document_to_index_receipt_seconds": indexing_lags,
        "search_visibility_upper_bound_seconds": visibility,
    }


def legacy_search_benchmark(client, user):
    """Measure real HTTP requests against Tantivy and SEARCH on the same corpus."""
    import io

    from django.core.management import call_command

    from documents.models import Document
    from documents.search.remote.authorization import SearchAuthorizationScopeResolver

    target = c.upload(client)
    c.ack(target.pk)
    c.activate_external(user)
    scope = SearchAuthorizationScopeResolver().resolve(user)
    documents = Document.objects.filter(pk__in=scope.allowed_document_ids).order_by(
        "pk",
    )
    corpus = [(doc.pk, doc.checksum) for doc in documents]
    rt.check(bool(corpus), "BENCHMARK_CORPUS_EMPTY")
    queries = public_search_cases(
        target.title, c.expected_ocr(target), target.pk, "absent" + uuid.uuid4().hex,
    )
    warmup = len(queries) * 3
    measurements = len(queries) * 25
    authenticated = client.post(
        "/api/token/",
        json={
            "username": os.environ["OCR_E2E_USERNAME"],
            "password": os.environ["OCR_E2E_PASSWORD"],
        },
    )
    rt.check(authenticated.status_code == 200, "BENCHMARK_AUTHENTICATION_FAILED")
    headers = {"Authorization": "Token " + authenticated.json()["token"]}
    results = {}
    expected = {}
    try:
        for mode in ("legacy", "external"):
            call_command(
                "search_cutover",
                mode,
                apply=True,
                probe_user_id=user.pk,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            samples = []
            per_query = {item["name"]: [] for item in queries}
            # Both paths receive the same warmup and measured requests. Include
            # IAM, HTTP serialization and hydration in both measurements.
            for number in range(warmup + measurements):
                query_number = number % len(queries)
                scenario = queries[query_number]
                started = time.perf_counter()
                response = client.get(
                    "/api/documents/",
                    auth=None,
                    headers=headers,
                    params={
                        "ordering": "id",
                        "page_size": 100,
                        **scenario["params"],
                    },
                )
                elapsed = time.perf_counter() - started
                rt.check(response.status_code == 200, "BENCHMARK_HTTP_FAILED")
                body = response.json()
                identity = (body["count"], [doc["id"] for doc in body["results"]])
                if query_number not in expected:
                    expected[query_number] = identity
                    rt.check(
                        (body["count"] > 0) == scenario["positive"],
                        "BENCHMARK_QUERY_EXPECTATION_FAILED",
                    )
                rt.check(
                    identity == expected[query_number], "BENCHMARK_RESULT_DIVERGENCE",
                )
                if number >= warmup:
                    samples.append(elapsed)
                    per_query[scenario["name"]].append(elapsed)
            results[mode] = {
                **summarize_latencies(samples),
                "warmup": warmup,
                "query_variants": len(queries),
                "per_query": {
                    name: summarize_latencies(values)
                    for name, values in per_query.items()
                },
            }
    finally:
        c.activate_external(user)
    results["p95_ratio_external_to_legacy"] = (
        results["external"]["p95_ms"] / results["legacy"]["p95_ms"]
    )
    return {
        "benchmark": results,
        "baseline": "actual_tantivy_http",
        "corpus_size": len(corpus),
        "corpus_sha256": hashlib.sha256(
            json.dumps(corpus, separators=(",", ":")).encode(),
        ).hexdigest(),
    }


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
            remote.delete_document(document.pk, source_version=state.source_version + 1)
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
