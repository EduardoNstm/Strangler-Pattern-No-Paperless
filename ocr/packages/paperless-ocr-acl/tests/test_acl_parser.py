from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import logging
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from django.test import override_settings
from documents.parsers import ParseError
from paperless.parsers import ParserContext
from paperless.parsers import ParserProtocol
from paperless.parsers.remote import RemoteDocumentParser
from paperless.parsers.tesseract import RasterisedDocumentParser
from paperless_ocr_acl.parser import ACLDocumentParser
from paperless_ocr_acl.parser import OCRACLConfig
from paperless_ocr_acl.parser import OCRACLParseError
from paperless_ocr_acl.parser import _ocr_compatibility_error
from paperless_ocr_acl.parser import acl_feature_enabled
from paperless_ocr_acl.parser import route_to_acl_if_eligible

MOCK_SERVER_PATH = (
    Path(
        os.environ.get(
            "OCR_MOCK_SOURCE_DIR",
            str(Path(__file__).resolve().parents[3] / "services" / "ocr-mock"),
        ),
    )
    / "server.py"
)
SPEC = importlib.util.spec_from_file_location(
    "ocr_mock_server_for_acl_tests",
    MOCK_SERVER_PATH,
)
assert SPEC and SPEC.loader
mock_server = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(MOCK_SERVER_PATH.parent))
try:
    SPEC.loader.exec_module(mock_server)
finally:
    sys.path.pop(0)


def effective_config(**overrides):
    values = {
        "mode": "auto",
        "language": "eng",
        "output_type": "pdf",
        "pages": None,
        "clean": "none",
        "deskew": False,
        "rotate": False,
        "rotate_threshold": 12,
        "image_dpi": None,
        "max_image_pixel": None,
        "user_args": None,
        "archive_file_generation": "auto",
        "color_conversion_strategy": "RGB",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture()
def local_ocr_config(mocker):
    return mocker.patch(
        "paperless_ocr_acl.parser.OcrConfig",
        return_value=effective_config(),
    )


@pytest.fixture()
def security_logs(mocker):
    # pytest's automatic failure report prints caplog/stderr in full. Keep
    # synthetic secrets in a private buffer, including when an assertion fails.
    captured = io.StringIO()
    handler = logging.StreamHandler(captured)
    for name in ("paperless.parsing.ocr_acl", "ocr_mock", "httpx", "httpcore"):
        target = logging.getLogger(name)
        mocker.patch.object(target, "handlers", [handler])
        mocker.patch.object(target, "propagate", False)
        mocker.patch.object(target, "level", logging.DEBUG)
    yield captured
    handler.close()


@pytest.fixture()
def live_mock_server(monkeypatch, tmp_path):
    monkeypatch.setattr(mock_server.engine, "ENGINE", "mock")
    monkeypatch.setattr(mock_server.engine.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(mock_server, "TOKEN", "test-acl-token")
    monkeypatch.setattr(mock_server, "DATA_DIR", str(tmp_path / "ocr-data"))
    httpd = mock_server.ThreadingHTTPServer(("127.0.0.1", 0), mock_server.OCRMockHandler)
    monkeypatch.setattr(mock_server, "test_runtime", httpd.runtime, raising=False)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive(), "ACL HTTP server leaked"
        assert all(not worker.is_alive() for worker in httpd.runtime.executor._threads), "ACL OCR worker leaked"
        assert not list(tmp_path.glob("ocr-engine-*")), "Engine scratch leaked"


@pytest.fixture()
def acl_settings(
    live_mock_server: str,
    tmp_path: Path,
    mocker,
    monkeypatch,
    local_ocr_config,
):
    mocker.patch(
        "paperless_ocr_acl.parser.OCRACLConfig",
        return_value=Mock(
            endpoint=live_mock_server,
            api_token="test-acl-token",
            timeout_seconds=2.0,
            request_timeout_seconds=2.0,
            max_document_bytes=10 * 1024 * 1024,
            max_artifact_bytes=50 * 1024 * 1024,
            max_response_bytes=10 * 1024 * 1024,
            max_retries=2,
            circuit_failure_threshold=5,
            circuit_cooldown_seconds=60.0,
        ),
    )
    monkeypatch.setenv("PAPERLESS_OCR_ACL_API_TOKEN", "test-acl-token")
    with override_settings(
        SCRATCH_DIR=tmp_path,
    ):
        yield


def test_parser_satisfies_protocol(tmp_path) -> None:
    with override_settings(SCRATCH_DIR=tmp_path), ACLDocumentParser() as parser:
        assert isinstance(parser, ParserProtocol)


def test_public_shadow_comparison_uses_service_without_canonical_parser(
    live_mock_server, tmp_path, monkeypatch, mocker, security_logs,
):
    from paperless_ocr_acl import compare_ocr, ComparisonResult

    monkeypatch.setenv("PAPERLESS_OCR_ACL_ENDPOINT", live_mock_server)
    monkeypatch.setenv("PAPERLESS_OCR_ACL_API_TOKEN", "test-acl-token")
    source = tmp_path / "shadow.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    canonical = mocker.patch.object(ACLDocumentParser, "parse")
    with compare_ocr(source, "application/pdf", timeout_seconds=3, temp_root=tmp_path) as result:
        assert isinstance(result, ComparisonResult)
        assert result.text == "OCR mock result"
        assert result.page_count == 1
        assert result.operation_key.startswith("shadow-")
        job = mock_server.test_runtime.jobs[result.operation_id]
        assert job["correlation_id"] == result.correlation_id
        assert job["log_context"]["task_id"] == result.operation_key
        archive = result.archive_path
        assert archive.read_bytes() == mock_server.PDF_ARTIFACT
    canonical.assert_not_called()
    assert not archive.exists()
    assert not list(tmp_path.glob("ocr-shadow-*"))
    assert "OCR mock result" not in security_logs.getvalue()


@pytest.mark.parametrize("produce_archive", [True, False])
def test_acl_logs_correlate_with_service_lifecycle_and_keep_private_data_out(
    acl_settings, tmp_path, mocker, caplog, produce_archive
):
    caplog.set_level(logging.INFO, logger="paperless.parsing.ocr_acl")
    caplog.set_level(logging.INFO, logger="ocr_mock")
    source = tmp_path / "PRIVATE_FILENAME.pdf"
    source.write_bytes(b"PRIVATE_INPUT_BYTES")
    mocker.patch.object(mock_server, "TOKEN", "PRIVATE_TOKEN")
    from paperless_ocr_acl import parser as acl_module

    config = acl_module.OCRACLConfig()
    config.api_token = "PRIVATE_TOKEN"
    mocker.patch.object(
        mock_server.engine,
        "processar",
        return_value=mock_server.engine.EngineResult(
            "PRIVATE_EXTRACTED_TEXT", mock_server.PDF_ARTIFACT, 2
        ),
    )
    with ACLDocumentParser() as parser:
        parser.configure(
            SimpleNamespace(task_id="log-task", correlation_id="log-correlation")
        )
        parser.parse(source, "application/pdf", produce_archive=produce_archive)
        assert parser.text == "PRIVATE_EXTRACTED_TEXT"
    events = [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name in {"paperless.parsing.ocr_acl", "ocr_mock"}
    ]
    acl = next(e for e in events if e["event"] == "ocr_acl_parse")
    operation = next(iter(mock_server.test_runtime.jobs))
    assert (
        acl.items()
        >= {
            "correlation_id": "log-correlation",
            "task_id": "log-task",
            "operation_id": operation,
            "engine": "ocr-mock",
            "engine_version": "1.0",
            "mime_type": "application/pdf",
            "input_bytes": len(b"PRIVATE_INPUT_BYTES"),
            "page_count": 2,
            "status": "completed",
            "error_code": None,
        }.items()
    )
    assert isinstance(acl["duration_ms"], (float, int))
    if produce_archive:
        assert acl["output_bytes"] == len(mock_server.PDF_ARTIFACT)
    else:
        assert "output_bytes" not in acl
    for event in (
        e
        for e in events
        if e["event"] in {"ocr_job_accepted", "ocr_job_started", "ocr_job_completed"}
    ):
        assert event["operation_id"] == acl["operation_id"]
        assert event["correlation_id"] == acl["correlation_id"]
        assert event["task_id"] == acl["task_id"]
    captured = json.dumps(events)
    for private in (
        "PRIVATE_",
        str(source),
        config.endpoint,
        "Authorization",
        "multipart",
    ):
        assert private not in captured


def test_acl_failure_logs_keep_operation_and_engine_without_remote_details(
    result_transport, source_document, caplog
):
    caplog.set_level(logging.INFO, logger="paperless.parsing.ocr_acl")
    result_transport.result.update(
        status="failed",
        engine="ocrmypdf-tesseract",
        engine_version="16.10.4",
        error={"code": "INTERNAL", "message": "PRIVATE_TEXT /PRIVATE_PATH stderr"},
    )
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError):
        parser.configure(
            SimpleNamespace(task_id="log-task", correlation_id="log-correlation")
        )
        parser.parse(source_document, "application/pdf")
    event = next(
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "paperless.parsing.ocr_acl"
    )
    assert event["operation_id"] == "result-operation"
    assert event["engine"] == "ocrmypdf-tesseract"
    assert event["engine_version"] == "16.10.4"
    assert event["error_code"] == "internal"
    assert event["status"] == "error"
    assert "output_bytes" not in event
    assert "page_count" not in event
    assert "PRIVATE_" not in json.dumps(event)


def test_acl_artifact_log_size_is_added_only_after_integrity_validation(
    result_transport, source_document, caplog
):
    caplog.set_level(logging.INFO, logger="paperless.parsing.ocr_acl")
    result_transport.result["artifacts"][0]["sha256"] = "0" * 64
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError):
        parser.parse(source_document, "application/pdf")
    event = next(
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "paperless.parsing.ocr_acl"
    )
    assert event["operation_id"] == "result-operation"
    assert event["page_count"] == 1
    assert event["error_code"] == "invalid_artifact"
    assert "output_bytes" not in event
    assert "engine" not in event
    assert "engine_version" not in event


