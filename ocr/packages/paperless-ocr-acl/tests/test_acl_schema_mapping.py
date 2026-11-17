"""Lab 7 — Backend Moderno <-> ACL: payload mapping checked against openapi.json.

Every body that crosses the wire between the ACL and the live OCR service is
recorded at the service and validated with JSON Schema, then compared with what
the legacy side (ParserProtocol) gave or received.
"""

import hashlib
import json
from pathlib import Path

import httpx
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


def test_outbound_and_inbound_without_archive_maps_empty_artifacts_schema(
    acl_settings, wire, tmp_path,
):
    """Legacy <-> modern: image/png with produce_archive=False maps text without PDF artifact."""
    png_source = tmp_path / "comprovante.png"
    png_source.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-payload")

    with ACLDocumentParser() as parser:
        parser.configure(
            ParserContext(
                task_id="task-no-archive",
                correlation_id="corr-no-archive",
                ocr_language="por+eng",
            ),
        )
        parser.parse(png_source, "image/png", produce_archive=False)
        text = parser.get_text()
        archive_path = parser.get_archive_path()
        pages = parser.get_page_count(png_source, "image/png")

    (options,) = wire["options"]
    assert_schema("OcrRequest", options)
    assert options["mime_type"] == "image/png"
    assert options["filename"] == "comprovante.png"
    assert options["produce_archive"] is False
    assert options["language"] == "por+eng"

    assert_schema("AcceptedJob", wire["responses"][0][1])
    result = wire["responses"][-1][1]
    assert_schema("OcrResult", result)
    assert result["status"] == "completed"
    assert result["artifacts"] == []
    assert text == result["text"]
    assert pages == result["page_count"]
    assert archive_path is None


def test_health_endpoint_matches_openapi_schema_for_ready_and_unavailable_states(
    live_mock_server, monkeypatch,
):
    """Service readiness: GET /health payloads match 200 and 503 OpenAPI schemas."""
    health_schemas = OPENAPI["paths"]["/health"]["get"]["responses"]
    schema_200 = health_schemas["200"]["content"]["application/json"]["schema"]
    schema_503 = health_schemas["503"]["content"]["application/json"]["schema"]

    resp_ok = httpx.get(f"{live_mock_server}/health", timeout=2.0)
    assert resp_ok.status_code == 200
    body_ok = resp_ok.json()
    Draft202012Validator(schema_200, format_checker=FormatChecker()).validate(body_ok)
    assert body_ok["ready"] is True and body_ok["contract_version"] == "1"

    monkeypatch.setattr(
        mock_server.engine,
        "verificar_prontidao",
        lambda: mock_server.engine.EngineHealth(
            ready=False,
            engine="ocrmypdf-tesseract",
            engine_version=None,
            error_code="engine_unavailable",
        ),
    )
    resp_down = httpx.get(f"{live_mock_server}/health", timeout=2.0)
    assert resp_down.status_code == 503
    body_down = resp_down.json()
    Draft202012Validator(schema_503, format_checker=FormatChecker()).validate(body_down)
    assert body_down["ready"] is False
    assert body_down["error_code"] == "engine_unavailable"


def test_induced_idempotency_conflict_returns_409_error_schema_and_maps_to_parse_error(
    acl_settings, wire, source, tmp_path,
):
    """Induced failure: reusing Idempotency-Key with different payload returns 409 Error."""
    other_source = tmp_path / "outro-documento.pdf"
    other_source.write_bytes(mock_server.PDF_ARTIFACT + b"\n%different-bytes")

    with ACLDocumentParser() as first_parser:
        first_parser.configure(
            ParserContext(task_id="idem-key-1", correlation_id="corr-idem-1"),
        )
        first_parser.parse(source, "application/pdf")

    wire["responses"].clear()
    with ACLDocumentParser() as second_parser, pytest.raises(
        OCRACLParseError,
    ) as failure:
        second_parser.configure(
            ParserContext(task_id="idem-key-1", correlation_id="corr-idem-2"),
        )
        second_parser.parse(other_source, "application/pdf")

    ((status, body),) = wire["responses"]
    assert status == 409
    assert_schema("Error", body)
    assert body["code"] == "IDEMPOTENCY_CONFLICT"
    assert body["retryable"] is False
    assert body["correlation_id"] == "corr-idem-2"
    assert isinstance(failure.value, ParseError)
    assert failure.value.code == "idempotency_conflict"
    assert len(mock_server.JOBS) == 1


def test_induced_corrupted_artifact_digest_fails_integrity_check_and_cleans_scratch(
    acl_settings, wire, source, monkeypatch,
):
    """Induced failure: tampered PDF bytes after valid OcrResult trigger invalid_artifact."""
    original_processar = mock_server._processar_job

    def processar_e_corromper(*args):
        original_processar(*args)
        operation_id = args[0]
        with mock_server.LOCK:
            job = mock_server.JOBS.get(operation_id)
            if job is not None and "pdf" in job:
                # Corrupt bytes while keeping announced size_bytes and sha256 metadata
                pdf_bytes = job["pdf"]
                job["pdf"] = pdf_bytes[:-4] + b"XXXX"

    monkeypatch.setattr(mock_server, "_processar_job", processar_e_corromper)

    with ACLDocumentParser() as parser, pytest.raises(OCRACLParseError) as failure:
        tempdir = parser.tempdir
        parser.configure(ParserContext(task_id="task-corrupt", correlation_id="corr-corrupt"))
        parser.parse(source, "application/pdf", produce_archive=True)
        assert parser.get_archive_path() is None
        assert not (tempdir / "archive.pdf").exists()
        assert not (tempdir / "archive.pdf.part").exists()

    assert_schema("AcceptedJob", wire["responses"][0][1])
    completed = wire["responses"][-1][1]
    assert_schema("OcrResult", completed)
    assert_schema("Artifact", completed["artifacts"][0])
    assert isinstance(failure.value, ParseError)
    assert failure.value.code == "invalid_artifact"


def test_transient_503_on_poll_retries_and_completes_with_valid_schemas(
    acl_settings, wire, source, monkeypatch,
):
    """Induced transient failure: a 503 on first status poll retries and still maps OcrResult."""
    original_do_get = mock_server.OCRMockHandler.do_GET
    poll_calls = {"count": 0}

    def flaky_do_get(self):
        if self.path.startswith("/v1/ocr-jobs/") and "/artifacts/" not in self.path:
            poll_calls["count"] += 1
            if poll_calls["count"] == 1:
                self._send_error("engine_unavailable")
                return
        return original_do_get(self)

    monkeypatch.setattr(mock_server.OCRMockHandler, "do_GET", flaky_do_get)

    with ACLDocumentParser() as parser:
        parser.configure(ParserContext(task_id="task-retry-poll", correlation_id="corr-retry"))
        parser.parse(source, "application/pdf", produce_archive=True)
        text = parser.get_text()
        archive = parser.get_archive_path()
        assert archive is not None and archive.exists()

    assert len(wire["options"]) == 1  # job was submitted only once
    assert poll_calls["count"] >= 2
    assert wire["responses"][0][0] == 202
    assert_schema("AcceptedJob", wire["responses"][0][1])
    status_503, body_503 = wire["responses"][1]
    assert status_503 == 503
    assert_schema("Error", body_503)
    assert body_503["code"] == "ENGINE_UNAVAILABLE" and body_503["retryable"] is True
    final_status, final_body = wire["responses"][-1]
    assert final_status == 200
    assert_schema("OcrResult", final_body)
    assert text == final_body["text"]
