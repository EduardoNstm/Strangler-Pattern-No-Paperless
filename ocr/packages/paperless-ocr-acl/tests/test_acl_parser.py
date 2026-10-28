from __future__ import annotations

import importlib.util
import os
import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

import pytest
from django.test import override_settings

from documents.parsers import ParseError
from paperless.parsers import ParserContext
from paperless.parsers import ParserProtocol
from paperless_ocr_acl.parser import ACLDocumentParser
from paperless_ocr_acl.parser import OCRACLParseError
from paperless_ocr_acl.parser import acl_feature_enabled
from paperless_ocr_acl.parser import route_to_acl_if_eligible
from paperless.parsers.remote import RemoteDocumentParser
from paperless.parsers.tesseract import RasterisedDocumentParser

MOCK_SERVER_PATH = Path(
    os.environ.get(
        "OCR_MOCK_SOURCE_DIR",
        str(Path(__file__).resolve().parents[4] / "poc" / "ocr-mock"),
    ),
) / "server.py"
SPEC = importlib.util.spec_from_file_location("ocr_mock_server_for_acl_tests", MOCK_SERVER_PATH)
assert SPEC and SPEC.loader
mock_server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mock_server)


@pytest.fixture()
def live_mock_server():
    old_token = mock_server.TOKEN
    mock_server.TOKEN = "test-acl-token"
    with mock_server.LOCK:
        mock_server.JOBS.clear()
        mock_server.IDEMPOTENCY.clear()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), mock_server.OCRMockHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
        mock_server.TOKEN = old_token


@pytest.fixture()
def acl_settings(live_mock_server: str, tmp_path: Path, mocker, monkeypatch):
    mocker.patch(
        "paperless_ocr_acl.parser.OcrConfig",
        return_value=Mock(mode="auto", language="eng"),
    )
    mocker.patch(
        "paperless_ocr_acl.parser.OCRACLConfig",
        return_value=Mock(
            endpoint=live_mock_server,
            api_token="test-acl-token",
            timeout_seconds=2.0,
            request_timeout_seconds=2.0,
            max_document_bytes=10 * 1024 * 1024,
            max_retries=2,
        ),
    )
    monkeypatch.setenv("PAPERLESS_OCR_ACL_API_TOKEN", "test-acl-token")
    with override_settings(
        SCRATCH_DIR=tmp_path,
    ):
        yield


def test_parser_satisfies_protocol() -> None:
    parser = ACLDocumentParser()
    try:
        assert isinstance(parser, ParserProtocol)
    finally:
        parser.__exit__(None, None, None)


def test_routing_is_opt_in_scoped_and_preserves_azure(monkeypatch) -> None:
    monkeypatch.delenv("PAPERLESS_OCR_ACL_ENABLED", raising=False)
    assert acl_feature_enabled() is False
    monkeypatch.setenv("PAPERLESS_OCR_ACL_ENABLED", "true")
    assert acl_feature_enabled() is True
    assert route_to_acl_if_eligible(
        RasterisedDocumentParser,
        "application/pdf",
        allow_remote=True,
        enabled=False,
    ) is RasterisedDocumentParser
    assert route_to_acl_if_eligible(
        RasterisedDocumentParser,
        "application/pdf",
        allow_remote=True,
    ) is ACLDocumentParser
    assert route_to_acl_if_eligible(
        RasterisedDocumentParser,
        "application/pdf",
        allow_remote=False,
    ) is RasterisedDocumentParser
    assert route_to_acl_if_eligible(
        RasterisedDocumentParser,
        "image/tiff",
        allow_remote=True,
    ) is RasterisedDocumentParser
    assert route_to_acl_if_eligible(
        RemoteDocumentParser,
        "application/pdf",
        allow_remote=True,
    ) is RemoteDocumentParser


def test_acl_round_trip_returns_text_and_verified_archive(acl_settings, tmp_path: Path) -> None:
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    with ACLDocumentParser() as parser:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf", produce_archive=True)
        assert parser.get_text() == "OCR mock result"
        archive = parser.get_archive_path()
        assert archive is not None and archive.read_bytes().startswith(b"%PDF-")
        assert parser.get_page_count(source, "application/pdf") == 1


def test_acl_retry_reuses_task_idempotency_key(acl_settings, tmp_path: Path, mocker) -> None:
    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    mocker.patch("paperless_ocr_acl.parser._current_task_id", return_value="stable-retry")
    for _ in range(2):
        with ACLDocumentParser() as parser:
            parser.configure(ParserContext())
            parser.parse(source, "application/pdf", produce_archive=True)
    assert len(mock_server.JOBS) == 1


def test_acl_retries_transient_failure_without_creating_a_second_job(
    acl_settings,
    tmp_path: Path,
    mocker,
) -> None:
    import httpx

    source = tmp_path / "input.pdf"
    source.write_bytes(mock_server.PDF_ARTIFACT)
    mocker.patch("paperless_ocr_acl.parser._current_task_id", return_value="stable-transient")

    original = httpx.Client.post
    chamadas = {"n": 0}

    def post_instavel(self, *args, **kwargs):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            raise httpx.ConnectError("conexao recusada")
        return original(self, *args, **kwargs)

    mocker.patch.object(httpx.Client, "post", post_instavel)

    with ACLDocumentParser() as parser:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf", produce_archive=True)
        assert parser.get_text() == "OCR mock result"

    assert chamadas["n"] == 2
    assert len(mock_server.JOBS) == 1


def test_acl_error_is_classified_and_never_falls_back(
    acl_settings,
    live_mock_server: str,
    tmp_path: Path,
    mocker,
):
    source = tmp_path / "input.pdf"
    source.write_bytes(b"sample bytes")
    mocker.patch(
        "paperless_ocr_acl.parser.OCRACLConfig",
        return_value=Mock(
            endpoint=live_mock_server,
            api_token="wrong-token",
            timeout_seconds=2.0,
            request_timeout_seconds=2.0,
            max_retries=2,
            max_document_bytes=10 * 1024 * 1024,
        ),
    )
    with ACLDocumentParser() as parser, pytest.raises(ParseError) as error:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf")
    assert isinstance(error.value, OCRACLParseError)
    assert error.value.code == "unauthorized"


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
        ),
    )
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
        parser.parse(source, "application/pdf")
    assert error.value.code == "document_too_large"


def test_acl_timeout_is_a_classified_parse_error(mocker, tmp_path: Path):
    class SlowHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            threading.Event().wait(0.2)

        def log_message(self, format: str, *args: object) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    mocker.patch(
        "paperless_ocr_acl.parser.OcrConfig",
        return_value=Mock(mode="auto", language="eng"),
    )
    mocker.patch(
        "paperless_ocr_acl.parser.OCRACLConfig",
        return_value=Mock(
            endpoint=f"http://127.0.0.1:{httpd.server_address[1]}",
            api_token="test-token",
            timeout_seconds=0.05,
            request_timeout_seconds=0.05,
            max_retries=2,
            max_document_bytes=1024,
        ),
    )
    source = tmp_path / "input.pdf"
    source.write_bytes(b"sample bytes")
    try:
        with override_settings(
            SCRATCH_DIR=tmp_path,
        ):
            with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as error:
                parser.configure(ParserContext())
                parser.parse(source, "application/pdf")
        assert error.value.code == "timeout"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