def test_acl_submission_error_omits_unavailable_metadata_and_sanitizes_log_code(
    result_transport, source_document, caplog
):
    caplog.set_level(logging.INFO, logger="paperless.parsing.ocr_acl")
    result_transport.handler = lambda request: httpx.Response(
        400,
        json={
            "code": "PRIVATE_RESPONSE_TEXT",
            "message": "PRIVATE_TOKEN /PRIVATE_PATH",
        },
    )
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError):
        parser.parse(source_document, "application/pdf")
    event = next(
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "paperless.parsing.ocr_acl"
    )
    assert event["status"] == "error"
    assert event["error_code"] == "remote_failed"
    for field in (
        "operation_id",
        "engine",
        "engine_version",
        "page_count",
        "output_bytes",
    ):
        assert field not in event
    assert "PRIVATE_" not in json.dumps(event)


@pytest.fixture()
def no_acl_execution_or_http(mocker):
    """DEV-01 routing filters must never reach parsing or the HTTP transport."""
    constructor = mocker.patch.object(ACLDocumentParser, "__init__")
    parse = mocker.patch.object(ACLDocumentParser, "parse")
    transport = mocker.patch.object(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        side_effect=AssertionError("Blocked ACL routing reached HTTP transport"),
    )
    yield
    assert constructor.call_count == 0
    assert parse.call_count == 0
    assert transport.call_count == 0


def test_routing_is_opt_in_scoped_and_preserves_azure(
    monkeypatch,
    local_ocr_config,
    no_acl_execution_or_http,
) -> None:
    monkeypatch.delenv("PAPERLESS_OCR_ACL_ENABLED", raising=False)
    assert acl_feature_enabled() is False
    monkeypatch.setenv("PAPERLESS_OCR_ACL_ENABLED", "true")
    assert acl_feature_enabled() is True
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=True,
            enabled=False,
        )
        is RasterisedDocumentParser
    )
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=True,
        )
        is ACLDocumentParser
    )
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=False,
        )
        is RasterisedDocumentParser
    )
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "image/tiff",
            allow_remote=True,
        )
        is RasterisedDocumentParser
    )
    assert (
        route_to_acl_if_eligible(
            RemoteDocumentParser,
            "application/pdf",
            allow_remote=True,
        )
        is RemoteDocumentParser
    )


@pytest.mark.parametrize("mime_type", ["application/pdf", "image/png", "image/jpeg"])
def test_routing_accepts_effective_auto_pdf_and_tesseract_subclasses(mime_type, mocker):
    from paperless.models import CleanChoices
    from paperless.models import ModeChoices
    from paperless.models import OutputTypeChoices

    class CustomRasterisedParser(RasterisedDocumentParser):
        pass

    resolver = mocker.patch(
        "paperless_ocr_acl.parser.OcrConfig",
        side_effect=AssertionError,
    )
    config = effective_config(
        mode=ModeChoices.AUTO,
        output_type=OutputTypeChoices.PDF,
        clean=CleanChoices.NONE,
        language="por",
    )
    assert (
        route_to_acl_if_eligible(
            CustomRasterisedParser,
            mime_type,
            allow_remote=True,
            ocr_config=config,
        )
        is ACLDocumentParser
    )
    resolver.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("mode", "force"),
        ("mode", "REDO"),
        ("mode", "off"),
        ("mode", "unknown"),
        ("mode", ""),
        ("mode", False),
        ("mode", None),
        ("output_type", "pdfa"),
        ("output_type", "pdfa-1"),
        ("output_type", "pdfa-2"),
        ("output_type", "pdfa-3"),
        ("output_type", "PDF/A"),
        ("output_type", "unknown"),
        ("output_type", ""),
        ("output_type", False),
        ("output_type", None),
    ],
)
def test_routing_rejects_unsupported_or_invalid_choices(
    field,
    value,
    no_acl_execution_or_http,
):
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=True,
            ocr_config=effective_config(**{field: value}),
        )
        is RasterisedDocumentParser
    )


UNSUPPORTED_OPTIONS = [
    ("pages", 1),
    ("pages", "0"),
    ("pages", False),
    ("clean", "clean"),
    ("clean", "clean-final"),
    ("clean", ""),
    ("clean", False),
    ("deskew", True),
    ("deskew", "false"),
    ("rotate", True),
    ("rotate", "false"),
    ("image_dpi", 150),
    ("image_dpi", 0),
    ("image_dpi", "300"),
    ("image_dpi", False),
    ("max_image_pixel", 0),
    ("max_image_pixel", 100_000_000),
    ("user_args", {"deskew": False}),
    ("user_args", []),
    ("user_args", ""),
    ("user_args", False),
]


@pytest.mark.parametrize("field,value", UNSUPPORTED_OPTIONS)
def test_routing_keeps_unsupported_processing_options_in_legacy(
    field,
    value,
    no_acl_execution_or_http,
):
    config = effective_config(**{field: value})
    assert (
        _ocr_compatibility_error(config, "image/png")
        == "unsupported_processing_options"
    )
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "image/png",
            allow_remote=True,
            ocr_config=config,
        )
        is RasterisedDocumentParser
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"pages": 0},
        {"pages": -1},
        {"image_dpi": 300},
        {"image_dpi": 300.0},
        {"user_args": {}},
        {"max_image_pixel": -1},
        {"language": "por+eng"},
        {"rotate_threshold": 99},
        {"color_conversion_strategy": "CMYK"},
        {"archive_file_generation": "never"},
        {"mode": " AUTO ", "output_type": " PDF ", "clean": " NONE "},
    ],
)
def test_compatibility_accepts_semantically_inactive_or_represented_options(overrides):
    assert _ocr_compatibility_error(effective_config(**overrides), "image/png") is None


def test_image_dpi_is_irrelevant_for_pdf():
    assert (
        _ocr_compatibility_error(effective_config(image_dpi=150), "application/pdf")
        is None
    )


