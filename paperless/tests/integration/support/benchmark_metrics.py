"""Shared benchmark scenarios and finite latency summaries; no service mocks."""

# ruff: noqa: INP001

import math


def summarize_latencies(samples):
    if not samples or any(not math.isfinite(value) or value <= 0 for value in samples):
        raise ValueError("A benchmark requires finite positive latency samples.")
    ordered = sorted(samples)
    return {
        "samples": len(samples),
        **{
            f"p{p}_ms": ordered[math.ceil(p / 100 * len(ordered)) - 1] * 1000
            for p in (50, 95, 99)
        },
        "throughput_requests_per_second": len(samples) / sum(samples),
    }


def public_search_cases(title, ocr_term, document_id, absent_term):
    title = title.replace('"', "")
    positive = [
        ("title_phrase", {"query": f'title:"{title}"'}),
        ("created_exact", {"query": "created:2026-06-15"}),
        ("created_range", {"query": "created:[2026-01-01 TO 2026-12-31]"}),
        ("ocr_advanced", {"query": "content:" + ocr_term}),
        ("ocr_simple", {"text": ocr_term}),
        ("title_simple", {"title_search": title}),
        ("title_content", {"title_content": title}),
        ("content_literal", {"content__icontains": ocr_term}),
        ("boolean", {"query": f'title:"{title}" AND created:2026-06-15'}),
        ("metadata_scope", {"text": ocr_term, "id__in": str(document_id)}),
        ("small_page", {"text": ocr_term, "page_size": 1}),
    ]
    return [
        {"name": name, "params": params, "positive": True}
        for name, params in positive
    ] + [{"name": "no_match", "params": {"text": absent_term}, "positive": False}]
