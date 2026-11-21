"""Eventual updates, tombstones, source revisions and versioned logical roots."""
# ruff: noqa: INP001

import uuid

import ocr_e2e_runtime as rt
import search_e2e_common as c


def remote_ids(query, user, ids):
    from documents.search.remote.client import SearchClient
    from documents.search.remote.schemas import SearchAuthorizationScope
    from documents.search.remote.schemas import SearchQuery

    with SearchClient() as remote:
        result = remote.search_documents(
            SearchQuery(query=query),
            scope=SearchAuthorizationScope(
                user_id=user.pk,
                allowed_document_ids=tuple(ids),
            ),
        )
    rt.check(
        result.pagination.total == len(result.results),
        "REMOTE_DUPLICATE_OR_COUNT_MISMATCH",
    )
    return [hit.document_id for hit in result.results]


def update(client, user):
    original = "capstoneoriginal" + uuid.uuid4().hex
    new = "capstoneupdated" + uuid.uuid4().hex
    document = c.upload(client, title=original)
    before = c.ack(document.pk)
    c.expect_ids(client, original, [document.pk], scope=[document.pk])
    c.patch(client, document, title=new)
    c.ack(document.pk, newer_than=before.source_version)
    c.expect_ids(client, new, [document.pk], scope=[document.pk])
    c.expect_ids(client, original, [], scope=[document.pk])
    rt.check(
        remote_ids(new, user, [document.pk]) == [document.pk],
        "UPDATED_INDEX_DUPLICATED",
    )


def delete_restore_hard_delete(client, user):
    from documents.models import Document

    document = c.upload(client)
    keyword = document.title
    before = c.ack(document.pk)
    c.expect_ids(client, keyword, [document.pk], scope=[document.pk])
    c.delete(client, document)
    deleted = c.ack(document.pk, operation="DELETE", newer_than=before.source_version)
    rt.check(
        remote_ids(keyword, user, [document.pk]) == [],
        "REMOTE_DELETE_NOT_APPLIED",
    )
    c.expect_ids(client, keyword, [], scope=[document.pk])
    c.trash(client, document, "restore")
    restored = c.ack(document.pk, newer_than=deleted.source_version)
    rt.check(
        c.get_document(client, document.pk)["owner"] == user.pk,
        "RESTORE_OWNER_CHANGED",
    )
    c.expected_ocr(document)
    c.expect_ids(client, keyword, [document.pk], scope=[document.pk])
    c.delete(client, document)
    c.ack(document.pk, operation="DELETE", newer_than=restored.source_version)
    c.trash(client, document, "empty")
    c.poll(
        lambda: not Document.global_objects.filter(pk=document.pk).exists(),
        "HARD_DELETE_TIMEOUT",
    )
    c.ack(document.pk, operation="DELETE")
    rt.check(
        remote_ids(keyword, user, [document.pk]) == [],
        "HARD_DELETE_REINTRODUCED_DOCUMENT",
    )


def idempotency_and_stale_event(client, user):
    from documents.models import Document
    from documents.models import SearchSyncState
    from documents.search.remote.client import SearchClient
    from documents.search.remote.exceptions import SearchVersionConflictError
    from documents.search.remote.mapper import document_to_search_payload
    from documents.tasks import sync_document_to_search

    document = c.upload(client)
    state = c.ack(document.pk)
    old_payload = document_to_search_payload(document, state.source_version)
    with SearchClient() as remote:
        for _ in range(2):
            result = remote.upsert_document(document.pk, old_payload)
            rt.check(
                result.status == "completed"
                and result.source_version == state.source_version,
                "IDEMPOTENT_UPSERT_NOT_CONFIRMED",
            )
    # Replay through the real registered task and broker, never eager apply().
    tasks = [
        sync_document_to_search.apply_async(
            args=(document.pk,),
            kwargs={"replay": True},
        )
        for _ in range(2)
    ]
    c.poll(lambda: all(task.ready() for task in tasks), "SYNC_REPLAY_TIMEOUT")
    rt.check(all(task.successful() for task in tasks), "SYNC_REPLAY_FAILED")
    c.ack(document.pk)
    c.expect_ids(client, document.title, [document.pk], scope=[document.pk])
    rt.check(
        Document.objects.filter(original_filename=document.original_filename).count()
        == 1,
        "REPLAY_CREATED_ORM_DUPLICATE",
    )
    c.patch(client, document, title="capstonenewrevision" + uuid.uuid4().hex)
    revised = c.ack(document.pk, newer_than=state.source_version)
    with SearchClient() as remote:
        rejected = False
        try:
            remote.upsert_document(document.pk, old_payload)
        except SearchVersionConflictError:
            rejected = True
        rt.check(rejected, "OLD_UPSERT_ACCEPTED_AFTER_UPDATE")
    c.delete(client, document)
    tombstone = c.ack(
        document.pk,
        operation="DELETE",
        newer_than=revised.source_version,
    )
    with SearchClient() as remote:
        for _ in range(2):
            remote.delete_document(document.pk, source_version=tombstone.source_version)
        rejected = False
        try:
            remote.upsert_document(document.pk, old_payload)
        except SearchVersionConflictError:
            rejected = True
        rt.check(rejected, "STALE_EVENT_RESURRECTED_DELETION")
    rt.check(
        remote_ids(old_payload.title, user, [document.pk]) == [],
        "DELETED_DOCUMENT_REAPPEARED",
    )
    rt.check(
        SearchSyncState.objects.filter(document_id=document.pk).count() == 1,
        "DUPLICATED_SYNC_STATE",
    )


def versioned_document(client, user):
    from documents.models import Document
    from documents.models import SearchSyncState

    root = c.upload(client)
    before = c.ack(root.pk)
    version = c.upload(client, scanned=True, version_of=root.pk)
    c.ack(root.pk, newer_than=before.source_version)
    rt.check(
        Document.objects.filter(root_document=root).count() == 1,
        "VERSION_NOT_ATTACHED_TO_ROOT",
    )
    rt.check(
        not SearchSyncState.objects.filter(document_id=version.pk).exists(),
        "VERSION_INDEXED_AS_LOGICAL_DOCUMENT",
    )
    body = c.get_document(client, root.pk)
    rt.check(body["content"] == version.content, "LATEST_VERSION_NOT_PUBLIC_CONTENT")
    c.expect_ids(
        client,
        c.expected_ocr(version),
        [root.pk],
        scope=[root.pk, version.pk],
    )
    rt.check(
        remote_ids(root.title, user, [root.pk, version.pk]) == [root.pk],
        "VERSION_DUPLICATED_REMOTE_ROOT",
    )