@pytest.mark.parametrize(
    "parser_class,mime_type,enabled,allow_remote",
    [
        (RasterisedDocumentParser, "application/pdf", False, True),
        (RasterisedDocumentParser, "application/pdf", True, False),
        (RasterisedDocumentParser, "image/tiff", True, True),
        (RemoteDocumentParser, "application/pdf", True, True),
        (object, "application/pdf", True, True),
    ],
)
def test_cheap_filters_never_resolve_config_or_use_http(
    parser_class,
    mime_type,
    enabled,
    allow_remote,
    mocker,
    monkeypatch,
    no_acl_execution_or_http,
):
    monkeypatch.setenv("PAPERLESS_OCR_ACL_ENABLED", "true")
    assert acl_feature_enabled() is True
    resolver = mocker.patch(
        "paperless_ocr_acl.parser.OcrConfig",
        side_effect=AssertionError,
    )
    client = mocker.patch(
        "paperless_ocr_acl.parser.httpx.AsyncClient",
        side_effect=AssertionError,
    )

    class UnreadableConfig:
        def __getattribute__(self, name):
            raise AssertionError("Cheap filters must not inspect OCR configuration")

    for options in (
        {},
        {"ocr_config": UnreadableConfig()},
        {"ocr_config": effective_config()},
    ):
        assert (
            route_to_acl_if_eligible(
                parser_class,
                mime_type,
                enabled=enabled,
                allow_remote=allow_remote,
                **options,
            )
            is parser_class
        )
    resolver.assert_not_called()
    client.assert_not_called()


def test_routing_preserves_text_parser(mocker):
    from paperless.parsers.text import TextDocumentParser

    resolver = mocker.patch(
        "paperless_ocr_acl.parser.OcrConfig",
        side_effect=AssertionError,
    )
    assert (
        route_to_acl_if_eligible(
            TextDocumentParser,
            "text/plain",
            allow_remote=True,
        )
        is TextDocumentParser
    )
    resolver.assert_not_called()


def test_routing_explicit_overrides_and_received_config_precede_global_config(mocker):
    resolver = mocker.patch(
        "paperless_ocr_acl.parser.OcrConfig",
        side_effect=AssertionError,
    )
    config = effective_config(mode="off", output_type="pdfa")
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=True,
            ocr_mode="AUTO",
            output_type="PDF",
            ocr_config=config,
        )
        is ACLDocumentParser
    )
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=True,
            ocr_mode="OFF",
            ocr_config=effective_config(),
        )
        is RasterisedDocumentParser
    )
    resolver.assert_not_called()
    assert (config.mode, config.output_type) == ("off", "pdfa")


def test_routing_resolves_local_config_only_when_needed(local_ocr_config):
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=True,
        )
        is ACLDocumentParser
    )
    local_ocr_config.assert_called_once_with()


def test_routing_reads_real_effective_ocr_config_over_global_settings(mocker):
    from paperless.models import ApplicationConfiguration

    app_config = ApplicationConfiguration(
        mode="auto",
        output_type="pdf",
        language="por",
        unpaper_clean="none",
        deskew=False,
        rotate_pages=False,
    )
    mocker.patch(
        "paperless.config.BaseConfig._get_config_instance",
        return_value=app_config,
    )
    with override_settings(
        OCR_MODE="force",
        OCR_OUTPUT_TYPE="pdfa",
        OCR_LANGUAGE="eng",
        OCR_CLEAN="clean",
        OCR_DESKEW=True,
        OCR_ROTATE_PAGES=True,
        OCR_PAGES=None,
        OCR_IMAGE_DPI=None,
        OCR_ROTATE_PAGES_THRESHOLD=12,
        OCR_MAX_IMAGE_PIXELS=None,
        OCR_COLOR_CONVERSION_STRATEGY="RGB",
        OCR_USER_ARGS=None,
        ARCHIVE_FILE_GENERATION="auto",
    ):
        assert (
            route_to_acl_if_eligible(
                RasterisedDocumentParser,
                "application/pdf",
                allow_remote=True,
            )
            is ACLDocumentParser
        )


@pytest.mark.parametrize("error", [ValueError, TypeError])
def test_invalid_local_config_does_not_enable_remote_routing(mocker, error):
    mocker.patch("paperless_ocr_acl.parser.OcrConfig", side_effect=error)
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=True,
        )
        is RasterisedDocumentParser
    )


@pytest.mark.parametrize("overrides", [{"ocr_mode": ""}, {"output_type": False}])
def test_explicit_invalid_choices_are_never_replaced_by_config(overrides, mocker):
    resolver = mocker.patch(
        "paperless_ocr_acl.parser.OcrConfig",
        side_effect=AssertionError,
    )
    assert (
        route_to_acl_if_eligible(
            RasterisedDocumentParser,
            "application/pdf",
            allow_remote=True,
            **overrides,
        )
        is RasterisedDocumentParser
    )
    resolver.assert_not_called()


def test_acl_round_trip_returns_text_and_verified_archive(
    acl_settings,
    tmp_path: Path,
) -> None:
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    with ACLDocumentParser() as parser:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf", produce_archive=True)
        assert parser.get_text() == "OCR mock result"
        archive = parser.get_archive_path()
        assert archive is not None and archive.read_bytes().startswith(b"%PDF-")
        assert parser.get_page_count(source, "application/pdf") == 1


@pytest.mark.parametrize(
    "task_id,correlation_id,celery_id,expected_task,expected_correlation",
    [
        ("context-task", "context-corr", "celery-task", "context-task", "context-corr"),
        ("context-task", None, "celery-task", "context-task", "context-task"),
        (None, "context-corr", None, "context-corr", "context-corr"),
        (None, None, "celery-task", "celery-task", "celery-task"),
        (None, None, None, "generated-id", "generated-id"),
    ],
)
def test_context_values_and_identity_are_used_without_changing_contract(
    acl_settings,
    tmp_path,
    mocker,
    local_ocr_config,
    task_id,
    correlation_id,
    celery_id,
    expected_task,
    expected_correlation,
):
    from paperless.models import ModeChoices
    from paperless.models import OutputTypeChoices

    local_ocr_config.return_value = effective_config(
        mode="off",
        output_type="pdfa",
        language="invalid language",
    )
    context = SimpleNamespace(
        ocr_mode=ModeChoices.AUTO,
        output_type=OutputTypeChoices.PDF,
        ocr_language="por+eng",
        task_id=task_id,
        correlation_id=correlation_id,
    )
    mocker.patch("paperless_ocr_acl.parser._current_task_id", return_value=celery_id)
    uuid_generator = mocker.patch("paperless_ocr_acl.parser.uuid")
    uuid_generator.uuid4.return_value = "generated-id"
    post = mocker.spy(httpx.AsyncClient, "stream")
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    with ACLDocumentParser() as parser:
        parser.configure(context)
        parser.parse(source, "application/pdf", produce_archive=False)
        assert parser.get_text() == "OCR mock result"
        assert parser.get_archive_path() is None

    request = post.call_args_list[0].kwargs
    options = json.loads(request["files"]["options"][1])
    assert options == {
        "contract_version": "1",
        "mime_type": "application/pdf",
        "filename": "input.pdf",
        "produce_archive": False,
        "ocr_mode": "AUTO",
        "language": "por+eng",
        "task_id": expected_task,
        "correlation_id": expected_correlation,
    }
    assert request["headers"]["Idempotency-Key"] == expected_task
    assert request["headers"]["X-Correlation-ID"] == expected_correlation
    assert uuid_generator.uuid4.call_count == int(
        not (task_id or correlation_id or celery_id),
    )


@pytest.mark.parametrize(
    "context",
    [
        None,
        ParserContext(),
        SimpleNamespace(ocr_mode=None, output_type=None, ocr_language=None),
    ],
)
def test_missing_or_none_context_fields_use_local_config(
    acl_settings,
    tmp_path,
    mocker,
    local_ocr_config,
    context,
):
    local_ocr_config.return_value.language = "por"
    post = mocker.spy(httpx.AsyncClient, "stream")
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    with ACLDocumentParser() as parser:
        if context is not None:
            parser.configure(context)
        parser.parse(source, "application/pdf", produce_archive=False)
    assert (
        json.loads(post.call_args_list[0].kwargs["files"]["options"][1])["language"]
        == "por"
    )


