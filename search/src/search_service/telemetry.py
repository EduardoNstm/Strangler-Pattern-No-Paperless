"""Safe spans and fail-open instrumentation, composed around existing application ports."""

import asyncio
import logging
from collections.abc import Callable, Coroutine, Iterator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Thread
from time import monotonic, perf_counter
from typing import Any, Literal

from opensearchpy import ConnectionError as OpenSearchConnectionError
from opensearchpy import ConnectionTimeout, TransportError
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import (
    ALWAYS_OFF,
    ALWAYS_ON,
    ParentBased,
    Sampler,
    TraceIdRatioBased,
)
from opentelemetry.trace import Span, SpanKind, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.util.re import parse_env_headers

from search_service.config import Settings
from search_service.contracts import SearchRequest, SearchResponse
from search_service.errors import ApplicationError
from search_service.logging import request_id_context
from search_service.metrics import Metrics

logger = logging.getLogger(__name__)
current_telemetry: ContextVar[Telemetry | None] = ContextVar("telemetry", default=None)
propagator = TraceContextTextMapPropagator()  # Deliberately exclude baggage (may contain PII).
ERROR_CODES = frozenset(
    {
        "OPERATION_NOT_SUPPORTED",
        "SEARCH_UNAVAILABLE",
        "INVALID_SEARCH_QUERY",
        "SEARCH_EXECUTION_FAILED",
        "VERSION_CONFLICT",
        "INDEX_INCOMPATIBLE",
        "INDEX_MISSING",
        "INDEX_WRITE_FAILED",
        "SERVICE_NOT_READY",
        "UNAUTHORIZED",
        "FORBIDDEN",
        "INVALID_PARAMETER",
        "INVALID_PAYLOAD",
        "VALIDATION_ERROR",
        "CONTRACT_VALIDATION_ERROR",
        "INTERNAL_ERROR",
        "NOT_FOUND",
        "METHOD_NOT_ALLOWED",
        "BAD_REQUEST",
    }
)


def safe_error_code(code: str) -> str:
    return code if code in ERROR_CODES else "APPLICATION_ERROR"


def error_category(exc: BaseException) -> str:
    if isinstance(exc, ApplicationError):
        return safe_error_code(exc.code)
    if isinstance(exc, TimeoutError | ConnectionTimeout):
        return "timeout"
    if isinstance(exc, OpenSearchConnectionError):
        return "connection"
    if isinstance(exc, TransportError):
        return {400: "invalid_request", 404: "not_found", 409: "conflict", 429: "overloaded"}.get(
            exc.status_code if isinstance(exc.status_code, int) else 0, "backend_failure"
        )
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    return "INTERNAL_ERROR"


def mark_error(span: Span, category: str) -> None:
    # Never record_exception: exception text and stack frames can carry document data.
    span.set_attribute("error.type", category)
    span.set_status(StatusCode.ERROR)
    span.add_event("operation.failed", {"error.type": category})


def inject_context(headers: dict[str, str]) -> None:
    propagator.inject(headers)
    request_id = request_id_context.get()
    if request_id != "-":
        headers["X-Request-ID"] = request_id


def sampler(settings: Settings) -> Sampler:
    name = settings.otel_traces_sampler
    root = (
        TraceIdRatioBased(settings.otel_traces_sampler_arg)
        if name.endswith("traceidratio")
        else ALWAYS_OFF
        if name.endswith("always_off")
        else ALWAYS_ON
    )
    return ParentBased(root) if name.startswith("parentbased_") else root


class SafeExporter(SpanExporter):
    """Batch processors own dispatch; this adapter reports only sanitized failures."""

    def __init__(self, exporter: SpanExporter, telemetry: Telemetry) -> None:
        self.exporter = exporter
        self.telemetry = telemetry

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            result = self.exporter.export(spans)
        except Exception:
            result = SpanExportResult.FAILURE
        if result != SpanExportResult.SUCCESS:
            self.telemetry.failure("export")
        return result

    def shutdown(self) -> None:
        try:
            self.exporter.shutdown()
        except Exception:
            self.telemetry.failure("shutdown")


