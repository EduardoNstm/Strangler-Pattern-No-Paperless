"""Bounded generation-bound reconciliation; publication alone is never proof."""

from collections import Counter
from contextlib import nullcontext

from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.db.models import Max
from django.utils import timezone

from documents.models import Document
from documents.models import SearchAuditEntry
from documents.models import SearchIndexAudit
from documents.models import SearchSyncState
from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.mapper import get_search_documents
from documents.search.remote.reconciliation import SyncRunError
from documents.search.remote.reconciliation import discovery_lease
from documents.search.remote.reconciliation import renew_lease
from documents.search.remote.sync import delivery_reset
from documents.search.remote.sync import publish_document_search_sync
from documents.search.remote.sync import schedule_document_search_sync


def watermark():
    return SearchSyncState.objects.aggregate(value=Max("updated_at"))["value"]


def pending():
    return (
        SearchSyncState.objects.exclude(
            last_synced_version=F("source_version"),
        ).exists()
        or SearchSyncState.objects.exclude(blocked_reason="").exists()
    )


def run_remote_audit(
    client,
    *,
    resume=None,
    dry_run=False,
    repair=False,
    batch_size=100,
    max_batches=1,
):
    if not 1 <= batch_size <= 1000 or not 1 <= max_batches <= 100:
        raise SyncRunError("Audit batches exceed the supported limit.")
    generation = client.get_capabilities(include_search_features=True).index_generation
    expected = getattr(getattr(client, "config", None), "index_generation", None)
    if isinstance(expected, str) and expected and expected != generation:
        raise SyncRunError("Active generation differs from the expected generation.")
    audit = (
        SearchIndexAudit.objects.get(pk=resume)
        if resume
        else SearchIndexAudit(
            generation=generation,
            dry_run=dry_run,
            watermark=watermark(),
        )
    )
    if audit.generation != generation or audit.dry_run != dry_run:
        raise SyncRunError(
            "Audit generation or dry-run policy changed; start a new audit.",
        )
    if audit.phase == "completed":
        return audit
    audit.error = ""
    with nullcontext(None) if dry_run else discovery_lease() as owner:
        if resume and not dry_run:
            audit.refresh_from_db()
            if audit.phase == "completed":
                return audit
        if audit.phase == "waiting":
            if pending():
                return audit
            # Repairs must be observed through a NEW PIT, not the snapshot
            # acquired before the worker receipts arrived.
            audit.phase, audit.cursor, audit.last_document_id = "inventory", None, 0
            audit.discrepancies, audit.watermark = {}, watermark()
            if not dry_run:
                audit.entries.all().delete()
        counts = Counter(audit.discrepancies)
        preview_ids = set()

        def save():
            audit.discrepancies = dict(counts)
            if not dry_run:
                with transaction.atomic():
                    renew_lease(owner)
                    audit.save()
                    if counts or audit.error or audit.phase == "diverged":
                        SearchIndexAudit.objects.filter(
                            generation=generation,
                            phase="completed",
                            dry_run=False,
                        ).exclude(pk=audit.pk).update(
                            error="SupersededByInventoryFailure",
                        )
                        transaction.on_commit(
                            lambda: cache.delete("search-external-readiness"),
                        )

        def compare(item, state, *, category=None):
            if category is None:
                if item is None:
                    category = "missing"
                elif state is None:
                    category = "extra"
                elif item.source_version > state.source_version:
                    category = "future_revision"
                elif item.source_version < state.source_version:
                    category = "old_revision"
                elif item.deleted != (state.desired_operation == "DELETE"):
                    category = "tombstone"
                elif not item.deleted and item.payload_checksum != state.payload_hash:
                    category = "checksum"
            if category is None:
                return
            counts[category] += 1
            if dry_run or not repair:
                return
            doc_id = item.document_id if item else state.document_id
            # HTTP has already finished. Lock only while installing a newer
            # desired revision; fence both stale workers and duplicate repairs.
            with transaction.atomic():
                renew_lease(owner)
                root = (
                    Document.global_objects.select_for_update()
                    .filter(pk=doc_id, root_document=None)
                    .first()
                )
                if root is not None and not root.is_deleted:
                    schedule_document_search_sync(doc_id, publish=False)
                state, _ = SearchSyncState.objects.select_for_update().get_or_create(
                    document_id=doc_id,
                    defaults={"desired_operation": "DELETE", "payload_hash": ""},
                )
                remote_version = item.source_version if item else 0
                if root is None or root.is_deleted:
                    if state.desired_operation != "DELETE":
                        state.source_version += 1
                    state.desired_operation, state.payload_hash = "DELETE", ""
                if remote_version >= 2**63 - 1:
                    state.blocked_reason = "RevisionExhausted"
                    state.last_error = "RevisionExhausted"
                    state.save()
                    return
                if state.source_version <= remote_version:
                    state.source_version = remote_version + 1
                for name, value in delivery_reset().items():
                    setattr(state, name, value)
                state.save()
                version = state.source_version
            publish_document_search_sync(doc_id, version, replay=True)
            audit.repairs += 1

        save()
        try:
            for _ in range(max_batches if audit.phase == "inventory" else 0):
                page = client.inventory(
                    cursor=audit.cursor,
                    page_size=batch_size,
                    index_generation=generation,
                )
                if page.index_generation != generation:
                    raise SyncRunError("Inventory generation changed.")
                ids = [item.document_id for item in page.items]
                if ids != sorted(set(ids)) or (
                    ids and ids[0] <= audit.last_document_id
                ):
                    raise SyncRunError("Inventory order is inconsistent.")
                end = ids[-1] if ids else audit.last_document_id
                states = {
                    state.document_id: state
                    for state in SearchSyncState.objects.filter(document_id__in=ids)
                }
                for item in page.items:
                    compare(item, states.get(item.document_id))
                preview_ids.update(ids)
                if not dry_run:
                    SearchAuditEntry.objects.bulk_create(
                        [SearchAuditEntry(audit=audit, document_id=pk) for pk in ids],
                        ignore_conflicts=True,
                    )
                audit.cursor, audit.last_document_id = page.next_cursor, end
                save()
                if page.next_cursor is None:
                    audit.phase, audit.last_document_id = "local", 0
                    save()
                    break
            if audit.phase == "local" and (
                not dry_run or (audit.started_at and audit.cursor is None)
            ):
                for _ in range(max_batches):
                    states = list(
                        SearchSyncState.objects.filter(
                            document_id__gt=audit.last_document_id,
                        ).order_by("document_id")[:batch_size],
                    )
                    documents = get_search_documents(s.document_id for s in states)
                    seen = (
                        set(
                            SearchAuditEntry.objects.filter(
                                audit=audit,
                                document_id__in=[s.document_id for s in states],
                            ).values_list("document_id", flat=True),
                        )
                        if not dry_run
                        else preview_ids
                    )
                    for state in states:
                        document = documents.get(state.document_id)
                        if document is None:
                            if state.desired_operation != "DELETE":
                                compare(None, state, category="local_tombstone")
                        elif state.desired_operation != "UPSERT":
                            compare(None, state, category="local_operation")
                        elif (
                            search_payload_hash(
                                state.document_id,
                                document_to_search_payload(
                                    document, state.source_version,
                                ),
                            )
                            != state.payload_hash
                        ):
                            compare(None, state, category="local_checksum")
                        if state.document_id not in seen:
                            compare(None, state)
                        audit.last_document_id = state.document_id
                    save()
                    if len(states) < batch_size:
                        if any(counts.values()):
                            audit.phase = (
                                "waiting" if repair and not dry_run else "diverged"
                            )
                        elif pending() or audit.watermark != watermark():
                            audit.phase = "waiting"
                        elif (
                            Document.objects.filter(root_document=None)
                            .exclude(
                                pk__in=SearchSyncState.objects.filter(
                                    desired_operation="UPSERT",
                                ).values("document_id"),
                            )
                            .exists()
                        ):
                            raise SyncRunError(
                                "Local discovery must be completed before remote verification.",
                            )
                        elif client.get_capabilities().index_generation != generation:
                            raise SyncRunError(
                                "Active generation changed during verification.",
                            )
                        else:
                            audit.phase, audit.verified_at = "completed", timezone.now()
                        save()
                        if not dry_run:
                            cache.delete("search-external-readiness")
                        break
        except SearchContractError:
            if audit.cursor and not dry_run:
                # Signed PIT cursors expire. Keep repairs/receipts, discard only
                # this audit's observations and resume with a fresh snapshot.
                audit.entries.all().delete()
                audit.cursor, audit.last_document_id, audit.phase = None, 0, "inventory"
                audit.watermark = watermark()
                counts.clear()
                audit.error = "InventorySnapshotExpired"
                save()
                return audit
            raise
        except Exception as error:
            audit.error = type(error).__name__[:100]
            save()
            raise
    return audit
