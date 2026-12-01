import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.config import dictConfig

from opentelemetry import trace

request_id_context: ContextVar[str] = ContextVar("request_id", default="-")
service_context: ContextVar[tuple[str, str] | None] = ContextVar("log_service", default=None)


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = request_id_context.get()
        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            record.trace_id = trace.format_trace_id(context.trace_id)
            record.span_id = trace.format_span_id(context.span_id)
        return True


class StructuredFormatter(logging.Formatter):
    def __init__(
        self,
        service: str = "search-service",
        environment: str = "development",
        log_format: str = "json",
    ) -> None:
        super().__init__()
        self.service = service
        self.environment = environment
        self.log_format = log_format

    def format(self, record: logging.LogRecord) -> str:
        RequestIdFilter().filter(record)
        service, environment = service_context.get() or (self.service, self.environment)
        fields: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "service": service,
            "environment": environment,
            "logger": record.name,
            "message": record.getMessage(),
            "operation": getattr(record, "operation", record.name),
        }
        # Explicit allowlist: arbitrary `extra`, exceptions and stack traces are never serialized.
        for key in (
            "request_id",
            "trace_id",
            "span_id",
            "status",
            "duration_ms",
            "error_code",
            "http_method",
            "http_route",
            "http_status",
        ):
            value = getattr(record, key, None)
            if value is not None and value != "-":
                fields[key] = value
        if self.log_format == "text":
            return " ".join(
                f"{key}={json.dumps(value, ensure_ascii=True)}" for key, value in fields.items()
            )
        return json.dumps(fields, ensure_ascii=True, separators=(",", ":"))


def configure_logging(
    level: str,
    *,
    service: str = "search-service",
    environment: str = "development",
    log_format: str = "json",
) -> None:
    dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {"request_id": {"()": RequestIdFilter}},
            "formatters": {
                "default": {
                    "()": StructuredFormatter,
                    "service": service,
                    "environment": environment,
                    "log_format": log_format,
                }
            },
            "handlers": {
                "null": {"class": "logging.NullHandler"},
                "stdout": {
                    "class": "logging.StreamHandler",
                    "stream": "ext://sys.stdout",
                    "formatter": "default",
                    "filters": ["request_id"],
                },
            },
            "root": {"handlers": ["stdout"], "level": level},
            "loggers": {
                "uvicorn": {"handlers": [], "propagate": True},
                "uvicorn.error": {"handlers": [], "propagate": True},
                "uvicorn.access": {"handlers": [], "propagate": False},
                # These clients can log raw URLs, DSL, bodies, credentials or exception text.
                **{
                    name: {"handlers": ["null"], "propagate": False}
                    for name in (
                        "opensearch",
                        "opensearch.trace",
                        "opensearchpy",
                        "opentelemetry",
                        "httpx",
                        "httpcore",
                        "urllib3",
                        "requests",
                        "aiohttp",
                    )
                },
            },
        }
    )
