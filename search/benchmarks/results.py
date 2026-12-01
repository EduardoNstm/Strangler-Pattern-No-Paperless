"""Milliseconds, inclusive linear percentiles, and portable exports without payloads/secrets."""

import csv
import json
import math
import re
import statistics
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Sample:
    latency_ms: float
    status: int | None
    error: str | None = None


def percentile(values: list[float], percent: float) -> float | None:
    if not 0 <= percent <= 100:
        raise ValueError("Percentile must be between 0 and 100.")
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * percent / 100
    lower = math.floor(position)
    upper = math.ceil(position)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def summarize(
    name: str,
    operation: str,
    samples: list[Sample],
    duration_seconds: float,
    corpus_size: int,
    concurrency: int,
) -> dict[str, Any]:
    if duration_seconds <= 0 or not samples:
        raise ValueError("A measurement needs samples and positive elapsed wall time.")
    latencies = [sample.latency_ms for sample in samples]
    errors = Counter(sample.error for sample in samples if sample.error)
    failures = sum(errors.values())
    http_errors = sum(sample.status is not None and sample.status >= 400 for sample in samples)
    successes = len(samples) - failures
    return {
        "scenario": name,
        "operation": operation,
        "corpus_size": corpus_size,
        "concurrency": concurrency,
        "requests": len(samples),
        "successes": successes,
        "failures": failures,
        "http_errors": http_errors,
        "contract_errors": errors["contract"],
        "auth_errors": errors["authentication"],
        "transport_errors": errors["transport"],
        "timeouts": errors["timeout"],
        "error_rate": failures / len(samples),
        "http_error_rate": http_errors / len(samples),
        "completed_per_second": len(samples) / duration_seconds,
        "successful_per_second": successes / duration_seconds,
        "duration_seconds": duration_seconds,
        "mean_ms": statistics.mean(latencies),
        "p50_ms": percentile(latencies, 50),
        "p95_ms": percentile(latencies, 95),
        "p99_ms": percentile(latencies, 99),
        "min_ms": min(latencies),
        "max_ms": max(latencies),
        "stddev_ms": statistics.pstdev(latencies),
        "limited_samples": len(samples) < 100,
        "visibility_poll_seconds": None,
        "searchable_elapsed_seconds": None,
        "searchable_documents_per_second": None,
        "samples": [asdict(sample) for sample in samples],
    }


def export_report(report: dict[str, Any], directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "results.json"
    csv_path = directory / "results.csv"
    json_path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    rows = [
        {"run_id": report["run_id"], **{k: v for k, v in row.items() if k != "samples"}}
        for row in report["results"]
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        if rows:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    return json_path, csv_path


def compare_baseline(report: dict[str, Any], path: Path) -> dict[str, Any]:
    """Import an independently produced v1 export; never contact the legacy service."""
    baseline = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(baseline, dict)
        or baseline.get("schema_version") != 1
        or not isinstance(baseline.get("origin"), str)
        or re.fullmatch(r"[A-Za-z0-9 .:_-]{1,80}", baseline["origin"]) is None
        or not isinstance(baseline.get("comparison_context"), dict)
        or not isinstance(baseline.get("results"), list)
    ):
        raise ValueError("Baseline must use the v1 export schema and identify its origin.")
    context = report["comparison_context"]
    differences = [
        key for key, value in context.items() if baseline["comparison_context"].get(key) != value
    ]
    comparisons = []
    for row in report["results"]:
        key = (row["scenario"], row["operation"], row["concurrency"])
        previous = [
            old
            for old in baseline["results"]
            if isinstance(old, dict)
            and (old.get("scenario"), old.get("operation"), old.get("concurrency")) == key
        ]
        comparable = not differences and len(previous) == 1 and row["failures"] == 0
        old = previous[0] if len(previous) == 1 else {}
        comparable = comparable and old.get("failures") == 0
        metrics = {}
        for metric in ("p50_ms", "p95_ms", "p99_ms", "successful_per_second"):
            value = old.get(metric)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                comparable = False
            elif comparable:
                metrics[metric + "_current_over_baseline"] = row[metric] / value
        comparisons.append(
            {
                "scenario": key[0],
                "operation": key[1],
                "concurrency": key[2],
                "comparable": comparable,
                "ratios": metrics if comparable else {},
            }
        )
    return {
        "origin": baseline["origin"],
        "context_differences": differences,
        "comparisons": comparisons,
        "note": "Ratios describe observations only; no superiority or statistical claim is made.",
    }
