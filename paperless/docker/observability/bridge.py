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
        entry = {"timeUnixNano": str(end), "body": {"stringValue": record["operation"]}}
        if all(
            isinstance(record.get(key), str) and re.fullmatch(pattern, record[key])
            for key, pattern in (
                ("trace_id", r"[0-9a-f]{32}"),
                ("span_id", r"[0-9a-f]{16}"),
            )
        ):
            entry.update(traceId=record["trace_id"], spanId=record["span_id"])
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
                                {
                                    "timeUnixNano": str(end),
                                    "body": {"stringValue": record["name"]},
                                    "traceId": record["trace_id"],
                                    "spanId": record["span_id"],
                                },
                            ],
                        },
                    ],
                },
            ],
        },
    )
raise SystemExit(process.wait())
