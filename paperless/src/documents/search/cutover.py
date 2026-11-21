"""Persisted, generation-bound operational evidence for search transitions."""

from datetime import timedelta
from hashlib import sha256

from django.conf import settings
from django.core.cache import cache
from django.db.models import F
from django.utils import timezone

from documents.models import Document
from documents.models import SearchIndexAudit
from documents.models import SearchLegacyIndexState
from documents.models import SearchRuntimeState
from documents.models import SearchSyncState
from documents.search.remote.client import SearchClient
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.documents import ExternalSearchAPIError
from documents.search.remote.exceptions import SearchServiceError
from documents.search.remote.profile import public_query_configuration_supported


def public_contract_ready(features):
    """Negotiate the bounded wire contract, not a claim of identical rankings."""
    language = {None: "none", "en": "English", "pt": "Portuguese"}.get(
        settings.SEARCH_LANGUAGE,
    )
    return bool(
        public_query_configuration_supported()
        and features
        and features.public_query_contract_version == 1
        and features.substring_filters
        and features.search_language == language
        and features.relative_dates
        and features.advanced_cjk
        and features.public_highlights
        and features.typed_custom_field_filters
        and features.suggest
        and features.similar
        and features.inventory
        and features.rebuild
        and {"lexical", "simple", "title", "advanced"}.issubset(features.modes)
        and 1 in features.ast_versions,
    )


def cutover_report(target, *, probe_user=None, expected_generation=None):
    if target not in {"legacy", "shadow", "external"}:
        raise ValueError("Unknown search transition target.")
    checks, blockers = {}, []
    if target in {"legacy", "shadow"}:
        checks["legacy_writes_enabled"] = settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED
        checks["legacy_stale"] = SearchLegacyIndexState.objects.filter(
            stale=True,
        ).exists()
        if not checks["legacy_writes_enabled"] or checks["legacy_stale"]:
            blockers.append("legacy_reindex_required")
    if target in {"external", "shadow"}:
        checks["public_query_configuration"] = public_query_configuration_supported()
        if not checks["public_query_configuration"]:
            blockers.append("automatic_advanced_fuzzy_search_unsupported")
        checks["external_indexing_enabled"] = settings.SEARCH_EXTERNAL_INDEXING_ENABLED
        if not checks["external_indexing_enabled"]:
            blockers.append("external_indexing_disabled")
        try:
            from documents.search.remote.authorization import (
                SearchAuthorizationScopeResolver,
            )
            from documents.search.remote.schemas import SearchAuthorizationScope
            from documents.search.remote.schemas import SearchQuery

            scope = (
                SearchAuthorizationScopeResolver().resolve(
                    probe_user,
                    documents=Document.objects.none(),
                )
                if probe_user is not None
                else SearchAuthorizationScope(user_id=1, allowed_document_ids=())
            )
            SearchServiceConfig.from_settings().require_connection()
            with SearchClient() as client:
                capabilities = client.get_capabilities(include_search_features=True)
                # Capability access proves identity; the empty-scope read proves
                # search:read independently of inspect/rebuild permissions.
                response = client.search_documents(
                    SearchQuery(query="readiness"),
                    scope=scope,
                )
                if response.results or response.pagination.total:
                    from documents.search.remote.exceptions import (
                        SearchScopeViolationError,
                    )

                    raise SearchScopeViolationError(
                        "Readiness probe violated its empty scope.",
                    )
            generation = capabilities.index_generation
            checks.update(
                remote_availability=True,
                remote_readiness=True,
                m2m_credentials=True,
                connection_probe="ok",
                generation=generation,
            )
            features = capabilities.search_features
            checks["consumer_capabilities"] = bool(
                features
                and {"lexical", "simple", "title", "advanced"}.issubset(features.modes)
                and 1 in features.ast_versions
                and all(
                    (
                        features.suggest,
                        features.similar,
                        features.inventory,
                        features.rebuild,
                        features.public_highlights,
                        features.typed_custom_field_filters,
                    ),
                ),
            )
            checks["public_equivalence"] = bool(
                features and features.legacy_public_equivalence,
            )
            checks["public_contract"] = public_contract_ready(features)
            checks["ai_retrieval_capabilities"] = bool(
                features and settings.SEARCH_AI_STRATEGY in features.strategies,
            )
            checks["index_capabilities"] = all(
                capabilities.capabilities.model_dump().values(),
            )
            expected = expected_generation or getattr(
                settings,
                "SEARCH_EXPECTED_GENERATION",
                "",
            )
            runtime = SearchRuntimeState.objects.filter(pk=1).first()
            expected = expected or (runtime.generation if runtime else "")
            checks["expected_generation"] = bool(expected and expected == generation)
            audit = (
                SearchIndexAudit.objects.filter(
                    generation=generation,
                    phase="completed",
                    dry_run=False,
                    error="",
                )
                .order_by("-verified_at")
                .first()
            )
            checks["remote_integrity"] = bool(
                audit
                and audit.verified_at
                and not SearchSyncState.objects.filter(
                    updated_at__gt=audit.verified_at,
                ).exists()
                and audit.verified_at
                >= timezone.now()
                - timedelta(seconds=settings.SEARCH_RECONCILIATION_MAX_AGE_SECONDS),
            )
            latest = (
                SearchIndexAudit.objects.filter(generation=generation, dry_run=False)
                .order_by("-started_at")
                .first()
            )
            if (
                latest
                and audit
                and latest.started_at > audit.started_at
                and (latest.error or latest.discrepancies or latest.phase == "diverged")
            ):
                checks["remote_integrity"] = False
            checks["public_consumers"] = bool(
                runtime
                and runtime.consumers_generation == generation
                and runtime.consumers_verified_at
                and runtime.consumers_verified_at
                >= timezone.now()
                - timedelta(seconds=settings.SEARCH_RECONCILIATION_MAX_AGE_SECONDS),
            )
            if probe_user is not None and checks["public_contract"]:
                from documents.search.remote.probes import validate_public_consumers

                try:
                    validate_public_consumers(probe_user, generation)
                except SearchServiceError as error:
                    checks["consumer_probe"] = type(error).__name__
                else:
                    checks["public_consumers"] = True
            for name in (
                "public_contract",
                "ai_retrieval_capabilities",
                "consumer_capabilities",
                "index_capabilities",
                "expected_generation",
                "remote_integrity",
                "public_consumers",
            ):
                if not checks[name]:
                    blockers.append(name)
        except SearchServiceError as error:
            checks["remote_availability"] = False
            checks["remote_readiness"] = False
            checks["connection_probe"] = type(error).__name__
            blockers.append("remote_probe_failed")
        states = SearchSyncState.objects.all()
        checks["active_without_sync"] = (
            Document.objects.filter(root_document=None)
            .exclude(
                pk__in=states.filter(desired_operation="UPSERT").values("document_id"),
            )
            .count()
        )
        if checks["active_without_sync"]:
            blockers.append("active_without_sync")
        checks["pending_revisions"] = states.exclude(
            last_synced_version=F("source_version"),
        ).count()
        checks["quarantined"] = states.exclude(blocked_reason="").count()
        if checks["pending_revisions"] or checks["quarantined"]:
            blockers.append("pending_delivery")
    return {
        "target": target,
        "ready": not blockers,
        "checks": checks,
        "blockers": blockers,
        "limitations": [],
        "unsupported_consumers": [],
    }


