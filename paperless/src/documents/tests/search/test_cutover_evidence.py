"""Real evidence gates instead of constant cutover blockers."""

from datetime import timedelta
from unittest import mock

import pytest
from django.core.cache import cache
from django.utils import timezone

from documents.models import SearchIndexAudit
from documents.models import SearchRuntimeState
from documents.models import SearchSyncState
from documents.search.cutover import cutover_report
from documents.search.cutover import ensure_external_ready
from documents.search.cutover import public_contract_ready
from documents.search.remote.documents import ExternalSearchAPIError
from documents.search.remote.schemas import CapabilitiesResponse
from documents.search.remote.schemas import SearchResponse
from paperless_testing.search_contract import GENERATION

pytestmark = pytest.mark.django_db


@pytest.fixture
def evidence(settings):
    cache.clear()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    settings.SEARCH_EXPECTED_GENERATION = GENERATION
    settings.SEARCH_SERVICE_URL = "https://search.internal"
    settings.SEARCH_SERVICE_TOKEN = "test-only-credential"
    SearchIndexAudit.objects.create(
        generation=GENERATION,
        phase="completed",
        verified_at=timezone.now(),
    )
    SearchRuntimeState.objects.create(
        generation=GENERATION,
        consumers_verified_at=timezone.now(),
        consumers_generation=GENERATION,
    )
    metadata = CapabilitiesResponse.model_validate(
        {
            "contract_version": "1.0",
            "schema_version": 3,
            "checksum_algorithm": "sha256-canonical-json-v1",
            "index_generation": GENERATION,
            "capabilities": {
                name: True
                for name in (
                    "synchronous_indexing",
                    "persistent_tombstones",
                    "monotonic_source_versions",
                    "idempotent_replay",
                    "payload_checksum",
                    "authorization_before_pagination",
                )
            },
            "search_features": {
                "modes": ["lexical", "simple", "title", "advanced"],
                "ast_versions": [1],
                "legacy_public_equivalence": False,
                "public_query_contract_version": 1,
                "substring_filters": True,
                "search_language": {None: "none", "en": "English", "pt": "Portuguese"}[
                    settings.SEARCH_LANGUAGE
                ],
                "relative_dates": True,
                "advanced_cjk": True,
                "suggest": True,
                "similar": True,
                "inventory": True,
                "rebuild": True,
                "public_highlights": True,
                "typed_custom_field_filters": True,
            },
        },
    )
    with mock.patch("documents.search.cutover.SearchClient") as factory:
        client = factory.return_value.__enter__.return_value
        client.get_capabilities.return_value = metadata
        client.search_documents.return_value = SearchResponse(
            results=[],
            pagination={"page": 1, "page_size": 20, "total": 0},
        )
        yield client
    cache.clear()


def test_generation_bound_clean_evidence_can_pass(evidence):
    report = cutover_report("external")
    assert report["ready"]
    assert ensure_external_ready() == GENERATION
    calls = evidence.get_capabilities.call_count
    assert ensure_external_ready() == GENERATION
    assert evidence.get_capabilities.call_count == calls


def test_new_divergence_invalidates_an_older_successful_audit(evidence):
    SearchIndexAudit.objects.create(
        generation=GENERATION,
        phase="diverged",
        discrepancies={"missing": 1},
    )
    report = cutover_report("external")
    assert not report["ready"]
    assert "remote_integrity" in report["blockers"]


@pytest.mark.parametrize(
    "change", ["expired", "generation", "quarantine", "consumer", "ai"],
)
def test_stale_or_incomplete_evidence_blocks(change, evidence, settings):
    if change == "expired":
        SearchIndexAudit.objects.update(verified_at=timezone.now() - timedelta(days=1))
    elif change == "generation":
        SearchIndexAudit.objects.update(generation="different-generation")
    elif change == "consumer":
        SearchRuntimeState.objects.update(consumers_generation="different-generation")
    elif change == "ai":
        settings.SEARCH_AI_STRATEGY = "semantic"
    else:
        SearchSyncState.objects.create(
            document_id=1,
            payload_hash="a" * 64,
            blocked_reason="Quarantined",
        )
    with pytest.raises(ExternalSearchAPIError):
        ensure_external_ready()


def test_activated_search_keeps_serving_during_normal_delivery_lag(evidence):
    SearchRuntimeState.objects.update(
        mode="external",
        activated_generation=GENERATION,
        activated_at=timezone.now(),
    )
    SearchSyncState.objects.create(
        document_id=17, source_version=2, last_synced_version=1,
    )
    SearchIndexAudit.objects.all().delete()
    assert ensure_external_ready() == GENERATION
    assert "pending_delivery" in cutover_report("external")["blockers"]


