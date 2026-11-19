"""Faults against an exclusive test proxy, actual Celery recovery and restarts."""
# ruff: noqa: INP001

import os

import ocr_e2e_runtime as rt
import search_e2e_common as c


def pending_error(pk):
    from documents.models import SearchSyncState

    def pending():
        state = SearchSyncState.objects.get(document_id=pk)
        return (
            state
            if state.last_error and state.last_synced_version < state.source_version
            else None
        )

    return c.poll(pending, "PENDING_SYNC_ERROR_NOT_RECORDED")


def reconcile_outage(client, user):
    with c.fault("unavailable"):
        document = c.upload(client)
        state = pending_error(document.pk)
        rt.check(
            state.last_attempt_at is not None and state.last_synced_at is None,
            "SYNC_REPORTED_FAKE_SUCCESS",
        )
        c.public_search(client, document.title, ids=[document.pk], expected_status=503)
    c.administrative_sync("reconcile")
    c.ack(document.pk)
    c.expect_ids(client, document.title, [document.pk], scope=[document.pk])


def query_failure(client, user, mode, expected_status):
    document = c.upload(client)
    before = c.ack(document.pk)
    # Establish a successful external read before injecting the failure, so a
    # cutover rejection cannot masquerade as the expected transport error.
    c.expect_ids(client, c.DATE_QUERY, [document.pk], scope=[document.pk])
    with c.fault(mode):
        body, _ = c.public_search(
            client,
            c.DATE_QUERY,
            ids=[document.pk],
            expected_status=expected_status,
        )
        rt.check(
            os.environ["PAPERLESS_SEARCH_SERVICE_TOKEN"] not in str(body),
            "M2M_TOKEN_LEAKED",
        )
        c.patch(client, document, title=document.title + " recovered")
        state = pending_error(document.pk)
        rt.check(
            state.source_version > before.source_version,
            "FAILED_REVISION_NOT_RETAINED",
        )
    c.administrative_sync("reconcile", retry_permanent=True)
    c.ack(document.pk)
    c.expect_ids(client, c.DATE_QUERY, [document.pk], scope=[document.pk])


def timeout(client, user):
    query_failure(client, user, "timeout", 504)


def invalid_m2m(client, user):
    query_failure(client, user, "credential", 502)


def http_error(client, user):
    query_failure(client, user, "error", 502)


def prepare_restart(client, user):
    document = c.upload(client)
    c.ack(document.pk)
    if os.environ["SEARCH_E2E_CASE"] == "worker_restart":
        c.proxy_request("/__fault", mode="unavailable")
        c.patch(client, document, title=document.title + " recovered")
        pending_error(document.pk)
    return {"restart_document_id": document.pk}


def verify_restart(client, user):
    from documents.models import Document

    pk = int(os.environ["SEARCH_E2E_RESTART_DOCUMENT_ID"])
    rt.check(
        Document.objects.filter(pk=pk, root_document__isnull=True).exists(),
        "RESTART_LOST_ROOT",
    )
    c.proxy_request("/__fault", mode="healthy")
    if os.environ["SEARCH_E2E_CASE"] == "worker_restart":
        c.administrative_sync("reconcile")
    c.ack(pk)
    c.expect_ids(client, c.DATE_QUERY, [pk], scope=[pk])
    c.get_document(client, pk)