def ensure_legacy_ready():
    if not cutover_report("legacy")["ready"]:
        raise ExternalSearchAPIError(
            503,
            "Legacy search requires a completed reindex before rollback.",
            "legacy_index_stale",
        )


def _serving_report(runtime):
    """Once activated, normal delivery lag must not disable all existing reads."""
    from documents.search.remote.schemas import SearchAuthorizationScope
    from documents.search.remote.schemas import SearchQuery

    try:
        with SearchClient() as client:
            capabilities = client.get_capabilities(include_search_features=True)
            response = client.search_documents(
                SearchQuery(query="readiness"),
                scope=SearchAuthorizationScope(user_id=1, allowed_document_ids=()),
            )
        ready = bool(
            settings.SEARCH_EXTERNAL_INDEXING_ENABLED
            and capabilities.index_generation == runtime.activated_generation
            and public_contract_ready(capabilities.search_features)
            and settings.SEARCH_AI_STRATEGY in capabilities.search_features.strategies
            and (
                not settings.SEARCH_EXPECTED_GENERATION
                or capabilities.index_generation == settings.SEARCH_EXPECTED_GENERATION
            )
            and all(capabilities.capabilities.model_dump().values())
            and not response.results
            and response.pagination.total == 0,
        )
        return {
            "ready": ready,
            "checks": {"generation": capabilities.index_generation},
            "blockers": [] if ready else ["serving_contract_or_generation"],
        }
    except SearchServiceError:
        return {"ready": False, "checks": {}, "blockers": ["remote_probe_failed"]}


def ensure_external_ready():
    runtime = SearchRuntimeState.objects.filter(pk=1).first()
    serving = bool(
        runtime
        and runtime.mode == "external"
        and runtime.activated_at
        and runtime.activated_generation == runtime.generation,
    )
    identity = sha256(
        repr(
            (
                settings.SEARCH_SERVICE_URL,
                settings.SEARCH_SERVICE_TOKEN,
                getattr(settings, "SEARCH_EXPECTED_GENERATION", ""),
                settings.SEARCH_EXTERNAL_INDEXING_ENABLED,
                runtime.generation if runtime else "",
                serving,
                settings.SEARCH_LANGUAGE,
                settings.SEARCH_AI_STRATEGY,
                settings.ADVANCED_FUZZY_SEARCH_THRESHOLD,
            ),
        ).encode(),
    ).hexdigest()
    entry = cache.get("search-external-readiness")
    if entry is None or entry[0] != identity:
        report = _serving_report(runtime) if serving else cutover_report("external")
        # Negative evidence also has a short TTL; a dependency outage must not
        # produce a full database scan for every concurrent public request.
        cache.set(
            "search-external-readiness",
            (identity, report),
            min(settings.SEARCH_READINESS_TTL_SECONDS, 60) if report["ready"] else 5,
        )
    else:
        report = entry[1]
    if not report["ready"]:
        raise ExternalSearchAPIError(
            503,
            "External search cutover prerequisites are incomplete.",
            "search_cutover_blocked",
        )

    # An explicitly selected external mode can activate only after the complete
    # migration proof passed. Later writes do not invalidate that activation.
    if not serving and (
        (runtime is not None and runtime.mode == "external")
        or (runtime is None and settings.SEARCH_MODE == "external")
    ):
        SearchRuntimeState.objects.update_or_create(
            pk=1,
            defaults={
                "mode": "external",
                "generation": report["checks"]["generation"],
                "activated_generation": report["checks"]["generation"],
                "activated_at": timezone.now(),
            },
        )
        cache.delete("search-external-readiness")

    return report["checks"]["generation"]