@pytest.mark.parametrize(
    "change", ["generation", "language", "contract", "expected", "ai", "fuzzy"],
)
def test_activation_does_not_bypass_live_contract_checks(evidence, settings, change):
    SearchRuntimeState.objects.update(
        mode="external",
        activated_generation=GENERATION,
        activated_at=timezone.now(),
    )
    metadata = evidence.get_capabilities.return_value
    if change == "generation":
        evidence.get_capabilities.return_value = metadata.model_copy(
            update={"index_generation": "new-generation"},
        )
    elif change == "expected":
        settings.SEARCH_EXPECTED_GENERATION = "new-generation"
    elif change == "ai":
        settings.SEARCH_AI_STRATEGY = "semantic"
    elif change == "fuzzy":
        settings.ADVANCED_FUZZY_SEARCH_THRESHOLD = 0.5
    else:
        field, value = (
            ("substring_filters", False)
            if change == "contract"
            else ("search_language", "unmatched")
        )
        evidence.get_capabilities.return_value = metadata.model_copy(
            update={
                "search_features": metadata.search_features.model_copy(
                    update={field: value},
                ),
            },
        )
    with pytest.raises(ExternalSearchAPIError):
        ensure_external_ready()


@pytest.mark.parametrize("threshold", [0, 0.5, 1])
def test_automatic_fuzzy_configuration_blocks_cutover(evidence, settings, threshold):
    settings.ADVANCED_FUZZY_SEARCH_THRESHOLD = threshold
    assert not public_contract_ready(evidence.get_capabilities.return_value.search_features)
    report = cutover_report("external")
    assert not report["ready"]
    assert "automatic_advanced_fuzzy_search_unsupported" in report["blockers"]


def test_fuzzy_configuration_invalidates_cached_serving_readiness(evidence, settings):
    SearchRuntimeState.objects.update(
        mode="external", activated_generation=GENERATION, activated_at=timezone.now(),
    )
    assert ensure_external_ready() == GENERATION
    settings.ADVANCED_FUZZY_SEARCH_THRESHOLD = 0.5
    with pytest.raises(ExternalSearchAPIError):
        ensure_external_ready()


def test_incompatible_profile_does_not_run_positive_consumer_probes(evidence, settings):
    from paperless_testing.factories import UserFactory

    settings.ADVANCED_FUZZY_SEARCH_THRESHOLD = 0.5
    user = UserFactory(superuser=True)
    with mock.patch("documents.search.remote.probes.validate_public_consumers") as probe:
        report = cutover_report("external", probe_user=user)
    assert not report["ready"]
    assert "automatic_advanced_fuzzy_search_unsupported" in report["blockers"]
    probe.assert_not_called()


def test_external_status_checks_live_index_without_activating_cutover(evidence):
    from documents.search.status import check_external_search_index

    with mock.patch("documents.search.status.SearchClient") as factory:
        factory.return_value.__enter__.return_value = evidence
        check_external_search_index()
        config = factory.call_args.args[0]
        assert config.connect_timeout <= 1
        assert config.read_timeout <= 2
        assert config.operation_timeout == 2
    assert SearchRuntimeState.objects.get(pk=1).activated_at is None
    assert evidence.search_documents.call_args.kwargs["scope"].allowed_document_ids == ()


@pytest.mark.parametrize("failure", ["generation", "scope", "contract", "transport"])
def test_external_status_fails_closed(evidence, failure):
    from documents.search.remote.exceptions import SearchResponseError
    from documents.search.remote.exceptions import SearchTimeoutError
    from documents.search.status import check_external_search_index

    if failure == "generation":
        SearchRuntimeState.objects.update(generation="different-generation")
    elif failure == "scope":
        evidence.search_documents.return_value = SearchResponse(
            results=[], pagination={"page": 1, "page_size": 20, "total": 1},
        )
    elif failure == "contract":
        metadata = evidence.get_capabilities.return_value
        evidence.get_capabilities.return_value = metadata.model_copy(
            update={
                "search_features": metadata.search_features.model_copy(
                    update={"substring_filters": False},
                ),
            },
        )
    else:
        evidence.get_capabilities.side_effect = SearchTimeoutError()
    with mock.patch("documents.search.status.SearchClient") as factory:
        factory.return_value.__enter__.return_value = evidence
        with pytest.raises((SearchResponseError, SearchTimeoutError)):
            check_external_search_index()
