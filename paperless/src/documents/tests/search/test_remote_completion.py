"""Executable adapter and producer-boundary coverage for completed consumers."""

import json
from unittest import mock

import httpx
import pytest
from django.core.management import call_command
from guardian.shortcuts import remove_perm
from jsonschema import Draft202012Validator

from documents.models import CustomField
from documents.models import CustomFieldInstance
from documents.models import Document
from documents.models import DocumentBarcode
from documents.models import Note
from documents.models import SearchSyncState
from documents.search.remote.audit import run_remote_audit
from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.client import SearchClient
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.documents import DocumentSearchPlan
from documents.search.remote.documents import execute_document_search
from documents.search.remote.documents import translate_document_query
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchUnavailableError
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.mapper import get_search_document
from documents.search.remote.mapper import get_search_documents
from documents.search.remote.tasks import recover_search_index
from documents.search.remote.tasks import sync_document_to_search
from documents.search.remote.wire import InventoryResponse
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global
from paperless_testing.permissions import grant_object
from paperless_testing.search_contract import CONTRACT
from paperless_testing.search_contract import GENERATION

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "params,mode",
    [
        ({"text": "ank voice"}, "simple"),
        ({"title_search": "invoice"}, "title"),
        ({"query": 'content:"bank payment" AND NOT tag:paid'}, "advanced"),
        ({"query": "created:2026-01-03"}, "advanced"),
        ({"query": "notes.user:alice"}, "advanced"),
        ({"query": "asn:[1 TO 20]"}, "advanced"),
    ],
)
def test_translated_queries_execute_through_external_client(params, mode, settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    user = UserFactory()
    grant_global(user, "view_document")
    document = DocumentFactory(owner=user)
    query = translate_document_query(params)
    assert query.mode == mode
    observed = []

    def respond(request):
        body = json.loads(request.content)
        Draft202012Validator(CONTRACT["schemas"]["SearchRequest"]).validate(body)
        observed.append(body)
        return httpx.Response(
            200,
            json={
                "results": [{"document_id": document.pk}],
                "pagination": {"page": 1, "page_size": 20, "total": 1},
            },
        )

    client = SearchClient(
        SearchServiceConfig(url="https://search.internal", token="test-only"),
    )
    client._session = httpx.Client(
        base_url="https://search.internal",
        transport=httpx.MockTransport(respond),
    )
    with client:
        page = execute_document_search(
            user,
            DocumentSearchPlan(query, type(document).objects.all(), last_page=False),
            client=client,
            include_all_ids=True,
        )
    assert page.all_ids == [document.pk]
    assert observed[0]["authorization_scope"]["allowed_document_ids"] == [document.pk]
    if mode == "advanced":
        assert observed[0]["query"] == ""
        assert "startchar" not in json.dumps(observed[0]["ast"])


def test_complete_metadata_is_prefetched_and_typed(settings, django_assert_num_queries):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    user = UserFactory(username="author")
    document = DocumentFactory(original_filename="source.pdf")
    Note.objects.create(document=document, user=user, note="note")
    field = CustomField.objects.create(
        name="Priority",
        data_type=CustomField.FieldDataType.INT,
    )
    CustomFieldInstance.objects.create(document=document, field=field, value_int=9)
    DocumentBarcode.objects.create(
        document=document,
        page=1,
        value="1234",
        format="Code128",
    )
    loaded = get_search_document(document.pk)
    with django_assert_num_queries(0):
        metadata = document_to_search_payload(loaded, 4).public_metadata
    assert metadata.notes[0].user == "author"
    assert metadata.custom_fields[0].typed_value == 9
    assert metadata.custom_fields[0].data_type == "integer"
    assert metadata.barcodes[0].value == "1234"


def test_projection_batch_uses_constant_reads(settings, django_assert_num_queries):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    documents = DocumentFactory.create_batch(4)
    # A TestCase transaction already exists: root, tags, barcodes, notes,
    # custom fields and effective versions. This count does not grow per root.
    with django_assert_num_queries(8):
        loaded = get_search_documents(document.pk for document in documents)
    with django_assert_num_queries(0):
        assert len([document_to_search_payload(doc, 1) for doc in loaded.values()]) == 4


def test_note_and_author_changes_invalidate_projection(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    user = UserFactory()
    with mock.patch("documents.search.remote.sync.publish_document_search_sync"):
        document = DocumentFactory()
        before = SearchSyncState.objects.get(pk=document.pk).source_version
        Note.objects.create(document=document, user=user, note="first")
        assert SearchSyncState.objects.get(pk=document.pk).source_version == before + 1
        user.username = "renamed"
        user.save()
        assert SearchSyncState.objects.get(pk=document.pk).source_version == before + 2


def test_quarantine_is_terminal_and_administrative_retry_is_fenced(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    settings.SEARCH_SYNC_MAX_ATTEMPTS = 1
    with (
        mock.patch("documents.search.remote.sync.publish_document_search_sync"),
        mock.patch("documents.search.remote.tasks.SearchClient") as factory,
    ):
        document = DocumentFactory()
        factory.return_value.__enter__.return_value.upsert_document.side_effect = (
            SearchUnavailableError()
        )
        with pytest.raises(SearchUnavailableError):
            sync_document_to_search(document.pk)
        state = SearchSyncState.objects.get(pk=document.pk)
        assert state.blocked_reason == "Quarantined"
        assert state.next_retry_at is None
        assert recover_search_index() == 0
        sync_document_to_search(document.pk)
        assert (
            factory.return_value.__enter__.return_value.upsert_document.call_count == 1
        )
        with pytest.raises(Exception):
            call_command(
                "search_retry",
                document.pk,
                expected_version=state.source_version + 1,
            )
        call_command("search_retry", document.pk, expected_version=state.source_version)
        state.refresh_from_db()
        assert state.blocked_reason == ""


def test_remote_audit_waits_for_receipts_then_observes_a_new_inventory(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with mock.patch("documents.search.remote.sync.publish_document_search_sync"):
        document = DocumentFactory()
    state = SearchSyncState.objects.get(pk=document.pk)
    client = mock.Mock()
    client.get_capabilities.return_value.index_generation = GENERATION
    client.inventory.side_effect = lambda **kwargs: InventoryResponse(
        index_generation=GENERATION,
        items=[
            {
                "document_id": document.pk,
                "source_version": state.source_version,
                "payload_checksum": state.payload_hash,
                "deleted": False,
            },
        ],
        next_cursor=None,
    )
    audit = run_remote_audit(client, repair=True)
    assert audit.phase == "waiting"
    assert audit.verified_at is None
    SearchSyncState.objects.filter(pk=state.pk).update(
        last_synced_version=state.source_version,
    )
    audit = run_remote_audit(client, resume=audit.pk, repair=True)
    assert audit.phase == "completed"
    assert client.inventory.call_count == 2


@pytest.mark.parametrize("repair", [False, True])
def test_remote_audit_detects_database_projection_outside_signals(settings, repair):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with mock.patch("documents.search.remote.sync.publish_document_search_sync"):
        document = DocumentFactory()
    state = SearchSyncState.objects.get(pk=document.pk)
    SearchSyncState.objects.filter(pk=state.pk).update(
        last_synced_version=state.source_version,
    )
    old_version, old_hash = state.source_version, state.payload_hash
    Document.objects.filter(pk=document.pk).update(title="bulk change")
    client = mock.Mock()
    client.get_capabilities.return_value.index_generation = GENERATION

    def inventory(**kwargs):
        return InventoryResponse(
            index_generation=GENERATION,
            items=[
                {
                    "document_id": document.pk,
                    "source_version": state.source_version,
                    "payload_checksum": state.payload_hash,
                    "deleted": False,
                },
            ],
            next_cursor=None,
        )

    client.inventory.side_effect = inventory
    with mock.patch("documents.search.remote.audit.publish_document_search_sync"):
        audit = run_remote_audit(client, repair=repair)
    assert audit.discrepancies == {"local_checksum": 1}
    assert audit.verified_at is None
    assert audit.phase == ("waiting" if repair else "diverged")
    state.refresh_from_db()
    assert state.source_version == old_version + int(repair)
    if repair:
        assert state.payload_hash != old_hash
        assert state.payload_hash == search_payload_hash(
            document.pk,
            document_to_search_payload(get_search_document(document.pk), 1),
        )
        # A published repair is insufficient. Only its receipt and a new PIT
        # containing that exact revision/checksum permit a completed audit.
        assert run_remote_audit(client, resume=audit.pk, repair=True).phase == "waiting"
        SearchSyncState.objects.filter(pk=state.pk).update(
            last_synced_version=state.source_version,
        )
        assert (
            run_remote_audit(client, resume=audit.pk, repair=True).phase == "completed"
        )


def test_remote_future_revision_repairs_without_deleting_active_data(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with mock.patch("documents.search.remote.sync.publish_document_search_sync"):
        document = DocumentFactory()
    state = SearchSyncState.objects.get(pk=document.pk)
    client = mock.Mock()
    client.get_capabilities.return_value.index_generation = GENERATION
    client.inventory.return_value = InventoryResponse(
        index_generation=GENERATION,
        items=[
            {
                "document_id": document.pk,
                "source_version": 40,
                "payload_checksum": state.payload_hash,
                "deleted": False,
            },
        ],
        next_cursor=None,
    )
    with mock.patch(
        "documents.search.remote.audit.publish_document_search_sync",
    ) as publish:
        audit = run_remote_audit(client, repair=True)
    state.refresh_from_db()
    assert state.source_version == 41
    assert audit.phase == "waiting"
    publish.assert_called_once_with(document.pk, 41, replay=True)
    client.delete_document.assert_not_called()


@pytest.mark.parametrize("invalid", ["error", "age", "mutation"])
def test_candidate_requires_recent_unsuperseded_database_proof(settings, invalid):
    from datetime import timedelta

    from django.core.management.base import CommandError
    from django.utils import timezone

    from documents.models import SearchIndexAudit

    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    proof = SearchIndexAudit.objects.create(
        generation=GENERATION, phase="completed", verified_at=timezone.now(),
        error="SupersededByInventoryFailure" if invalid == "error" else "",
    )
    if invalid == "age":
        proof.verified_at -= timedelta(seconds=settings.SEARCH_RECONCILIATION_MAX_AGE_SECONDS + 1)
        proof.save()
    elif invalid == "mutation":
        SearchSyncState.objects.create(document_id=7, last_synced_version=1)
    with mock.patch("documents.management.commands.search_rebuild.SearchClient") as factory:
        client = factory.return_value.__enter__.return_value
        client.get_capabilities.return_value.index_generation = GENERATION
        with pytest.raises(CommandError, match="verified active index"):
            call_command("search_rebuild")
        client.prepare_rebuild.assert_not_called()


def test_suggestions_reject_scope_revocation(settings):
    from documents.search.remote.consumers import autocomplete

    user = UserFactory()
    grant_global(user, "view_document")
    document = DocumentFactory(owner=UserFactory())
    grant_object(user, document, "view_document")

    def remote(*args, **kwargs):
        remove_perm("view_document", user, document)
        return mock.Mock(suggestions=["secret"])

    with mock.patch("documents.search.remote.consumers.SearchClient") as client:
        client.return_value.__enter__.return_value.suggest.side_effect = remote
        with pytest.raises(SearchScopeViolationError):
            autocomplete(user, "se", 3)


def test_suggestions_reject_scope_expansion_to_preserve_counts(settings):
    from documents.search.remote.consumers import autocomplete

    user = UserFactory()
    grant_global(user, "view_document")
    hidden = DocumentFactory(owner=UserFactory())

    def remote(*args, **kwargs):
        grant_object(user, hidden, "view_document")
        return mock.Mock(suggestions=[])

    with mock.patch("documents.search.remote.consumers.SearchClient") as client:
        client.return_value.__enter__.return_value.suggest.side_effect = remote
        with pytest.raises(SearchScopeViolationError):
            autocomplete(user, "se", 3)


def test_remote_extras_use_full_contract_id_range(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    doc_id = 2**63 - 2
    client = mock.Mock()
    client.get_capabilities.return_value.index_generation = GENERATION
    client.inventory.return_value = InventoryResponse(
        index_generation=GENERATION,
        items=[
            {
                "document_id": doc_id,
                "source_version": 8,
                "deleted": False,
                "payload_checksum": "a" * 64,
            },
        ],
        next_cursor=None,
    )
    with mock.patch("documents.search.remote.audit.publish_document_search_sync"):
        audit = run_remote_audit(client, repair=True)
    state = SearchSyncState.objects.get(pk=doc_id)
    assert state.source_version == 9
    assert state.desired_operation == "DELETE"
    assert audit.phase == "waiting"


def test_inventory_continues_promptly_in_bounded_tasks(
    settings,
    django_capture_on_commit_callbacks,
):
    from documents.search.remote.tasks import audit_search_index
    from paperless.celery import app

    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with (
        mock.patch("documents.search.remote.tasks.SearchClient") as factory,
        mock.patch(
            "documents.search.remote.tasks.audit_search_index.apply_async",
        ) as publish,
    ):
        client = factory.return_value.__enter__.return_value
        client.get_capabilities.return_value.index_generation = GENERATION
        client.inventory.return_value = InventoryResponse(
            index_generation=GENERATION,
            items=[],
            next_cursor="next-signed-cursor",
        )
        with django_capture_on_commit_callbacks(execute=True):
            result = audit_search_index()
        assert result == {"status": "inventory"}
        assert client.inventory.call_count == 1
        publish.assert_called_once()
        assert publish.call_args.kwargs["expires"] == 60
    assert (
        app.amqp.router.route({}, audit_search_index.name)["queue"].name
        == "search_index_events"
    )