class Telemetry:
    def __init__(self, settings: Settings, *, exporter: SpanExporter | None = None) -> None:
        self.settings = settings
        self.exporter = exporter
        self._started = False
        self._last_warning: dict[str, float] = {}
        self.metrics: Metrics | None = None
        self.provider: TracerProvider | None = None
        self.tracer: trace.Tracer = trace.NoOpTracer()
        if settings.metrics_enabled:
            with self.protect("metrics"):
                self.metrics = Metrics()
        if not settings.otel_sdk_disabled:
            with self.protect("setup"):
                self.provider = TracerProvider(
                    resource=Resource(
                        {
                            "service.name": settings.otel_service_name or settings.service_name,
                            "service.version": settings.version,
                            "deployment.environment.name": settings.environment,
                        }
                    ),
                    sampler=sampler(settings),
                    shutdown_on_exit=False,
                )
                self.tracer = self.provider.get_tracer("search_service", settings.version)

    def failure(self, component: str) -> None:
        # Avoid a second instrumentation failure while reporting the first one.
        try:
            if self.metrics is not None:
                self.metrics.telemetry_errors.labels(component).inc()
        except Exception:
            pass
        now = monotonic()
        if now - self._last_warning.get(component, float("-inf")) >= 60:
            self._last_warning[component] = now
            logger.warning(
                "Telemetry component failed",
                extra={
                    "operation": "telemetry." + component,
                    "status": "failure",
                    "error_code": "TELEMETRY_FAILURE",
                },
            )

    @contextmanager
    def protect(self, component: str) -> Iterator[None]:
        try:
            yield
        except Exception:
            self.failure(component)

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        if self.provider is None:
            return
        with self.protect("setup"):
            exporter = self.exporter
            if exporter is None and self.settings.otel_traces_exporter == "otlp":
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

                settings = self.settings
                endpoint = (
                    str(settings.otel_exporter_otlp_traces_endpoint)
                    if settings.otel_exporter_otlp_traces_endpoint
                    else str(settings.otel_exporter_otlp_endpoint).rstrip("/") + "/v1/traces"
                )
                secret = (
                    settings.otel_exporter_otlp_traces_headers
                    if settings.otel_exporter_otlp_traces_headers is not None
                    else settings.otel_exporter_otlp_headers
                )
                exporter = OTLPSpanExporter(
                    endpoint=endpoint,
                    timeout=(
                        settings.otel_exporter_otlp_traces_timeout
                        or settings.otel_exporter_otlp_timeout
                    ),
                    headers=parse_env_headers(secret.get_secret_value()) if secret else {},
                )
            if exporter is not None:
                self.provider.add_span_processor(BatchSpanProcessor(SafeExporter(exporter, self)))

    async def shutdown(self) -> None:
        if self.provider is None:
            return
        provider = self.provider
        budget = min(5, self.settings.shutdown_timeout_seconds)
        result: Future[None] = Future()

        def finish() -> None:
            # Some SDK/exporter versions cannot honor force_flush timeouts. A daemon
            # bounds application shutdown even for a broken/custom exporter.
            try:
                with self.protect("flush"):
                    if not provider.force_flush(timeout_millis=budget * 1000):
                        self.failure("flush")
                with self.protect("shutdown"):
                    provider.shutdown()
            finally:
                result.set_result(None)

        Thread(target=finish, name="search-telemetry-shutdown", daemon=True).start()
        try:
            await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(result)), timeout=budget)
        except TimeoutError:
            self.failure("shutdown")

    @contextmanager
    def span(
        self,
        name: str,
        *,
        kind: SpanKind = SpanKind.INTERNAL,
        context: Context | None = None,
        attributes: dict[str, str | bool | int] | None = None,
    ) -> Iterator[Span]:
        span: Span = trace.INVALID_SPAN
        with self.protect("tracing"):
            span = self.tracer.start_span(name, context=context, kind=kind, attributes=attributes)
        with trace.use_span(
            span, end_on_exit=False, record_exception=False, set_status_on_exception=False
        ):
            try:
                yield span
            finally:
                with self.protect("tracing"):
                    span.end()

    @contextmanager
    def operation(
        self,
        name: str,
        *,
        backend: bool = False,
        has_filters: bool = False,
    ) -> Iterator[Span]:
        started = perf_counter()
        outcome, category = "success", ""
        attrs: dict[str, str | bool | int] = {"operation.type": name}
        if backend:
            attrs["db.system.name"] = "opensearch"
        elif name == "search.documents":
            attrs["search.has_filters"] = has_filters
        with self.span(
            name, kind=SpanKind.CLIENT if backend else SpanKind.INTERNAL, attributes=attrs
        ) as span:
            try:
                yield span
            except BaseException as exc:
                outcome, category = "failure", error_category(exc)
                with self.protect("tracing"):
                    mark_error(span, category)
                raise
            finally:
                duration = perf_counter() - started
                with self.protect("tracing"):
                    span.set_attribute("operation.outcome", outcome)
                with self.protect("metrics"):
                    self.record_operation(name, backend, has_filters, outcome, category, duration)
                if not backend and outcome == "success":
                    logger.info(
                        "Operation completed",
                        extra={
                            "operation": name,
                            "status": outcome,
                            "duration_ms": round(duration * 1000, 3),
                        },
                    )

    def record_operation(
        self,
        name: str,
        backend: bool,
        has_filters: bool,
        outcome: str,
        category: str,
        duration: float,
    ) -> None:
        m = self.metrics
        if m is None:
            return
        if name in {
            "search.suggest",
            "search.similar",
            "search.inventory",
            "search.vector.semantic",
            "search.vector.hybrid",
            "search.rebuild.prepare",
            "search.rebuild.backfill",
            "search.rebuild.verify",
            "search.rebuild.activate",
            "search.rebuild.recover",
        }:
            m.operations.labels(name, outcome).inc()
            m.operation_duration.labels(name, outcome).observe(duration)
        if backend:
            m.backend_operations.labels(name, outcome).inc()
            m.backend_duration.labels(name, outcome).observe(duration)
            if category:
                m.backend_errors.labels(name, category).inc()
        elif name == "search.documents":
            m.queries.labels(outcome, str(has_filters).lower()).inc()
            m.query_duration.labels(outcome, str(has_filters).lower()).observe(duration)
            if category:
                m.query_errors.labels(category).inc()
        elif name == "search.index.document":
            m.index_operations.labels("upsert", outcome).inc()
            m.index_duration.labels("upsert", outcome).observe(duration)
            if category:
                m.index_errors.labels(category).inc()
        elif name == "search.delete.document":
            m.delete_operations.labels(outcome).inc()
            m.delete_duration.labels(outcome).observe(duration)
            if category:
                m.delete_errors.labels(category).inc()

    def instrument[**P, R](
        self,
        name: Literal["search.documents", "search.index.document", "search.delete.document"],
        function: Callable[P, Coroutine[Any, Any, R]],
    ) -> Callable[P, Coroutine[Any, Any, R]]:
        @wraps(function)
        async def observed(*args: P.args, **kwargs: P.kwargs) -> R:
            query = args[0] if args else kwargs.get("query")
            has_filters = isinstance(query, SearchRequest) and any(
                getattr(query.filters, key) for key in type(query.filters).model_fields
            )
            with self.operation(name, has_filters=has_filters) as span:
                result = await function(*args, **kwargs)
                if isinstance(result, SearchResponse):
                    with self.protect("tracing"):
                        span.set_attribute("search.results.count", result.pagination.total)
                    with self.protect("metrics"):
                        if self.metrics is not None:
                            self.metrics.query_results.observe(result.pagination.total)
                return result

        return observed
