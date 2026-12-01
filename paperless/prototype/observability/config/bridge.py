"""Collect only OCR's structured, content-free instrumentation."""

# ruff: noqa: INP001, T201
import json
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request


def export(path, payload):
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    if not endpoint:
        return
    try:
        request = urllib.request.Request(
            endpoint + path,
            json.dumps(payload).encode(),
            {"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=1) as response:
            response.read(1024)
    except Exception:
        pass


outgoing = queue.Queue(maxsize=256)


def sender():
    while True:
        path, payload = outgoing.get()
        export(path, payload)


threading.Thread(target=sender, daemon=True).start()


def enqueue(path, payload):
    try:
        outgoing.put_nowait((path, payload))
    except queue.Full:
        pass


if shutil.which("ocrmypdf"):
    for warmup_cmd in (["ocrmypdf", "--version"], ["tesseract", "--list-langs"]):
        for _ in range(3):
            try:
                if (
                    subprocess.run(
                        warmup_cmd,
                        capture_output=True,
                        timeout=30,
                        check=False,
                    ).returncode
                    == 0
                ):
                    break
            except Exception:
                pass

process = subprocess.Popen(
    sys.argv[1:],
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    bufsize=1,
)
for kind in (signal.SIGTERM, signal.SIGINT):
    signal.signal(kind, lambda kind, frame: process.send_signal(kind))
operations = {
    "search.bootstrap",
    "service.start",
    "http.request",
    "search",
    "search.query",
    "search.index",
    "search.delete",
    "search.inventory",
    "search.suggest",
    "search.similar",
    "search.rebuild.prepare",
    "search.rebuild.backfill",
    "search.rebuild.verify",
    "search.rebuild.activate",
    "telemetry.start",
}
safe_statuses = {
    "accepted",
    "completed",
    "error",
    "failed",
    "ok",
    "rejected",
    "success",
    "unavailable",
}


def log_record(record, operation, end, *, trace_id=None, span_id=None):
    entry = {
        "timeUnixNano": str(end),
        "body": {"stringValue": operation},
        "attributes": [{"key": "operation", "value": {"stringValue": operation}}],
    }
    status = record.get("status")
    if isinstance(status, str) and status in safe_statuses:
        entry["attributes"].append(
            {"key": "status", "value": {"stringValue": status}},
        )
    duration = record.get("duration_ms")
    if (
        isinstance(duration, (int, float))
        and math.isfinite(duration)
        and 0 <= duration <= 3600000
    ):
        entry["attributes"].append(
            {"key": "duration_ms", "value": {"doubleValue": duration}},
        )
    http_status = record.get("http_status")
    if isinstance(http_status, int) and 100 <= http_status <= 599:
        entry["attributes"].append(
            {"key": "http_status", "value": {"intValue": str(http_status)}},
        )
    level = record.get("level")
    if isinstance(level, str) and level in {
        "DEBUG",
        "INFO",
        "WARNING",
        "ERROR",
        "CRITICAL",
    }:
        entry["severityText"] = level
    if trace_id and span_id:
        entry.update(traceId=trace_id, spanId=span_id)
    return entry


for line in process.stdout:
    try:
        offset = line.index("{")
        record = json.loads(line[offset:])
    except (ValueError, TypeError):
        continue
    end = time.time_ns()
    resource = {
        "attributes": [
            {
                "key": "service.name",
                "value": {
                    "stringValue": os.environ.get("OBSERVABILITY_SERVICE", "ocr"),
                },
            },
        ],
    }
    if record.get("operation") in operations:
        if record["operation"] == "search.bootstrap":
            print(
                json.dumps(
                    {
                        "operation": "search.bootstrap",
                        "status": "success"
                        if record.get("status") == "success"
                        else "failure",
                        "error_code": record.get("error_code")
                        if record.get("error_code")
                        in {"INDEX_INCOMPATIBLE", "INITIALIZATION_UNAVAILABLE"}
                        else None,
                    },
                ),
                flush=True,
            )
        trace_ids = None
        if all(
            isinstance(record.get(key), str) and re.fullmatch(pattern, record[key])
            for key, pattern in (
                ("trace_id", r"[0-9a-f]{32}"),
                ("span_id", r"[0-9a-f]{16}"),
            )
        ):
            trace_ids = (record["trace_id"], record["span_id"])
        entry = log_record(
            record,
            record["operation"],
            end,
            trace_id=trace_ids[0] if trace_ids else None,
            span_id=trace_ids[1] if trace_ids else None,
        )
        enqueue(
            "/v1/logs",
            {
                "resourceLogs": [
                    {"resource": resource, "scopeLogs": [{"logRecords": [entry]}]},
                ],
            },
        )
        continue
    if record.get("event") != "trace_span" or record.get("name") not in {
        "ocr.queue",
        "ocr.execute",
        "ocr.http",
        "ocr.artifact",
    }:
        continue
    if not all(
        isinstance(record.get(key), str) and re.fullmatch(pattern, record[key])
        for key, pattern in (
            ("trace_id", r"[0-9a-f]{32}"),
            ("span_id", r"[0-9a-f]{16}"),
        )
    ):
        continue
    try:
        duration = float(record.get("duration_ms", 0))
        if not math.isfinite(duration):
            continue
        duration = min(max(duration, 0), 3600000)
    except (TypeError, ValueError):
        continue
    span = {
        "traceId": record["trace_id"],
        "spanId": record["span_id"],
        "name": record["name"],
        "startTimeUnixNano": str(end - int(duration * 1000000)),
        "endTimeUnixNano": str(end),
    }
    parent = record.get("parent_span_id")
    if isinstance(parent, str) and re.fullmatch(r"[0-9a-f]{16}", parent):
        span["parentSpanId"] = parent
    enqueue(
        "/v1/traces",
        {"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": [span]}]}]},
    )
    enqueue(
        "/v1/logs",
        {
            "resourceLogs": [
                {
                    "resource": resource,
                    "scopeLogs": [
                        {
                            "logRecords": [
                                log_record(
                                    record,
                                    record["name"],
                                    end,
                                    trace_id=record["trace_id"],
                                    span_id=record["span_id"],
                                ),
                            ],
                        },
                    ],
                },
            ],
        },
    )
raise SystemExit(process.wait())
