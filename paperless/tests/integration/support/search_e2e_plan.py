"""Required TEST-01 scenarios, shared by pytest and the blocked-run report."""
# ruff: noqa: INP001

CASES = {
    "legacy": ("authentication", "legacy_and_backfill_seed"),
    "shadow": ("backfill", "shadow_comparison", "shadow_failure", "shadow_divergence"),
    "external": (
        "activate_external",
        "upload_text_pdf",
        "ocr_image_pdf",
        "title_and_nonmatch",
        "filters_and_pagination",
        "authorization",
        "update",
        "delete_restore_hard_delete",
        "idempotency_and_stale_event",
        "versioned_document",
        "reconcile_outage",
        "timeout",
        "invalid_m2m",
        "http_error",
        "search_restart",
        "worker_restart",
        "concurrent_uploads",
        "legacy_search_benchmark",
    ),
}
