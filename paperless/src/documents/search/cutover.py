"""Administrative readiness from the durable PAPERLESS-04 state."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from typing import TypedDict

from django.conf import settings
from django.db.models import F
from django.db.models import Q

from documents.models import Document
from documents.models import SearchLegacyIndexState
from documents.models import SearchSyncRun
from documents.models import SearchSyncState
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.documents import ExternalSearchAPIError
from documents.search.remote.exceptions import SearchConfigurationError
from documents.search.remote.exceptions import SearchServiceError
from documents.search.remote.reconciliation import REMOTE_LIMITATION

if TYPE_CHECKING:
    from django.contrib.auth.models import User

logger = logging.getLogger("paperless.search.remote")


class CutoverReport(TypedDict):
    target: str
    ready: bool
    checks: dict[str, bool | int | str]
    blockers: list[str]
    limitations: list[str]
    unsupported_consumers: list[str]


def cutover_report(target: str, *, probe_user: User | None = None) -> CutoverReport:
    if target not in {"legacy", "shadow", "external"}:
        raise ValueError("Unknown search transition target.")
    blockers = []
    checks: dict[str, bool | int | str] = {}
    if target in {"legacy", "shadow"}:
        checks["legacy_writes_enabled"] = settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED
        checks["legacy_stale"] = SearchLegacyIndexState.objects.filter(
            stale=True,
        ).exists()
        if not checks["legacy_writes_enabled"] or checks["legacy_stale"]:
            blockers.append("legacy_reindex_required")
    if target in {"external", "shadow"}:
        try:
            SearchServiceConfig.from_settings().require_connection()
            checks["connection_configured"] = True
        except SearchConfigurationError:
            checks["connection_configured"] = False
            blockers.append("connection_configuration")
        checks["external_indexing_enabled"] = settings.SEARCH_EXTERNAL_INDEXING_ENABLED
        if not checks["external_indexing_enabled"]:
            blockers.append("external_indexing_disabled")
        states = SearchSyncState.objects.all()
        active = Document.objects.filter(root_document__isnull=True)
        checks["active_without_sync"] = active.exclude(
            pk__in=states.filter(
                desired_operation=SearchSyncState.Operation.UPSERT,
            ).values("document_id"),
        ).count()
        checks["pending_revisions"] = states.exclude(
            last_synced_version=F("source_version"),
        ).count()
        checks["pending_deletes"] = states.filter(
            desired_operation=SearchSyncState.Operation.DELETE,
            last_synced_version__lt=F("source_version"),
        ).count()
        checks["sync_errors"] = states.exclude(last_error="").count()
        checks["invalid_sync_state"] = states.filter(
            Q(source_version__lt=1) | Q(last_synced_version__gt=F("source_version")),
        ).count()
        checks["unexpected_upserts"] = (
            states.filter(desired_operation=SearchSyncState.Operation.UPSERT)
            .exclude(
                document_id__in=active.values("pk"),
            )
            .count()
        )
        for name in (
            "active_without_sync",
            "pending_revisions",
            "pending_deletes",
            "sync_errors",
            "invalid_sync_state",
            "unexpected_upserts",
        ):
            if checks[name]:
                blockers.append(name)
        runs = SearchSyncRun.objects.all()
        backfill = (
            runs.filter(operation=SearchSyncRun.Operation.BACKFILL)
            .order_by("-started_at")
            .first()
        )
        checks["backfill_completed"] = _clean_run(backfill)
        if not checks["backfill_completed"]:
            blockers.append("backfill_required")
        latest = runs.order_by("-started_at").first()
        checks["latest_scan_clean"] = _clean_run(latest)
        if not checks["latest_scan_clean"]:
            blockers.append("discovery_incomplete_or_failed")
        reconciliation = (
            runs.filter(operation=SearchSyncRun.Operation.RECONCILE)
            .order_by("-started_at")
            .first()
        )
        checks["reconciliation_clean"] = _clean_run(reconciliation)
        if not checks["reconciliation_clean"]:
            blockers.append("reconciliation_required")
        # SEARCH-06/07 explicitly recorded these public contract limitations.
        # A health response or a completed discovery scan cannot resolve them.
        checks.update(
            remote_availability="unverified",
            m2m_credentials="unverified",
            remote_readiness="unverified",
            external_index_initialized="unverified",
            remote_integrity="unverified",
            public_text_contract="unsupported",
        )
        if probe_user is not None and checks["connection_configured"]:
            _probe_connection(probe_user, checks)
        if target == "external":
            blockers.extend(
                (
                    "remote_readiness_unverified",
                    "remote_integrity_unverified",
                    "public_text_contract_unsupported",
                ),
            )
    return {
        "target": target,
        "ready": not blockers,
        "checks": checks,
        "blockers": blockers,
        "limitations": [REMOTE_LIMITATION] if target in {"shadow", "external"} else [],
        "unsupported_consumers": [
            "simple_text",
            "title_search",
            "advanced_text",
            "global_documents",
            "autocomplete",
            "textual_similarity",
            "content_filters",
        ]
        if target in {"shadow", "external"}
        else [],
    }


def _clean_run(run: SearchSyncRun | None) -> bool:
    return bool(
        run
        and run.status == SearchSyncRun.Status.COMPLETED
        and not (
            run.blocked
            or run.inconsistencies
            or run.scheduling_failures
            or run.last_error
        ),
    )


def _probe_connection(user: User, checks: dict[str, bool | int | str]) -> None:
    from documents.search.remote.authorization import SearchAuthorizationScopeResolver
    from documents.search.remote.authorization import validate_search_response
    from documents.search.remote.client import SearchClient
    from documents.search.remote.schemas import SearchQuery

    try:
        scope = SearchAuthorizationScopeResolver().resolve(
            user,
            documents=Document.objects.none(),
        )
        with SearchClient() as client:
            response = client.search_documents(
                SearchQuery(query="paperless-readiness-probe"),
                scope=scope,
            )
        validate_search_response(
            user,
            scope,
            response,
            documents=Document.objects.none(),
        )
    except SearchServiceError as error:
        checks["connection_probe"] = type(error).__name__
    else:
        checks["remote_availability"] = "verified"
        checks["m2m_credentials"] = "verified"
        checks["connection_probe"] = "ok"


def ensure_legacy_ready() -> None:
    if not cutover_report("legacy")["ready"]:
        raise ExternalSearchAPIError(
            503,
            "Legacy search requires a completed reindex before rollback.",
            "legacy_index_stale",
        )


def ensure_external_ready() -> None:
    report = cutover_report("external")
    if not report["ready"]:
        logger.warning(
            "Search cutover blocked mode=external",
            extra={"search_mode": "external", "blockers": report["blockers"]},
        )
        raise ExternalSearchAPIError(
            503,
            "External search cutover prerequisites are incomplete.",
            "search_cutover_blocked",
        )
