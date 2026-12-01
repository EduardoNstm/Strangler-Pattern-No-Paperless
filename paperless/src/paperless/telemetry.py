"""Content-free W3C context, bounded OTLP export and operational gauges."""

import hmac
import json
import logging
import math
import os
import queue
import re
import threading
import time
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse

PARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})\Z")
CURRENT = ContextVar("paperless_trace", default=None)
EXPORTS = None
EXPORT_PID = None
OPERATIONS = {
    "paperless.ingestion": "ingestion",
    "paperless.indexing": "indexing",
    "paperless.ocr_shadow": "ocr_shadow",
}
EVENT_CATEGORIES = {
    "ok",
    "unsupported",
    "error",
    "InputLimit",
    "PublicationFailed",
    "ComparisonFailed",
    "QualityBelowThreshold",
    "IncompleteComparison",
    "NoReference",
    "CIRCUIT_OPEN",
    "timeout",
    "transport_error",
    "service_error",
    "engine_unavailable",
    "storage_error",
    "deadline_exceeded",
    "interrupted",
}


def traceparent():
    value = CURRENT.get()
    return value[0] if value else None


def _send(path, value):
    endpoint = settings.TELEMETRY_OTLP_ENDPOINT
    if not endpoint:
        return
    request = urllib.request.Request(
        endpoint.rstrip("/") + path,
        json.dumps(value).encode(),
        {"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=2) as response:
        response.read(1024)


def _enqueue(value, path="/v1/traces"):
    global EXPORTS, EXPORT_PID
    if not settings.TELEMETRY_OTLP_ENDPOINT:
        return
    if os.getpid() != EXPORT_PID:
        EXPORTS, EXPORT_PID = queue.Queue(maxsize=256), os.getpid()

        def worker():
            while True:
                export_path, payload = EXPORTS.get()
                try:
                    _send(export_path, payload)
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True, name="safe-otlp").start()
    try:
        EXPORTS.put_nowait((path, value))
    except queue.Full:
        pass


def _increment(name, amount=1):
    try:
        cache.add("telemetry:" + name, 0, timeout=None)
        cache.incr("telemetry:" + name, amount)
    except Exception:
        pass


def operational_event(name, category, **measurements):
    """Export only bounded shadow categories and numeric comparison summaries."""
    if (
        name not in {"paperless.search_shadow", "paperless.ocr_shadow"}
        or category not in EVENT_CATEGORIES
    ):
        return
    safe = {
        key: value
        for key, value in measurements.items()
        if key
        in {
            "similarity", "duration_ms", "divergence_count", "cer", "wer",
            "reference_characters", "candidate_characters", "comparison_truncated",
        }
        and isinstance(value, (float, int))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value <= 3600000
    }
    entry = {
        "timeUnixNano": str(time.time_ns()),
        "body": {"stringValue": name},
        "attributes": [
            {"key": "category", "value": {"stringValue": category}},
            *[
                {"key": key, "value": {"doubleValue": value}}
                for key, value in safe.items()
            ],
        ],
    }
    parent = traceparent()
    if parent:
        match = PARENT.fullmatch(parent)
        if match:
            entry.update(traceId=match[1], spanId=match[2])
    _enqueue(
        {
            "resourceLogs": [
                {
                    "resource": {
                        "attributes": [
                            {
                                "key": "service.name",
                                "value": {"stringValue": "paperless"},
                            },
                        ],
                    },
                    "scopeLogs": [{"logRecords": [entry]}],
                },
            ],
        },
        "/v1/logs",
    )
    logging.getLogger("paperless.telemetry").info(
        "operation=%s category=%s measurements=%s",
        name,
        category,
        json.dumps(safe, sort_keys=True),
    )


@contextmanager
def span(name, parent=None):
    parent = parent or traceparent()
    if isinstance(parent, str) and any(
        secret and secret in parent
        for secret in (
            settings.SECRET_KEY,
            settings.SEARCH_SERVICE_TOKEN,
            settings.METRICS_TOKEN,
            os.getenv("PAPERLESS_OCR_ACL_API_TOKEN", ""),
        )
    ):
        parent = None
    match = PARENT.fullmatch(parent) if isinstance(parent, str) else None
    trace_id = (
        match[1] if match and int(match[1], 16) and int(match[2], 16) else uuid4().hex
    )
    parent_id = match[2] if match else None
    span_id, started = uuid4().hex[:16], time.time_ns()
    token = CURRENT.set((f"00-{trace_id}-{span_id}-01", started))
    status = 1
    try:
        yield
    except BaseException:
        status = 2
        _increment("failures")
        raise
    finally:
        end = time.time_ns()
        CURRENT.reset(token)
        _increment("operations")
        _increment("duration_ms", max(0, (end - started) // 1000000))
        if name in OPERATIONS:
            prefix = OPERATIONS[name] + "_"
            _increment(prefix + "operations")
            _increment(prefix + "duration_ms", max(0, (end - started) // 1000000))
            if status == 2:
                _increment(prefix + "failures")
        record = {
            "traceId": trace_id,
            "spanId": span_id,
            "name": name,
            "kind": 1,
            "startTimeUnixNano": str(started),
            "endTimeUnixNano": str(end),
            "status": {"code": status},
        }
        if parent_id:
            record["parentSpanId"] = parent_id
        _enqueue(
            {
                "resourceSpans": [
                    {
                        "resource": {
                            "attributes": [
                                {
                                    "key": "service.name",
                                    "value": {"stringValue": "paperless"},
                                },
                            ],
                        },
                        "scopeSpans": [{"spans": [record]}],
                    },
                ],
            },
        )
        _enqueue(
            {
                "resourceLogs": [
                    {
                        "resource": {
                            "attributes": [
                                {
                                    "key": "service.name",
                                    "value": {"stringValue": "paperless"},
                                },
                            ],
                        },
                        "scopeLogs": [
                            {
                                "logRecords": [
                                    {
                                        "timeUnixNano": str(end),
                                        "body": {"stringValue": name},
                                        "traceId": trace_id,
                                        "spanId": span_id,
                                        "severityNumber": 9 if status == 1 else 17,
                                    },
                                ],
                            },
                        ],
                    },
                ],
            },
            "/v1/logs",
        )
        logging.getLogger("paperless.telemetry").info(
            "operation=%s status=%s duration_ms=%s",
            name,
            status,
            (end - started) // 1000000,
        )


class TelemetryMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with span("paperless.http", request.headers.get("traceparent")):
            response = self.get_response(request)
            response["traceparent"] = traceparent()
            return response


SAFE_LOGGERS = frozenset({"paperless.telemetry", "paperless.parsing.ocr_acl"})


class SafeOperationalLogs(logging.Filter):
    def filter(self, record):
        return not settings.SAFE_LOGS_ONLY or record.name in SAFE_LOGGERS


def metrics(request):
    if not settings.METRICS_TOKEN or not hmac.compare_digest(
        request.headers.get("Authorization", ""),
        "Bearer " + settings.METRICS_TOKEN,
    ):
        return HttpResponse(status=403)
    from django.db.models import F
    from django.db.models import Min
    from django.utils import timezone

    from documents.models import SearchSyncState

    states = SearchSyncState.objects.all()
    waiting = states.exclude(last_synced_version=F("source_version"))
    oldest = waiting.aggregate(value=Min("updated_at"))["value"]
    values = {
        "search_pending": waiting.count(),
        "search_quarantined": states.exclude(blocked_reason="").count(),
        "search_lag_seconds": max(0, (timezone.now() - oldest).total_seconds())
        if oldest
        else 0,
        "search_failed": states.exclude(last_error="").count(),
    }
    for field in ("operations", "failures", "duration_ms"):
        values[field + "_total"] = cache.get("telemetry:" + field, 0)
        for operation in OPERATIONS.values():
            key = operation + "_" + field
            values[key + "_total"] = cache.get("telemetry:" + key, 0)
    return HttpResponse(
        "".join(f"paperless_{key} {value}\n" for key, value in values.items()),
        content_type="text/plain; version=0.0.4",
    )


def install():
    from celery.signals import before_task_publish
    from celery.signals import task_postrun
    from celery.signals import task_prerun

    # Celery and web servers can attach handlers after Django startup. Scrub
    # before dispatch too, so later handlers cannot emit exception/query bodies.
    previous_factory = logging.getLogRecordFactory()

    def safe_record(*args, **kwargs):
        record = previous_factory(*args, **kwargs)
        if settings.SAFE_LOGS_ONLY and record.name not in SAFE_LOGGERS:
            record.msg, record.args = "event=ApplicationLogSuppressed", ()
            record.exc_info = record.exc_text = record.stack_info = None
        return record

    logging.setLogRecordFactory(safe_record)

    def publish(headers=None, **kwargs):
        if headers is not None and traceparent():
            headers["traceparent"] = traceparent()

    def begin(task=None, **kwargs):
        headers = getattr(task.request, "headers", None) or {}
        name = {
            "documents.tasks.consume_file": "paperless.ingestion",
            "documents.tasks.sync_document_to_search": "paperless.indexing",
            "documents.tasks.compare_document_ocr": "paperless.ocr_shadow",
        }.get(task.name, "paperless.celery")
        context = span(name, headers.get("traceparent"))
        context.__enter__()
        task.request._safe_trace = context

    def end(task=None, state=None, **kwargs):
        context = getattr(task.request, "_safe_trace", None)
        if context:
            if state == "FAILURE":
                error = RuntimeError("TaskFailed")
                context.__exit__(RuntimeError, error, None)
            else:
                context.__exit__(None, None, None)

    before_task_publish.connect(publish, weak=False)
    task_prerun.connect(begin, weak=False)
    task_postrun.connect(end, weak=False)
    for handler in logging.getLogger().handlers:
        handler.addFilter(SafeOperationalLogs())
    for name in list(logging.Logger.manager.loggerDict):
        for handler in logging.getLogger(name).handlers:
            handler.addFilter(SafeOperationalLogs())