@pytest.mark.parametrize(
    "field,value,error_code",
    [
        ("ocr_mode", "force", "unsupported_mode"),
        ("ocr_mode", "redo", "unsupported_mode"),
        ("ocr_mode", "off", "unsupported_mode"),
        ("ocr_mode", "unknown", "unsupported_mode"),
        ("ocr_mode", "", "unsupported_mode"),
        ("ocr_mode", False, "unsupported_mode"),
        ("output_type", "pdfa", "unsupported_output_type"),
        ("output_type", "unknown", "unsupported_output_type"),
        ("output_type", "", "unsupported_output_type"),
        ("output_type", False, "unsupported_output_type"),
        ("ocr_language", "", "invalid_language"),
        ("ocr_language", False, "invalid_language"),
        ("ocr_language", 123, "invalid_language"),
        ("ocr_language", "por eng", "invalid_language"),
        ("ocr_language", "eng\n", "invalid_language"),
    ],
)
def test_direct_parse_rejects_invalid_context_before_http(
    local_ocr_config,
    tmp_path,
    mocker,
    field,
    value,
    error_code,
):
    client = mocker.patch(
        "paperless_ocr_acl.parser.httpx.AsyncClient",
        side_effect=AssertionError,
    )
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    with override_settings(SCRATCH_DIR=tmp_path), ACLDocumentParser() as parser:
        parser.configure(SimpleNamespace(**{field: value}))
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source, "application/pdf")
    assert error.value.code == error_code
    client.assert_not_called()


@pytest.mark.parametrize(
    "field,value,error_code",
    [
        ("mode", "redo", "unsupported_mode"),
        ("mode", None, "unsupported_mode"),
        ("output_type", "pdfa-2", "unsupported_output_type"),
        ("output_type", None, "unsupported_output_type"),
        ("language", None, "invalid_language"),
        ("language", 123, "invalid_language"),
    ],
)
def test_direct_parse_validates_local_config_for_old_context(
    local_ocr_config,
    tmp_path,
    mocker,
    field,
    value,
    error_code,
):
    local_ocr_config.return_value = effective_config(**{field: value})
    client = mocker.patch(
        "paperless_ocr_acl.parser.httpx.AsyncClient",
        side_effect=AssertionError,
    )
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    with override_settings(SCRATCH_DIR=tmp_path), ACLDocumentParser() as parser:
        parser.configure(ParserContext())
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source, "application/pdf")
    assert error.value.code == error_code
    client.assert_not_called()


@pytest.mark.parametrize("field,value", UNSUPPORTED_OPTIONS)
def test_direct_parse_rechecks_processing_compatibility_before_http(
    local_ocr_config,
    tmp_path,
    mocker,
    field,
    value,
):
    local_ocr_config.return_value = effective_config(**{field: value})
    client = mocker.patch(
        "paperless_ocr_acl.parser.httpx.AsyncClient",
        side_effect=AssertionError,
    )
    source = tmp_path / "input.png"
    source.write_bytes(b"sample bytes")
    with override_settings(SCRATCH_DIR=tmp_path), ACLDocumentParser() as parser:
        parser.configure(SimpleNamespace(ocr_mode="auto", output_type="pdf"))
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source, "image/png")
    assert error.value.code == "unsupported_processing_options"
    client.assert_not_called()


def test_acl_retry_reuses_task_idempotency_key(
    acl_settings,
    tmp_path: Path,
    mocker,
) -> None:
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    mocker.patch(
        "paperless_ocr_acl.parser._current_task_id",
        return_value="stable-retry",
    )
    for _ in range(2):
        with ACLDocumentParser() as parser:
            parser.configure(ParserContext())
            parser.parse(source, "application/pdf", produce_archive=True)
    assert len(mock_server.test_runtime.jobs) == 1


def test_context_identity_is_stable_across_operation_attempts(
    acl_settings,
    tmp_path,
    mocker,
):
    mocker.patch("paperless_ocr_acl.parser._current_task_id", return_value="other-task")
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    context = SimpleNamespace(task_id="context-task", correlation_id="context-corr")
    for _ in range(2):
        with ACLDocumentParser() as parser:
            parser.configure(context)
            parser.parse(source, "application/pdf")
    assert len(mock_server.test_runtime.jobs) == 1
    assert "context-task" in mock_server.test_runtime.idempotency


def test_acl_retries_transient_failure_without_creating_a_second_job(
    acl_settings,
    tmp_path: Path,
    mocker,
) -> None:
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    mocker.patch(
        "paperless_ocr_acl.parser._current_task_id",
        return_value="stable-transient",
    )

    original = httpx.AsyncClient.send
    chamadas = {"n": 0}
    attempts = []

    async def post_instavel(self, request, **kwargs):
        if request.method != "POST":
            return await original(self, request, **kwargs)
        chamadas["n"] += 1
        content = await request.aread()
        # Multipart boundaries are regenerated; document/options and identity stay fixed.
        attempts.append((dict(request.headers), content))
        if chamadas["n"] == 1:
            raise httpx.ConnectError("conexao recusada")
        return await original(self, request, **kwargs)

    mocker.patch.object(httpx.AsyncClient, "send", post_instavel)

    with ACLDocumentParser() as parser:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf", produce_archive=True)
        assert parser.get_text() == "OCR mock result"

    assert chamadas["n"] == 2
    for headers, body in attempts:
        assert headers["idempotency-key"] == "stable-transient"
        assert b'"task_id": "stable-transient"' in body
        assert mock_server.PDF_ARTIFACT in body
    assert len(mock_server.test_runtime.jobs) == 1


@pytest.mark.parametrize("status_code", [401, 403])
@pytest.mark.parametrize("stage", ["POST", "poll", "artifact"])
def test_acl_error_is_classified_and_never_falls_back(
    result_transport,
    operation_clock,
    tmp_path: Path,
    mocker,
    security_logs,
    status_code,
    stage,
):
    correct_token = "synthetic-correct-acl-service-token"
    incorrect_token = "synthetic-incorrect-acl-service-token"
    document = b"synthetic-private-acl-document-content"
    source = tmp_path / "synthetic-private-acl-original-filename.pdf"
    source.write_bytes(document)
    result_transport.config.api_token = incorrect_token

    def unauthorized(request):
        # Boolean assertions keep header values out of pytest's diagnostics.
        credential_matches = (
            request.headers.get("Authorization") == f"Bearer {incorrect_token}"
        )
        assert credential_matches, (
            "Unexpected service credential at the transport boundary"
        )
        matches = (
            request.method == "POST"
            if stage == "POST"
            else "/artifacts/" in request.url.path
            if stage == "artifact"
            else request.method == "GET"
        )
        if matches:
            # Deliberately untrusted remote details must not reach ACL diagnostics.
            return httpx.Response(
                status_code,
                json={
                    "code": "UNAUTHORIZED",
                    "message": " ".join(
                        (
                            correct_token,
                            incorrect_token,
                            "Authorization",
                            document.decode(),
                            "multipart",
                            source.name,
                        )
                    ),
                },
            )
        return None

    result_transport.handler = unauthorized
    legacy_parse = mocker.patch.object(RasterisedDocumentParser, "parse")
    remote_parse = mocker.patch.object(RemoteDocumentParser, "parse")
    from paperless_ocr_acl import parser as acl_module

    new_identity = mocker.spy(acl_module.uuid, "uuid4")
    with ACLDocumentParser() as parser:
        scratch = parser.tempdir
        with pytest.raises(OCRACLParseError) as error:
            parser.configure(
                SimpleNamespace(task_id="auth-job", correlation_id="auth-corr")
            )
            parser.parse(source, "application/pdf")
        assert_no_result(parser)
        assert list(scratch.iterdir()) == []
    assert not scratch.exists()
    assert source.is_file()
    assert isinstance(error.value, ParseError)
    assert error.value.code == "unauthorized"
    assert legacy_parse.call_count == 0
    assert remote_parse.call_count == 0
    assert new_identity.call_count == 0
    expected_methods = {
        "POST": ["POST"],
        "poll": ["POST", "GET"],
        "artifact": ["POST", "GET", "GET"],
    }
    assert [r.method for r in result_transport.requests] == expected_methods[stage]
    assert {r.headers["Idempotency-Key"] for r in result_transport.requests} == {
        "auth-job"
    }
    assert operation_clock.sleeps == []
    assert result_transport.client.is_closed
    assert all(response.is_closed for response in result_transport.responses)
    # Only sanitized ACL errors/logs are public; the injected server response is
    # intentionally hostile and must never be copied into that surface.
    captured = security_logs.getvalue() + str(error.value)
    parse_event_present = "ocr_acl_parse" in security_logs.getvalue()
    assert parse_event_present, "ACL parse event was not captured"
    private = (
        correct_token,
        incorrect_token,
        "Authorization",
        document.decode(),
        "multipart",
        source.name,
    )
    contains_private_data = any(
        marker.casefold() in captured.casefold() for marker in private
    )
    assert not contains_private_data, "Private request data appeared in ACL diagnostics"


