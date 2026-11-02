"""Invalid contract envelopes/metadata using the existing Paperless ACL harness."""

import httpx
import pytest

from test_acl_parser import (
    assert_no_result,
    local_ocr_config as local_ocr_config,
    operation_clock as operation_clock,
    result_transport as result_transport,
    source_document as source_document,
)
from paperless_ocr_acl.parser import ACLDocumentParser, OCRACLParseError


@pytest.mark.parametrize(
    "stage,field,value",
    [
        ("POST", "contract_version", "2"),
        ("POST", "status", "completed"),
        ("POST", "expires_at", "2000-01-01T00:00:00Z"),
        ("poll", "contract_version", "2"),
        ("poll", "operation_id", "another-operation"),
        ("poll", "status", "unknown"),
        ("poll", "expires_at", "not-a-date"),
        ("poll", "text", None),
        ("poll", "artifacts", {}),
    ],
)
def test_invalid_contract_envelope_fails_without_retry(
    result_transport, operation_clock, source_document, stage, field, value, tmp_path
):
    sentinel = tmp_path / "unrelated.txt"
    sentinel.write_text("preserve sibling", encoding="utf-8")

    def respond(request):
        if request.method == stage or (stage == "poll" and request.method == "GET"):
            response = result_transport.default_response(request)
            payload = response.json()
            payload[field] = value
            return httpx.Response(response.status_code, json=payload)
        return None

    result_transport.handler = respond
    with ACLDocumentParser() as parser:
        scratch = parser.tempdir
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
        assert list(scratch.iterdir()) == []
    assert error.value.code == "invalid_response"
    assert len(result_transport.requests) == (1 if stage == "POST" else 2)
    assert operation_clock.sleeps == []
    assert result_transport.client.is_closed
    assert all(response.is_closed for response in result_transport.responses)
    assert not scratch.exists()
    assert sentinel.read_text(encoding="utf-8") == "preserve sibling"
    assert source_document.exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("size_bytes", True),
        ("size_bytes", 0),
        ("sha256", "invalid"),
        ("expires_at", "2000-01-01T00:00:00Z"),
        ("media_type", "image/png"),
    ],
)
def test_invalid_artifact_metadata_never_starts_download(
    result_transport, operation_clock, source_document, field, value
):
    result_transport.result["artifacts"][0][field] = value
    with ACLDocumentParser() as parser:
        scratch = parser.tempdir
        with pytest.raises(OCRACLParseError) as error:
            parser.parse(source_document, "application/pdf")
        assert_no_result(parser)
        assert list(scratch.iterdir()) == []
    assert error.value.code == "invalid_response"
    assert len(result_transport.requests) == 2
    assert not any(
        "/artifacts/" in request.url.path for request in result_transport.requests
    )
    assert result_transport.client.is_closed
    assert operation_clock.sleeps == []
    assert not scratch.exists()
