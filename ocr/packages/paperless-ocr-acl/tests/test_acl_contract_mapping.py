"""Lab 7 - Backend Moderno <-> ACL: result envelope mapping onto the legacy parser.

Complements test_acl_schema_mapping.py, which covers the outbound request and
the induced service failures. Here the focus is the inbound side: the status
enum, the optional fields the contract allows a server to omit or to add, the
date mapping and the full error code enum. Every expectation is read from
services/ocr-mock/openapi.json instead of being written by hand.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

import httpx
import pytest

from test_acl_parser import (
    assert_no_result,
    local_ocr_config as local_ocr_config,
    operation_clock as operation_clock,
    result_transport as result_transport,
    source_document as source_document,
)
from paperless_ocr_acl.parser import (
    POLL_MAXIMO_SEGUNDOS,
    ACLDocumentParser,
    OCRACLParseError,
)

CONTRACT_PATH = (
    Path(
        os.environ.get(
            "OCR_MOCK_SOURCE_DIR",
            str(Path(__file__).resolve().parents[3] / "services" / "ocr-mock"),
        ),
    )
    / "openapi.json"
)
CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
SCHEMAS = CONTRACT["components"]["schemas"]
ERROR_CODES = SCHEMAS["Error"]["properties"]["code"]["enum"]
STATUS_VALUES = SCHEMAS["OcrResult"]["properties"]["status"]["enum"]
OPERATION_ID = "0f4b9c8e-5f1a-4a6c-9d2b-7e8f1a2b3c4d"


def validate(instance, schema, path="$"):
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[1]
        validate(instance, SCHEMAS[name], path)
        return
    if "const" in schema:
        assert instance == schema["const"], f"{path}: expected {schema['const']!r}"
    if "enum" in schema:
        assert instance in schema["enum"], f"{path}: {instance!r} is outside the enum"
    kind = schema.get("type")
    if kind == "object":
        assert isinstance(instance, dict), f"{path}: is not an object"
        properties = schema.get("properties", {})
        for field in schema.get("required", []):
            assert field in instance, f"{path}: required field {field} is missing"
        if schema.get("additionalProperties") is False:
            unexpected = sorted(set(instance) - set(properties))
            assert not unexpected, f"{path}: fields outside the contract {unexpected}"
        for field, value in instance.items():
            if field in properties:
                validate(value, properties[field], f"{path}.{field}")
    elif kind == "array":
        assert isinstance(instance, list), f"{path}: is not an array"
        for index, item in enumerate(instance):
            validate(item, schema["items"], f"{path}[{index}]")
    elif kind == "string":
        assert isinstance(instance, str), f"{path}: is not a string"
        limit = schema.get("maxLength")
        assert limit is None or len(instance) <= limit, f"{path}: exceeds maxLength"
        pattern = schema.get("pattern")
        assert pattern is None or re.fullmatch(pattern, instance), f"{path}: pattern"
        if schema.get("format") == "date-time":
            moment = datetime.datetime.fromisoformat(instance.replace("Z", "+00:00"))
            assert moment.tzinfo is not None, f"{path}: date-time without offset"
        if schema.get("format") == "uuid":
            uuid.UUID(instance)
    elif kind == "integer":
        assert type(instance) is int, f"{path}: is not an integer"
        floor = schema.get("minimum")
        assert floor is None or instance >= floor, f"{path}: below the minimum"
    elif kind == "boolean":
        assert isinstance(instance, bool), f"{path}: is not a boolean"


@pytest.fixture()
def contract_transport(result_transport):
    result_transport.result["operation_id"] = OPERATION_ID
    accepted = {
        "contract_version": "1",
        "operation_id": OPERATION_ID,
        "status": "accepted",
        "request_id": "contract-request",
        "expires_at": result_transport.result["expires_at"],
    }
    validate(accepted, SCHEMAS["AcceptedJob"])
    result_transport.accepted = accepted

    def respond(request):
        if request.method == "POST":
            return httpx.Response(202, json=accepted)
        return None

    result_transport.handler = respond
    return result_transport


def envelope(contract_transport, status, **extra):
    payload = {
        "contract_version": "1",
        "operation_id": OPERATION_ID,
        "expires_at": contract_transport.result["expires_at"],
        "status": status,
        **extra,
    }
    validate(payload, SCHEMAS["OcrResult"])
    return payload


def test_the_whole_status_enum_is_polled_and_cancelled_has_no_legacy_meaning(
    contract_transport,
    operation_clock,
    source_document,
):
    sequence = ["queued", "running", "cancelled"]
    assert all(state in STATUS_VALUES for state in sequence)
    pending = [envelope(contract_transport, state) for state in sequence]

    def respond(request):
        if request.method == "POST":
            return httpx.Response(202, json=contract_transport.accepted)
        if pending:
            return httpx.Response(200, json=pending.pop(0))
        return None

    contract_transport.handler = respond
    with ACLDocumentParser() as parser:
        scratch = parser.tempdir
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
        assert list(scratch.iterdir()) == []

    assert error.value.code == "invalid_response"
    polls = [
        r
        for r in contract_transport.requests
        if r.method == "GET" and "/artifacts/" not in r.url.path
    ]
    assert len(polls) == len(sequence)
    assert not any("/artifacts/" in r.url.path for r in contract_transport.requests)
    assert len(operation_clock.sleeps) == len(sequence) - 1
    assert all(0 < wait <= POLL_MAXIMO_SEGUNDOS for wait in operation_clock.sleeps)
    assert source_document.is_file()


def test_optional_diagnostic_fields_never_reach_the_legacy_text(
    contract_transport,
    operation_clock,
    source_document,
):
    recognised = "Texto reconhecido, sem diagnostico do servidor"
    contract_transport.result["text"] = recognised
    contract_transport.result["engine"] = "tesseract"
    contract_transport.result["engine_version"] = "5.3.4"
    contract_transport.result["warnings"] = [
        "pagina 2 com baixa resolucao",
        "idioma detectado difere do solicitado",
    ]
    validate(contract_transport.result, SCHEMAS["OcrResult"])

    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
        text = parser.get_text()
        assert text == recognised
        assert parser.get_archive_path() is not None

    for warning in contract_transport.result["warnings"]:
        assert warning not in text
    assert contract_transport.result["engine"] not in text
    assert contract_transport.result["engine_version"] not in text


def test_completed_result_maps_onto_the_legacy_parser_surface(
    contract_transport,
    operation_clock,
    source_document,
):
    contract_transport.result["text"] = "Conteudo reconhecido pelo servico moderno"
    contract_transport.result["date"] = "2026-03-14T10:30:00Z"
    contract_transport.result["page_count"] = 3
    validate(contract_transport.result, SCHEMAS["OcrResult"])
    artifact = contract_transport.result["artifacts"][0]

    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
        archive = parser.get_archive_path()
        assert parser.get_text() == contract_transport.result["text"]
        assert parser.get_date() == datetime.datetime(
            2026,
            3,
            14,
            10,
            30,
            tzinfo=datetime.UTC,
        )
        assert parser.get_page_count(source_document, "application/pdf") == 3
        assert archive is not None and archive.is_file()
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == artifact["sha256"]
        assert archive.stat().st_size == artifact["size_bytes"]


def test_result_without_the_optional_contract_fields_still_maps(
    contract_transport,
    operation_clock,
    source_document,
):
    minimal = envelope(
        contract_transport,
        "completed",
        text="texto de um servidor sem os campos opcionais",
        artifacts=contract_transport.result["artifacts"],
    )
    assert "date" not in minimal
    assert "page_count" not in minimal
    contract_transport.result.clear()
    contract_transport.result.update(minimal)

    with ACLDocumentParser() as parser:
        parser.parse(source_document, "application/pdf")
        assert parser.get_text() == minimal["text"]
        assert parser.get_date() is None
        assert parser.get_archive_path() is not None
        assert parser.get_page_count(source_document, "application/pdf") == 1


@pytest.mark.parametrize("contract_code", ERROR_CODES)
def test_every_contract_error_code_maps_to_a_legacy_acl_code(
    contract_transport,
    operation_clock,
    source_document,
    contract_code,
):
    failure = {
        "code": contract_code,
        "message": "detalhe interno do servico moderno",
        "retryable": False,
        "request_id": "falha-request",
        "correlation_id": "falha-correlation",
    }
    validate(failure, SCHEMAS["Error"])

    def respond(request):
        if request.method == "POST":
            return httpx.Response(400, json=failure)
        return None

    contract_transport.handler = respond
    with ACLDocumentParser() as parser:
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)

    assert error.value.code == contract_code.lower()
    reported = str(error.value)
    assert failure["message"] not in reported
    assert failure["request_id"] not in reported
    assert failure["correlation_id"] not in reported
    assert operation_clock.sleeps == []