def test_invalid_acl_token_is_rejected_by_live_service_without_side_effects(
    acl_settings,
    tmp_path,
    mocker,
    security_logs,
):
    from paperless_ocr_acl import parser as acl_module

    config = acl_module.OCRACLConfig()
    config.api_token = "synthetic-invalid-live-acl-token"
    source = tmp_path / "synthetic-private-live-acl-filename.pdf"
    source.write_bytes(b"synthetic-private-live-acl-content")
    process = mocker.patch.object(mock_server.engine, "processar")
    local_parse = mocker.patch.object(RasterisedDocumentParser, "parse")
    transport = mocker.spy(httpx.AsyncHTTPTransport, "handle_async_request")
    with ACLDocumentParser() as parser:
        scratch = parser.tempdir
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == "unauthorized"
    assert transport.call_count == 1
    assert process.call_count == 0
    assert local_parse.call_count == 0
    assert mock_server.test_runtime.jobs == {}
    assert mock_server.test_runtime.idempotency == {}
    assert not scratch.exists()
    captured = security_logs.getvalue() + str(error.value)
    parse_event_present = "ocr_acl_parse" in security_logs.getvalue()
    assert parse_event_present, "ACL parse event was not captured"
    markers = (
        config.api_token,
        mock_server.TOKEN,
        "Authorization",
        source.name,
        source.read_text(),
        "multipart",
    )
    contains_private_data = any(
        marker.casefold() in captured.casefold() for marker in markers
    )
    assert not contains_private_data, (
        "Private request data appeared in service/ACL diagnostics"
    )


def test_acl_rejects_oversize_before_network(acl_settings, tmp_path: Path, mocker):
    source = tmp_path / "large.pdf"
    source.write_bytes(b"x" * 20)
    mocker.patch(
        "paperless_ocr_acl.parser.OCRACLConfig",
        return_value=Mock(
            endpoint="http://127.0.0.1:1",
            api_token="test-acl-token",
            timeout_seconds=2.0,
            request_timeout_seconds=2.0,
            max_retries=2,
            max_document_bytes=10,
            circuit_failure_threshold=5,
            circuit_cooldown_seconds=60.0,
            max_artifact_bytes=50 * 1024 * 1024,
            max_response_bytes=10 * 1024 * 1024,
        ),
    )
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source, "application/pdf")
    assert error.value.code == "document_too_large"


@pytest.fixture()
def result_transport(tmp_path, mocker, local_ocr_config):
    """Completed/failed contract responses without a remote OCR installation."""
    import datetime
    import hashlib

    expires = (
        datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=5)
    ).isoformat()
    payload = mock_server.PDF_ARTIFACT
    state = SimpleNamespace(
        requests=[],
        responses=[],
        handler=None,
        result={
            "contract_version": "1",
            "operation_id": "result-operation",
            "expires_at": expires,
            "status": "completed",
            "text": "",
            "page_count": 1,
            "artifacts": [
                {
                    "id": "archive-pdf",
                    "media_type": "application/pdf",
                    "size_bytes": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "expires_at": expires,
                },
            ],
        },
    )

    def default_response(request):
        if request.method == "POST":
            return httpx.Response(
                202,
                json={
                    "contract_version": "1",
                    "operation_id": "result-operation",
                    "status": "accepted",
                    "expires_at": expires,
                },
            )
        if "/artifacts/" in request.url.path:
            return httpx.Response(
                200,
                content=payload,
                headers={
                    "Content-Type": "application/pdf",
                    "Digest": "sha-256=" + hashlib.sha256(payload).hexdigest(),
                },
            )
        return httpx.Response(200, json=state.result)

    def respond(request):
        state.requests.append(request)
        response = state.handler(request) if state.handler else None
        if response is None:
            response = default_response(request)
        state.responses.append(response)
        return response

    state.default_response = default_response
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    state.client = client

    def create_client(**kwargs):
        client.event_hooks = kwargs.get("event_hooks", {})
        return client

    mocker.patch(
        "paperless_ocr_acl.parser.httpx.AsyncClient", side_effect=create_client
    )
    state.config = SimpleNamespace(
        endpoint="http://ocr.test",
        api_token="disposable-test-token",
        timeout_seconds=2.0,
        request_timeout_seconds=2.0,
        max_document_bytes=10 * 1024 * 1024,
        max_artifact_bytes=50 * 1024 * 1024,
        max_response_bytes=10 * 1024 * 1024,
        max_retries=2,
    )
    mocker.patch(
        "paperless_ocr_acl.parser.OCRACLConfig",
        return_value=state.config,
    )
    with override_settings(SCRATCH_DIR=tmp_path):
        yield state


@pytest.mark.parametrize("page_count", [True, False, 0, -1, 1.5, "2", None])
def test_result_page_count_must_be_positive_integer(
    result_transport,
    tmp_path,
    page_count,
):
    result_transport.result["page_count"] = page_count
    source = tmp_path / "document.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source, "application/pdf", produce_archive=False)
    assert error.value.code == "invalid_response"


@pytest.mark.parametrize("page_count", [1, 3])
def test_valid_remote_page_count_is_used_without_local_tool(
    result_transport,
    tmp_path,
    mocker,
    page_count,
):
    result_transport.result["page_count"] = page_count
    count = mocker.patch("paperless_ocr_acl.parser.get_page_count_for_pdf")
    source = tmp_path / "document.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    with ACLDocumentParser() as parser:
        parser.parse(source, "application/pdf", produce_archive=False)
        assert parser.get_text() == ""
        assert parser.get_page_count(source, "application/pdf") == page_count
    count.assert_not_called()


@pytest.mark.parametrize("mime", ["application/pdf", "image/png", "image/jpeg"])
@pytest.mark.parametrize("produce_archive", [True, False])
def test_older_server_count_falls_back_to_available_pdf(
    result_transport,
    tmp_path,
    mocker,
    mime,
    produce_archive,
):
    import pikepdf

    result_transport.result.pop("page_count")
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page()
        pdf.add_blank_page()
        pdf.save(source)
    if mime != "application/pdf":
        from PIL import Image

        source = tmp_path / ("source.png" if mime == "image/png" else "source.jpg")
        Image.new("RGB", (120, 80), "white").save(source)
    with ACLDocumentParser() as parser:
        parser.parse(source, mime, produce_archive=produce_archive)
        expected = 1 if produce_archive else (2 if mime == "application/pdf" else None)
        assert parser.get_page_count(source, mime) == expected


@pytest.mark.parametrize("mime", ["application/pdf", "image/png", "image/jpeg"])
@pytest.mark.parametrize("produce_archive", [True, False])
def test_thumbnail_uses_paperless_tools_with_or_without_archive(
    result_transport,
    tmp_path,
    mocker,
    mime,
    produce_archive,
):
    from PIL import Image

    source = tmp_path / (
        "source.pdf"
        if mime == "application/pdf"
        else "source.png"
        if mime == "image/png"
        else "source.jpg"
    )
    if mime == "application/pdf":
        source.write_bytes(mock_server.PDF_ARTIFACT)
    else:
        Image.new("RGB", (120, 80), "white").save(source)

    def convert(**kwargs):
        Image.new("RGB", (80, 40), "white").save(kwargs["output_file"], "WEBP")

    convert_tool = mocker.patch("documents.parsers.run_convert", side_effect=convert)
    with ACLDocumentParser() as parser:
        parser.parse(source, mime, produce_archive=produce_archive)
        temporary_directory = parser.tempdir
        thumbnail = parser.get_thumbnail(source, mime)
        assert thumbnail.is_file()
        assert (
            convert_tool.call_args.kwargs["input_file"]
            == f"{parser.archive_path or source}[0]"
        )
        assert (parser.get_archive_path() is not None) == produce_archive
        downloads = [
            r for r in result_transport.requests if "/artifacts/" in r.url.path
        ]
        assert len(downloads) == int(produce_archive)
        post_body = result_transport.requests[0].content
        assert (
            b'"produce_archive": true'
            if produce_archive
            else b'"produce_archive": false'
        ) in post_body
    assert not temporary_directory.exists()
    assert source.exists()


