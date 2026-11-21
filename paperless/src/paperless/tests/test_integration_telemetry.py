"""Operational telemetry never exports request/document text or credentials."""

import json
from unittest import mock

import pytest
from django.test import RequestFactory

from documents.models import SearchSyncState
from paperless import telemetry

pytestmark = pytest.mark.django_db


def test_metrics_require_distinct_credential_and_expose_only_aggregates(settings):
    settings.METRICS_TOKEN = "test-monitoring-credential"
    SearchSyncState.objects.create(
        document_id=91,
        payload_hash="a" * 64,
        blocked_reason="Quarantined",
    )
    request = RequestFactory().get("/internal/metrics")
    assert telemetry.metrics(request).status_code == 403
    request = RequestFactory().get(
        "/internal/metrics",
        HTTP_AUTHORIZATION="Bearer " + settings.METRICS_TOKEN,
    )
    response = telemetry.metrics(request)
    assert response.status_code == 200
    assert b"paperless_search_quarantined 1" in response.content
    assert settings.METRICS_TOKEN.encode() not in response.content
    assert b"document_id" not in response.content


def test_w3c_propagation_exports_no_input_and_rejects_known_token(settings):
    settings.SEARCH_SERVICE_TOKEN = "a" * 32
    with mock.patch.object(telemetry, "_enqueue") as export:
        with telemetry.span(
            "paperless.http",
            "00-" + "b" * 32 + "-" + "c" * 16 + "-01",
        ):
            assert telemetry.traceparent().split("-")[1] == "b" * 32
        with telemetry.span(
            "paperless.http",
            "00-" + settings.SEARCH_SERVICE_TOKEN + "-" + "c" * 16 + "-01",
        ):
            assert settings.SEARCH_SERVICE_TOKEN not in telemetry.traceparent()
    assert telemetry.traceparent() is None
    encoded = json.dumps([call.args for call in export.call_args_list])
    assert settings.SEARCH_SERVICE_TOKEN not in encoded
    assert "http.url" not in encoded
    assert "query" not in encoded
    assert any(
        call.args[-1] == "/v1/logs"
        for call in export.call_args_list
        if len(call.args) > 1
    )


def test_failed_spans_export_category_without_exception_text():
    with mock.patch.object(telemetry, "_enqueue") as export:
        with pytest.raises(RuntimeError), telemetry.span("paperless.celery"):
            raise RuntimeError("private OCR and credentials")
    assert "private" not in json.dumps([call.args for call in export.call_args_list])


def test_shadow_events_keep_numeric_summaries_and_drop_content():
    with mock.patch.object(telemetry, "_enqueue") as export:
        telemetry.operational_event(
            "paperless.ocr_shadow",
            "ok",
            similarity=0.75,
            duration_ms=100,
            cer=0.25,
            wer=2.0,
            comparison_truncated=0,
            text="private OCR",
            token="private credential",
        )
        telemetry.operational_event(
            "paperless.ocr_shadow",
            "private query",
            similarity=0.5,
        )
    assert export.call_count == 1
    encoded = json.dumps(export.call_args.args)
    assert "private" not in encoded
    assert '"doubleValue": 0.75' in encoded
    assert '"key": "cer"' in encoded
    assert '"key": "wer"' in encoded


def test_handlers_added_after_startup_cannot_emit_private_messages(settings):
    import io
    import logging

    settings.SAFE_LOGS_ONLY = True
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    logger = logging.getLogger("privacy.late_handler")
    logger.addHandler(handler)
    logger.propagate = False
    try:
        logger.error(
            "private query and token %s",
            "secret",
            exc_info=(RuntimeError, RuntimeError("private OCR"), None),
        )
    finally:
        logger.removeHandler(handler)
        logger.propagate = True
    assert "private" not in output.getvalue()
    assert "secret" not in output.getvalue()
