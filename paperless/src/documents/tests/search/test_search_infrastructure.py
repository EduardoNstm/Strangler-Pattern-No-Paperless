"""Persistent SEARCH schema and CI isolation regressions."""

import socket
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import IntegrityError
from django.db import OperationalError
from django.db import connection
from django.db import connections
from django.db import transaction
from django.db.migrations.executor import MigrationExecutor

from documents.models import SearchLegacyIndexState
from documents.models import SearchSyncLease
from documents.models import SearchSyncRun
from documents.models import SearchSyncState


@pytest.mark.django_db
def test_search_migrations_applied_to_test_database():
    executor = MigrationExecutor(connection)
    assert executor.migration_plan(executor.loader.graph.leaf_nodes()) == []
    for name in (
        "0028_searchsyncstate",
        "0029_searchsyncstate_delete",
        "0030_search_sync_run",
        "0031_search_legacy_index_state",
    ):
        assert ("documents", name) in executor.loader.applied_migrations


@pytest.mark.django_db
@pytest.mark.parametrize(
    "model,values",
    [
        (SearchSyncState, {"document_id": 1, "payload_hash": "test"}),
        (SearchSyncLease, {"name": "test-discovery"}),
        (SearchSyncRun, {"operation": "backfill"}),
        (SearchLegacyIndexState, {}),
    ],
)
def test_sync_identity_is_unique_in_database(model, values):
    record = model.objects.create(**values)
    with pytest.raises(IntegrityError), transaction.atomic():
        model.objects.create(**{**values, model._meta.pk.name: record.pk})
    assert model.objects.filter(pk=record.pk).count() == 1


@pytest.mark.django_db(transaction=True)
def test_postgresql_enforces_sync_row_lock():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row locks are verified by the mandatory SEARCH CI job.")
    record = SearchSyncState.objects.create(document_id=1, payload_hash="test")

    def competing_update():
        try:
            with pytest.raises(OperationalError) as error, transaction.atomic():
                SearchSyncState.objects.select_for_update(nowait=True).get(pk=record.pk)
            assert error.value.__cause__.sqlstate == "55P03"
        finally:
            connections.close_all()

    with transaction.atomic(), ThreadPoolExecutor(max_workers=1) as executor:
        SearchSyncState.objects.select_for_update().get(pk=record.pk)
        executor.submit(competing_update).result(timeout=10)


def test_runner_blocks_unmocked_http(request):
    if not request.config.pluginmanager.hasplugin("paperless_testing.search_plugin"):
        pytest.skip("Network isolation is enabled by the SEARCH runner.")
    request.getfixturevalue("search_network_guard")
    with pytest.raises(AssertionError, match="Unexpected DNS"):
        socket.getaddrinfo("search.invalid", 443)
    with socket.socket() as sock:
        with pytest.raises(AssertionError, match="Unexpected network"):
            sock.connect(("192.0.2.1", 443))
        with pytest.raises(AssertionError, match="Unexpected network"):
            sock.connect_ex(("192.0.2.1", 443))