@pytest.mark.parametrize(
    "error,legacy,expected",
    [
        (
            {
                "code": "ENGINE_UNAVAILABLE",
                "message": "SECRET /tmp/private",
                "retryable": True,
                "request_id": "request",
                "correlation_id": "correlation",
            },
            "input_invalid",
            "engine_unavailable",
        ),
        ({"code": "LANGUAGE_UNAVAILABLE"}, None, "language_unavailable"),
        (None, "input_invalid", "input_invalid"),
        (
            {"code": "invalid code /tmp/private"},
            "deadline_exceeded",
            "deadline_exceeded",
        ),
        (None, "SECRET /tmp/private", "remote_failed"),
    ],
)
def test_failed_job_prefers_structured_error_and_never_resubmits(
    result_transport,
    tmp_path,
    error,
    legacy,
    expected,
):
    source = tmp_path / "source.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    result_transport.result.update(status="failed", error=error, error_code=legacy)
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as failure:
        directory = parser.tempdir
        parser.parse(source, "application/pdf")
    assert failure.value.code == expected
    assert "SECRET" not in str(failure.value)
    assert "/tmp/" not in str(failure.value)
    assert [request.method for request in result_transport.requests] == ["POST", "GET"]
    assert not directory.exists()
    assert source.exists()


def test_pdf_metadata_is_extracted_locally_from_original(
    result_transport,
    tmp_path,
    mocker,
):
    import pikepdf

    source = tmp_path / "original.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page()
        with pdf.open_metadata() as metadata:
            metadata["dc:title"] = "Local original title"
            metadata["dc:creator"] = ["Local author"]
        pdf.save(source)
    with ACLDocumentParser() as parser:
        parser.parse(source, "application/pdf")
        before = len(result_transport.requests)
        metadata = parser.extract_metadata(source, "application/pdf")
        assert any(
            entry["key"] == "title" and entry["value"] == "Local original title"
            for entry in metadata
        )
        assert any(
            entry["key"] == "creator" and entry["value"] == "Local author"
            for entry in metadata
        )
        assert len(result_transport.requests) == before


@pytest.mark.parametrize("mime", ["image/png", "image/jpeg"])
def test_image_metadata_is_empty_and_does_not_use_pdf_utility(
    result_transport,
    tmp_path,
    mocker,
    mime,
):
    utility = mocker.patch("paperless_ocr_acl.parser.extract_pdf_metadata")
    with ACLDocumentParser() as parser:
        assert parser.extract_metadata(tmp_path / "image", mime) == []
    utility.assert_not_called()


@pytest.fixture()
def operation_clock(mocker):
    class Clock:
        now = 100.0

        def __init__(self):
            self.sleeps = []

        def advance(self, seconds):
            self.now += seconds

        async def sleep(self, seconds):
            self.sleeps.append(seconds)
            self.advance(seconds)

    clock = Clock()
    # Replace only the parser's reference; asyncio keeps its real monotonic clock.
    mocker.patch(
        "paperless_ocr_acl.parser.time", SimpleNamespace(monotonic=lambda: clock.now)
    )
    mocker.patch(
        "paperless_ocr_acl.client.time", SimpleNamespace(monotonic=lambda: clock.now)
    )
    mocker.patch("paperless_ocr_acl.parser.asyncio.sleep", side_effect=clock.sleep)
    return clock


@pytest.fixture()
def source_document(tmp_path):
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    return source


class ArtifactStream(httpx.AsyncByteStream):
    def __init__(self, parts):
        self.parts = parts
        self.closed = False
        self.pulled = 0

    async def __aiter__(self):
        for part in self.parts:
            self.pulled += 1
            if callable(part):
                part = part()
            if isinstance(part, BaseException):
                raise part
            yield part

    async def aclose(self):
        self.closed = True


def artifact_response(stream, **headers):
    return httpx.Response(
        200,
        stream=stream,
        headers={
            "Content-Type": "application/pdf",
            "Digest": "sha-256=" + hashlib.sha256(mock_server.PDF_ARTIFACT).hexdigest(),
            **headers,
        },
    )


def assert_no_result(parser):
    assert parser.text == ""
    assert parser.date is None
    assert parser.page_count is None
    assert parser.archive_path is None
    assert list(parser.tempdir.iterdir()) == []


@pytest.mark.parametrize(
    "variable",
    ["PAPERLESS_OCR_ACL_TIMEOUT_SECONDS", "PAPERLESS_OCR_ACL_REQUEST_TIMEOUT_SECONDS"],
)
@pytest.mark.parametrize(
    "value", ["nan", "NaN", "inf", "-inf", "1e309", "0", "-1", "bad", ""]
)
def test_invalid_timeouts_are_configuration_errors(
    variable,
    value,
    monkeypatch,
    local_ocr_config,
    source_document,
    tmp_path,
    mocker,
):
    monkeypatch.setenv(variable, value)
    client = mocker.patch("paperless_ocr_acl.parser.httpx.AsyncClient")
    with override_settings(SCRATCH_DIR=tmp_path), ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert error.value.code == "configuration_error"
        assert_no_result(parser)
    client.assert_not_called()


@pytest.mark.parametrize("value", ["-1", "1.5", "nan", "inf", "bad", ""])
def test_invalid_retry_count_is_not_silently_coerced(value, monkeypatch):
    monkeypatch.setenv("PAPERLESS_OCR_ACL_MAX_RETRIES", value)
    with pytest.raises(OCRACLParseError) as error:
        OCRACLConfig()
    assert error.value.code == "configuration_error"


@pytest.mark.parametrize("value", ["0", "1", "3"])
def test_retry_count_accepts_nonnegative_integers(value, monkeypatch):
    monkeypatch.setenv("PAPERLESS_OCR_ACL_MAX_RETRIES", value)
    assert OCRACLConfig().max_retries == int(value)


def test_initial_post_uses_remaining_operation_budget(
    result_transport,
    operation_clock,
    local_ocr_config,
    source_document,
):
    def configure():
        operation_clock.advance(0.6)
        return effective_config()

    local_ocr_config.side_effect = configure
    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
    timeout = result_transport.requests[0].extensions["timeout"]
    assert all(value == pytest.approx(1.4) for value in timeout.values())
    assert result_transport.client.is_closed


def test_no_http_call_when_preparation_exhausts_deadline(
    result_transport,
    operation_clock,
    local_ocr_config,
    source_document,
):
    def configure():
        operation_clock.advance(2.0)
        return effective_config()

    local_ocr_config.side_effect = configure
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source_document, "application/pdf")
    assert error.value.code == "timeout"
    assert result_transport.requests == []


@pytest.mark.parametrize(
    "stage,expected_calls", [("POST", 1), ("poll", 2), ("artifact", 3)]
)
def test_expiration_prevents_next_call_or_response_consumption(
    result_transport,
    operation_clock,
    source_document,
    stage,
    expected_calls,
):
    def respond(request):
        selected = (
            request.method == "POST"
            if stage == "POST"
            else "/artifacts/" in request.url.path
            if stage == "artifact"
            else request.method == "GET" and "/artifacts/" not in request.url.path
        )
        if selected:
            operation_clock.advance(2.0)
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        directory = parser.tempdir
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == "timeout"
    assert len(result_transport.requests) == expected_calls
    assert all(response.is_closed for response in result_transport.responses)
    assert result_transport.client.is_closed
    assert not directory.exists()
    assert source_document.exists()


@pytest.mark.parametrize("failure", [503, httpx.ConnectError("SECRET")])
def test_retry_backoff_stops_at_deadline(
    result_transport,
    operation_clock,
    source_document,
    failure,
):
    def respond(request):
        operation_clock.advance(1.9)
        if isinstance(failure, Exception):
            raise failure
        return httpx.Response(failure, headers={"Retry-After": "9999"})

    result_transport.handler = respond
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source_document, "application/pdf")
    assert error.value.code == "timeout"
    assert len(result_transport.requests) == 1
    assert operation_clock.sleeps == [pytest.approx(0.1)]
    assert result_transport.client.is_closed


