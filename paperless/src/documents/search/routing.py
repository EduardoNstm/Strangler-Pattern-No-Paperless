"""Read routing shared by the public document search consumers."""

from __future__ import annotations

import logging
import math
import random
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field
from time import monotonic
from typing import TYPE_CHECKING
from typing import TypeVar
from uuid import UUID
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import ValidationError

from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchServiceError

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger("paperless.search.remote")
T = TypeVar("T")
_routing = ContextVar("search_routing", default=False)


def search_mode() -> str:
    """The old flag is an alias only while the explicit mode is unset."""
    from documents.models import SearchRuntimeState

    runtime = SearchRuntimeState.objects.filter(pk=1).first()
    mode = runtime.mode if runtime else settings.SEARCH_MODE
    if mode is None:
        return "external" if settings.SEARCH_EXTERNAL_QUERY_ENABLED else "legacy"
    if mode not in {"legacy", "shadow", "external"}:
        raise ImproperlyConfigured(
            "PAPERLESS_SEARCH_MODE must be legacy, shadow or external.",
        )
    if (
        runtime is None
        and settings.SEARCH_EXTERNAL_QUERY_ENABLED
        and mode != "external"
    ):
        raise ImproperlyConfigured("Conflicting SEARCH mode and deprecated query flag.")
    return mode


def uses_external_search() -> bool:
    return search_mode() == "external"


@dataclass(frozen=True)
class SearchSnapshot:
    total: int
    ids: tuple[int, ...] = field(repr=False)
    page: int = 1
    page_size: int = 100


def compare_results(
    legacy: SearchSnapshot,
    external: SearchSnapshot,
    *,
    relevance: bool = False,
) -> dict[str, int]:
    """Compare one page and its reported total, never claim global equivalence."""
    left, right = set(legacy.ids), set(external.ids)
    differences = {
        "total": int(legacy.total != external.total),
        "legacy_only": len(left - right),
        "external_only": len(right - left),
        "pagination": int(
            (legacy.page, legacy.page_size) != (external.page, external.page_size),
        ),
    }
    if left == right and legacy.ids != external.ids:
        differences["relevance_order" if relevance else "order"] = 1
    return {name: count for name, count in differences.items() if count}


def correlation_id(value: str | None) -> str:
    if value and value.casefold() == settings.SEARCH_SERVICE_TOKEN.casefold():
        return str(uuid4())
    try:
        return str(UUID(value))
    except (ValueError, TypeError):
        return str(uuid4())


class SearchRoutingService:
    def execute(
        self,
        *,
        consumer: str,
        legacy: Callable[[], T],
        external: Callable[[], T],
        shadow: Callable[[T, str], tuple[SearchSnapshot, SearchSnapshot, bool]],
        request_id: str | None = None,
    ) -> T:
        from documents.search.cutover import ensure_external_ready
        from documents.search.cutover import ensure_legacy_ready

        mode = search_mode()
        if mode == "external":
            from documents.search.remote.config import query_generation

            generation = ensure_external_ready()
            generation_token = query_generation.set(generation)
            try:
                return external()
            except SearchServiceError as error:
                from documents.search.remote.documents import search_api_error

                raise search_api_error(error) from None
            finally:
                query_generation.reset(generation_token)
        ensure_legacy_ready()
        nested = _routing.get()
        token = _routing.set(True)
        try:
            result = legacy()
            if mode == "shadow" and not nested and self._sample():
                self._compare(consumer, result, shadow, correlation_id(request_id))
            return result
        finally:
            _routing.reset(token)

    @staticmethod
    def _sample() -> bool:
        rate = settings.SEARCH_SHADOW_SAMPLE_RATE
        if not math.isfinite(rate) or not 0 <= rate <= 1:
            raise ImproperlyConfigured(
                "SEARCH shadow sample rate must be between 0 and 1.",
            )
        return settings.SEARCH_SHADOW_COMPARISON_ENABLED and random.random() < rate

    @staticmethod
    def _compare(
        consumer: str,
        result: T,
        shadow: Callable[[T, str], tuple[SearchSnapshot, SearchSnapshot, bool]],
        request_id: str,
    ) -> None:
        start = monotonic()
        status, category, differences = "ok", "page_match", {}
        error_category = None
        try:
            legacy, external, relevance = shadow(result, request_id)
            differences = compare_results(legacy, external, relevance=relevance)
            if differences:
                category = ",".join(differences)
        except ValidationError:
            status, category = "unsupported", "parameters"
        except SearchScopeViolationError as error:
            status, category = "error", "security_constraints"
            error_category = type(error).__name__
        except SearchServiceError as error:
            status, category = "error", "execution"
            error_category = type(error).__name__
        except Exception:
            # The public legacy response has already succeeded. Never log an
            # exception body/traceback carrying query strings or result objects.
            status, category, error_category = (
                "error",
                "execution",
                "ShadowExecutionError",
            )
        duration_ms = round((monotonic() - start) * 1000, 2)
        divergence_count = sum(differences.values())
        from paperless.telemetry import operational_event

        operational_event(
            "paperless.search_shadow",
            status,
            duration_ms=duration_ms,
            divergence_count=divergence_count,
        )
        logger.info(
            "Search shadow comparison mode=shadow consumer=%s legacy_status=ok external_status=%s duration_ms=%s divergence_count=%s category=%s request_id=%s error_category=%s extent=page_and_reported_total",
            consumer,
            status,
            duration_ms,
            divergence_count,
            category,
            request_id,
            error_category,
            extra={
                "search_mode": "shadow",
                "consumer": consumer,
                "legacy_status": "ok",
                "external_status": status,
                "duration_ms": duration_ms,
                "divergence_count": divergence_count,
                "divergences": differences,
                "category": category,
                "request_id": request_id,
                "error_category": error_category,
                "comparison_extent": "page_and_reported_total",
            },
        )
