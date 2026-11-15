"""Lab 7 — Backend Moderno <-> ACL: payload mapping checked against openapi.json.

Every body that crosses the wire between the ACL and the live OCR service is
recorded at the service and validated with JSON Schema, then compared with what
the legacy side (ParserProtocol) gave or received.
"""

import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema import FormatChecker

from documents.parsers import ParseError
from paperless.parsers import ParserContext
from paperless_ocr_acl.parser import ACLDocumentParser
from paperless_ocr_acl.parser import OCRACLParseError
from test_acl_parser import acl_settings as acl_settings
from test_acl_parser import live_mock_server as live_mock_server
from test_acl_parser import local_ocr_config as local_ocr_config
from test_acl_parser import mock_server

OPENAPI = json.loads(
    (Path(mock_server.__file__).parent / "openapi.json").read_text(encoding="utf-8")
)


def assert_schema(name: str, payload: object) -> None:
    Draft202012Validator(
        {"$ref": f"#/components/schemas/{name}", "components": OPENAPI["components"]},
        format_checker=FormatChecker(),
    ).validate(payload)


@pytest.fixture()
def wire(monkeypatch):
    """Record what the service received and answered, without changing either."""
    seen = {"options": [], "headers": [], "responses": []}
    handler = mock_server.OCRMockHandler
    validate, send = handler._validate_request, handler._send_json

    def record_request(self, document, document_mime, options):
        seen["options"].append(dict(options))
        seen["headers"].append(dict(self.headers))
        return validate(self, document, document_mime, options)

    def record_response(self, status, payload):
        seen["responses"].append((status, json.loads(json.dumps(payload))))
        return send(self, status, payload)

    monkeypatch.setattr(handler, "_validate_request", record_request)
    monkeypatch.setattr(handler, "_send_json", record_response)
    return seen


@pytest.fixture()
def source(tmp_path) -> Path:
    path = tmp_path / "fatura-2026.pdf"
    path.write_bytes(mock_server.PDF_ARTIFACT)
    return path


def test_outbound_request_matches_ocr_request_schema(acl_settings, wire, source):
    """Legacy -> modern: ParserProtocol arguments become a valid OcrRequest."""
    with ACLDocumentParser() as parser:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf", produce_archive=True)

    (options,) = wire["options"]
    assert_schema("OcrRequest", options)
    assert options["mime_type"] == "application/pdf"
    assert options["filename"] == source.name
    assert options["produce_archive"] is True
    assert options["ocr_mode"] == "AUTO"  # legacy OcrConfig.mode "auto"
    assert options["language"] == "eng"  # legacy OcrConfig.language


def test_outbound_request_carries_service_identity_and_no_legacy_data(
    acl_settings, wire, source, tmp_path
):
    """Only the task id and the service token cross the boundary."""
    with ACLDocumentParser() as parser:
        parser.configure(ParserContext(task_id="task-lab7", correlation_id="corr-lab7"))
        parser.parse(source, "application/pdf")

    (options,), (headers,) = wire["options"], wire["headers"]
    assert options["task_id"] == headers["Idempotency-Key"] == "task-lab7"
    assert options["correlation_id"] == headers["X-Correlation-ID"] == "corr-lab7"
    assert headers["Authorization"] == "Bearer test-acl-token"
    assert str(tmp_path) not in json.dumps(options)  # no local Path leaks


def test_inbound_responses_match_schema_and_map_to_parser_protocol(
    acl_settings, wire, source
):
    """Modern -> legacy: AcceptedJob/OcrResult are valid and reach the getters."""
    with ACLDocumentParser() as parser:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf", produce_archive=True)
        text, archive = parser.get_text(), parser.get_archive_path().read_bytes()
        pages = parser.get_page_count(source, "application/pdf")

    statuses = [status for status, _ in wire["responses"]]
    assert statuses[0] == 202 and set(statuses[1:]) == {200}
    assert_schema("AcceptedJob", wire["responses"][0][1])
    for _, body in wire["responses"][1:]:
        assert_schema("OcrResult", body)

    result = wire["responses"][-1][1]
    (artifact,) = result["artifacts"]
    assert result["status"] == "completed"
    assert text == result["text"]
    assert pages == result["page_count"]
    assert hashlib.sha256(archive).hexdigest() == artifact["sha256"]
    assert len(archive) == artifact["size_bytes"]


def test_induced_engine_failure_maps_job_error_to_legacy_parse_error(
    acl_settings, wire, source, monkeypatch
):
    """Induced failure: a failed job becomes a classified ParseError, no result."""

    def unavailable(*_args):
        raise mock_server.engine.EngineError("engine_unavailable")

    monkeypatch.setattr(mock_server.engine, "processar", unavailable)
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as failure:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf")

    result = wire["responses"][-1][1]
    assert_schema("OcrResult", result)
    assert_schema("JobError", result["error"])
    assert result["status"] == "failed"
    assert isinstance(failure.value, ParseError)  # what the legacy consumer catches
    assert failure.value.code == result["error"]["code"].lower() == "engine_unavailable"
    assert len(wire["options"]) == 1  # terminal failure is never resubmitted
    assert parser.get_text() == "" and parser.get_archive_path() is None


def test_induced_auth_failure_maps_error_schema_without_creating_job(
    acl_settings, wire, source, monkeypatch
):
    """Induced failure: a rejected service token is a 401 Error, not a retry."""
    monkeypatch.setattr(mock_server, "TOKEN", "rotated-token")
    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as failure:
        parser.configure(ParserContext())
        parser.parse(source, "application/pdf")

    ((status, body),) = wire["responses"]
    assert status == 401
    assert_schema("Error", body)
    assert failure.value.code == body["code"].lower() == "unauthorized"
    assert wire["options"] == [] and mock_server.JOBS == {}