@pytest.mark.parametrize(
    "failure",
    [502, 503, 504, httpx.ConnectError("SECRET"), httpx.ReadTimeout("SECRET")],
)
def test_post_retry_reopens_document_and_preserves_identity_and_options(
    result_transport,
    operation_clock,
    source_document,
    mocker,
    failure,
):
    streams = []
    contents = []
    original_stream = result_transport.client.stream

    def observe_stream(method, url, **kwargs):
        if method == "POST":
            document = kwargs["files"]["document"][1]
            streams.append(document)
            contents.append(
                (document.tell(), document.read(), kwargs["files"]["options"][1])
            )
            document.seek(0)
        return original_stream(method, url, **kwargs)

    mocker.patch.object(result_transport.client, "stream", side_effect=observe_stream)

    def respond(request):
        if len(result_transport.requests) == 1:
            operation_clock.advance(0.5)
            if isinstance(failure, Exception):
                raise failure
            return httpx.Response(failure)
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        parser.configure(
            SimpleNamespace(task_id="same-task", correlation_id="same-correlation")
        )
        parser.parse(source_document, "application/pdf")
        assert parser.archive_path.read_bytes() == mock_server.PDF_ARTIFACT
    posts = [r for r in result_transport.requests if r.method == "POST"]
    assert len(posts) == 2
    assert streams[0] is not streams[1]
    assert all(stream.closed for stream in streams)
    assert contents[0] == contents[1]
    assert contents[0][:2] == (0, mock_server.PDF_ARTIFACT)
    for request in posts:
        assert request.headers["Idempotency-Key"] == "same-task"
        assert request.headers["X-Correlation-ID"] == "same-correlation"
    options = json.loads(contents[0][2])
    assert options["task_id"] == "same-task"
    assert options["correlation_id"] == "same-correlation"
    assert all(
        value == pytest.approx(2.0) for value in posts[0].extensions["timeout"].values()
    )
    assert all(
        value == pytest.approx(1.25)
        for value in posts[1].extensions["timeout"].values()
    )
    assert all(response.is_closed for response in result_transport.responses)


@pytest.mark.parametrize("stage", ["POST", "poll", "artifact"])
@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 413, 415])
def test_permanent_http_errors_are_never_retried(
    result_transport,
    operation_clock,
    source_document,
    stage,
    status,
):
    def respond(request):
        matches = (
            request.method == "POST"
            if stage == "POST"
            else "/artifacts/" in request.url.path
            if stage == "artifact"
            else request.method == "GET"
        )
        return (
            httpx.Response(status, json={"code": "SAFE_CODE", "message": "SECRET"})
            if matches
            else None
        )

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == ("unauthorized" if status in (401, 403) else "safe_code")
    assert "SECRET" not in str(error.value)
    assert (
        len(result_transport.requests) == {"POST": 1, "poll": 2, "artifact": 3}[stage]
    )
    assert operation_clock.sleeps == []
    assert result_transport.client.is_closed


@pytest.mark.parametrize("stage", ["poll", "artifact"])
@pytest.mark.parametrize(
    "failure", [503, httpx.ReadError("SECRET"), httpx.ReadTimeout("SECRET")]
)
def test_get_retry_recovers_without_resubmission(
    result_transport,
    operation_clock,
    source_document,
    stage,
    failure,
):
    attempts = []

    def respond(request):
        matches = request.method == "GET" and (
            ("/artifacts/" in request.url.path) == (stage == "artifact")
        )
        if matches:
            attempts.append(request)
            if len(attempts) == 1:
                if isinstance(failure, Exception):
                    raise failure
                return httpx.Response(failure)
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
        assert parser.archive_path.read_bytes() == mock_server.PDF_ARTIFACT
    assert len(attempts) == 2
    assert attempts[0].url == attempts[1].url
    assert len([r for r in result_transport.requests if r.method == "POST"]) == 1
    assert operation_clock.sleeps == [0.25]
    assert result_transport.client.is_closed


@pytest.mark.parametrize("max_retries", [0, 1, 2])
def test_max_retries_counts_only_additional_attempts(
    result_transport,
    operation_clock,
    source_document,
    max_retries,
):
    result_transport.config.max_retries = max_retries
    result_transport.handler = lambda request: httpx.Response(503)
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source_document, "application/pdf")
    assert error.value.code == "submit_failed"
    assert len(result_transport.requests) == 1 + max_retries
    assert len(operation_clock.sleeps) == max_retries
    assert all(response.is_closed for response in result_transport.responses)


def test_partial_download_is_discarded_before_retry(
    result_transport,
    operation_clock,
    source_document,
):
    first = ArtifactStream([mock_server.PDF_ARTIFACT[:12], httpx.ReadError("SECRET")])
    second = ArtifactStream(
        [mock_server.PDF_ARTIFACT[:3], mock_server.PDF_ARTIFACT[3:]]
    )
    downloads = []

    def respond(request):
        if "/artifacts/" in request.url.path:
            downloads.append(request)
            if len(downloads) == 2:
                assert list(parser.tempdir.iterdir()) == []
            return artifact_response(first if len(downloads) == 1 else second)
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
        assert parser.archive_path.read_bytes() == mock_server.PDF_ARTIFACT
        assert [path.name for path in parser.tempdir.iterdir()] == ["archive.pdf"]
    assert first.closed and second.closed
    assert len(downloads) == 2
    assert downloads[0].url == downloads[1].url
    assert len([r for r in result_transport.requests if r.method == "POST"]) == 1


@pytest.mark.parametrize("configured_limit", [False, True])
def test_download_stops_on_first_chunk_exceeding_limit(
    result_transport,
    operation_clock,
    source_document,
    configured_limit,
):
    limit = len(mock_server.PDF_ARTIFACT)
    if configured_limit:
        result_transport.config.max_artifact_bytes = limit
    stream = ArtifactStream(
        [mock_server.PDF_ARTIFACT[:10], b"x" * limit, b"must not read"]
    )
    result_transport.handler = lambda request: (
        artifact_response(stream) if "/artifacts/" in request.url.path else None
    )
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == (
        "artifact_too_large" if configured_limit else "invalid_artifact"
    )
    assert stream.pulled == 2
    assert stream.closed
    assert len(result_transport.requests) == 3


def test_oversize_metadata_is_rejected_before_download(
    result_transport, source_document
):
    result_transport.result["artifacts"][0]["size_bytes"] = (
        result_transport.config.max_artifact_bytes + 1
    )
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == "artifact_too_large"
    assert len(result_transport.requests) == 2


@pytest.mark.parametrize("corruption", ["hash", "digest", "type", "signature", "short"])
def test_corrupt_artifact_fails_without_retry_and_removes_partial(
    result_transport,
    operation_clock,
    source_document,
    corruption,
):
    payload = mock_server.PDF_ARTIFACT
    headers = {}
    if corruption == "hash":
        payload = payload[:-1] + b"X"
    elif corruption == "digest":
        headers["Digest"] = "sha-256=" + "0" * 64
    elif corruption == "type":
        headers["Content-Type"] = "text/plain"
    elif corruption == "signature":
        payload = b"WRONG" + payload[5:]
        sha = hashlib.sha256(payload).hexdigest()
        result_transport.result["artifacts"][0]["sha256"] = sha
        headers["Digest"] = "sha-256=" + sha
    elif corruption == "short":
        payload = payload[:-1]
    stream = ArtifactStream([payload[:10], payload[10:]])
    result_transport.handler = lambda request: (
        artifact_response(stream, **headers)
        if "/artifacts/" in request.url.path
        else None
    )
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == "invalid_artifact"
    assert stream.closed
    assert len(result_transport.requests) == 3
    assert operation_clock.sleeps == []


@pytest.mark.parametrize("stage", ["POST", "poll", "artifact"])
def test_response_reading_checks_deadline_between_chunks(
    result_transport,
    operation_clock,
    source_document,
    stage,
):
    def expire():
        operation_clock.advance(2.0)
        return b"late"

    stream = ArtifactStream([b"%PDF-", expire, b"must not read"])

    def respond(request):
        matches = (
            request.method == "POST"
            if stage == "POST"
            else "/artifacts/" in request.url.path
            if stage == "artifact"
            else request.method == "GET"
        )
        if matches:
            return (
                artifact_response(stream)
                if stage == "artifact"
                else httpx.Response(202 if stage == "POST" else 200, stream=stream)
            )
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == "timeout"
    assert stream.pulled == 2
    assert stream.closed
    assert result_transport.client.is_closed


