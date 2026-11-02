"""TEST-04 evidence only: observe existing checks without changing assertions."""
import json
import os
from pathlib import Path


def pytest_configure(config):
    import support.ocr_e2e_harness as harness

    destination = Path(os.environ["TEST04_EVIDENCE"])
    original_result = harness.result_fields
    original_events = harness.correlated_events

    def append(kind, value):
        with destination.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"kind": kind, **value}, ensure_ascii=True) + "\n")

    def result_fields(output):
        result = original_result(output)
        append("worker", result)
        return result

    def correlated_events(compose, result):
        acl, remote = original_events(compose, result)
        allowed = {"event", "task_id", "correlation_id", "operation_id", "status",
                   "engine", "route", "method", "duration_ms", "error_code"}
        append("correlation", {
            **{key: result.get(key) for key in ("task_id", "document_id", "operation_id")},
            "acl": {k: v for k, v in acl.items() if k in allowed},
            "remote": [{k: v for k, v in event.items() if k in allowed} for event in remote],
        })
        return acl, remote

    harness.result_fields = result_fields
    harness.correlated_events = correlated_events