@pytest.mark.parametrize(
    "retry_after,expected",
    [
        ("NaN", 0.1),
        ("inf", 0.1),
        ("-1", 0.1),
        ("0.5", 0.1),
        ("bad", 0.1),
        ("1", 1.0),
        ("9999", 2.0),
    ],
)
def test_poll_retry_after_is_validated_and_bounded(
    result_transport,
    operation_clock,
    source_document,
    retry_after,
    expected,
):
    result_transport.config.timeout_seconds = 10.0
    polls = []

    def respond(request):
        if request.method == "GET" and "/artifacts/" not in request.url.path:
            polls.append(request)
            if len(polls) == 1:
                return httpx.Response(
                    200,
                    json={**result_transport.result, "status": "running"},
                    headers={"Retry-After": retry_after},
                )
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
    assert operation_clock.sleeps == [expected]


def test_poll_wait_is_limited_by_remaining_budget(
    result_transport, operation_clock, source_document
):
    def respond(request):
        if request.method == "GET":
            operation_clock.advance(1.95)
            return httpx.Response(
                200,
                json={**result_transport.result, "status": "running"},
                headers={"Retry-After": "9999"},
            )
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source_document, "application/pdf")
    assert error.value.code == "timeout"
    assert len(result_transport.requests) == 2
    assert operation_clock.sleeps == [pytest.approx(0.05)]


@pytest.mark.parametrize("stage", ["POST", "poll", "artifact"])
def test_total_timeout_cancels_stalled_async_read_and_closes_resources(
    result_transport,
    source_document,
    mocker,
    stage,
):
    scopes = []
    real_timeout = asyncio.timeout

    def timeout_scope(delay):
        scope = real_timeout(None)
        scopes.append(scope)
        return scope

    mocker.patch("paperless_ocr_acl.parser.asyncio.timeout", side_effect=timeout_scope)

    class StalledStream(httpx.AsyncByteStream):
        closed = False
        cancelled = False

        async def __aiter__(self):
            yield b"%PDF-"
            # Deterministically trigger the real asyncio timeout, without waiting
            # for wall time or leaving an independent request task running.
            scopes[0].reschedule(asyncio.get_running_loop().time())
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                self.cancelled = True
                raise

        async def aclose(self):
            self.closed = True

    stream = StalledStream()

    def respond(request):
        matches = (
            request.method == "POST"
            if stage == "POST"
            else "/artifacts/" in request.url.path
            if stage == "artifact"
            else request.method == "GET"
        )
        if matches:
            return (
                artifact_response(stream)
                if stage == "artifact"
                else httpx.Response(202 if stage == "POST" else 200, stream=stream)
            )
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        directory = parser.tempdir
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == "timeout"
    assert stream.cancelled and stream.closed
    assert result_transport.client.is_closed
    assert not directory.exists()
    assert source_document.exists()


def test_expired_request_timeout_never_grants_extra_time(operation_clock):
    with pytest.raises(OCRACLParseError) as error:
        ACLDocumentParser._prazo_da_requisicao(
            SimpleNamespace(request_timeout_seconds=10), 100.0
        )
    assert error.value.code == "timeout"


@pytest.mark.parametrize(
    "failure", [httpx.ReadError("SECRET"), httpx.ReadTimeout("SECRET")]
)
def test_unreadable_permanent_error_body_does_not_retry_post(
    result_transport,
    operation_clock,
    source_document,
    failure,
):
    stream = ArtifactStream([failure])
    result_transport.handler = lambda request: httpx.Response(409, stream=stream)
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source_document, "application/pdf")
    assert error.value.code == "submit_failed"
    assert len(result_transport.requests) == 1
    assert operation_clock.sleeps == []
    assert stream.closed and result_transport.client.is_closed


@pytest.mark.parametrize("stage", ["POST", "poll"])
def test_incompatible_json_response_is_not_retried(
    result_transport,
    operation_clock,
    source_document,
    stage,
):
    def respond(request):
        if request.method == stage or (stage == "poll" and request.method == "GET"):
            return httpx.Response(
                202 if stage == "POST" else 200, json=["incompatible"]
            )
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == "invalid_response"
    assert len(result_transport.requests) == (1 if stage == "POST" else 2)
    assert operation_clock.sleeps == []


@pytest.mark.parametrize("failure", ["timeout", "disk_error"])
def test_write_failure_closes_file_and_removes_partial(
    result_transport,
    operation_clock,
    source_document,
    mocker,
    failure,
):
    original_open = Path.open
    opened = []

    class Writer:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def write(self, chunk):
            self.stream.write(chunk)
            if failure == "timeout":
                operation_clock.advance(2.0)
            else:
                raise OSError("SECRET /private/path")

    def open_file(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        if path.name == "archive.pdf.part":
            opened.append(stream)
            return Writer(stream)
        return stream

    mocker.patch.object(Path, "open", open_file)
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == ("timeout" if failure == "timeout" else "invalid_input")
    assert "SECRET" not in str(error.value)
    assert opened and all(stream.closed for stream in opened)
    assert result_transport.client.is_closed
    assert len(result_transport.requests) == 3


def test_artifact_validation_cannot_accept_result_after_deadline(
    result_transport,
    operation_clock,
    source_document,
    mocker,
):
    original_sha256 = hashlib.sha256

    class Digest:
        def __init__(self):
            self.digest = original_sha256()

        def update(self, chunk):
            self.digest.update(chunk)

        def hexdigest(self):
            operation_clock.advance(2.0)
            return self.digest.hexdigest()

    mocker.patch(
        "paperless_ocr_acl.parser.hashlib.sha256",
        side_effect=lambda *args: original_sha256(*args) if args else Digest(),
    )
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
    assert error.value.code == "timeout"
    assert result_transport.client.is_closed


def test_new_failure_clears_previously_accepted_result(
    result_transport, source_document
):
    result_transport.result.update(text="previous text", date="2026-10-31T12:00:00Z")
    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
        assert parser.text == "previous text"
        assert parser.page_count == 1
        assert parser.date is not None
        assert parser.archive_path.is_file()
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "unsupported/mime")
        assert error.value.code == "unsupported_mime"
        assert_no_result(parser)


def test_request_preparation_cannot_start_post_after_deadline(
    result_transport,
    operation_clock,
    source_document,
    mocker,
):
    build_request = result_transport.client.build_request

    def prepare(*args, **kwargs):
        request = build_request(*args, **kwargs)
        operation_clock.advance(2.0)
        return request

    mocker.patch.object(result_transport.client, "build_request", side_effect=prepare)
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source_document, "application/pdf")
    assert error.value.code == "timeout"
    assert result_transport.requests == []
    assert result_transport.client.is_closed


def test_exponential_retry_backoff_has_a_fixed_ceiling(
    result_transport,
    operation_clock,
    source_document,
):
    result_transport.config.timeout_seconds = 30.0
    result_transport.config.max_retries = 6

    def respond(request):
        return httpx.Response(503) if len(result_transport.requests) <= 6 else None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
    assert operation_clock.sleeps == [0.25, 0.5, 1.0, 2.0, 2.0, 2.0]
    assert len([r for r in result_transport.requests if r.method == "POST"]) == 7


def test_download_close_failure_discards_partial_before_retry(
    result_transport,
    operation_clock,
    source_document,
):
    class CloseFailure(ArtifactStream):
        async def aclose(self):
            self.closed = True
            raise httpx.ReadError("SECRET")

    first = CloseFailure([mock_server.PDF_ARTIFACT])
    downloads = []

    def respond(request):
        if "/artifacts/" in request.url.path:
            downloads.append(request)
            if len(downloads) == 1:
                return artifact_response(first)
            assert list(parser.tempdir.iterdir()) == []
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
        assert parser.archive_path.read_bytes() == mock_server.PDF_ARTIFACT
    assert first.closed
    assert len(downloads) == 2
    assert result_transport.client.is_closed


@pytest.mark.parametrize("status", [200, 409])
def test_close_failure_cannot_retry_or_mask_terminal_error(
    result_transport,
    operation_clock,
    source_document,
    status,
):
    class CloseFailure(ArtifactStream):
        async def aclose(self):
            self.closed = True
            raise httpx.ReadError("SECRET")

    stream = CloseFailure([b"incompatible response"])
    result_transport.handler = lambda request: httpx.Response(status, stream=stream)
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source_document, "application/pdf")
    assert error.value.code == (
        "invalid_response" if status == 200 else "submit_failed"
    )
    assert len(result_transport.requests) == 1
    assert operation_clock.sleeps == []
    assert stream.closed and result_transport.client.is_closed
