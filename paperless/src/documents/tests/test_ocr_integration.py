"""OCR policy, shadow isolation and private temporary lifecycle."""

import sys
from contextlib import contextmanager
from types import ModuleType
from types import SimpleNamespace
from unittest import mock

import pytest

from documents.models import Document
from documents.ocr_integration import compare_document_ocr
from documents.ocr_integration import resilient_parser
from paperless_testing.factories import DocumentFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def acl(monkeypatch):
    module = ModuleType("paperless_ocr_acl")

    class Error(Exception):
        def __init__(self, code):
            self.code = code

    module.OCRACLParseError = Error
    monkeypatch.setitem(sys.modules, "paperless_ocr_acl", module)
    return module


@pytest.mark.parametrize(
    "code,safe,fallback",
    [
        ("CIRCUIT_OPEN", True, True),
        ("transport_error", True, True),
        ("transport_error", False, False),
        ("timeout", False, False),
        ("timeout", True, True),
        ("input_invalid", True, False),
        ("invalid_artifact", True, False),
    ],
)
def test_fallback_only_for_allowed_unavailability(acl, code, safe, fallback, settings):
    settings.OCR_ERROR_POLICY = "legacy_fallback"
    remote = mock.Mock(name="remote", version="1")
    remote.name = "remote"
    remote.return_value.__enter__ = mock.Mock(return_value=remote.return_value)
    remote.return_value.__exit__ = mock.Mock()
    error = acl.OCRACLParseError(code)
    error.fallback_safe = safe
    remote.return_value.parse.side_effect = error
    legacy = mock.Mock()
    legacy.return_value.__enter__ = mock.Mock(return_value=legacy.return_value)
    legacy.return_value.__exit__ = mock.Mock()
    with resilient_parser(remote, legacy)() as parser:
        if fallback:
            parser.parse("input.pdf", "application/pdf", produce_archive=True)
            legacy.return_value.parse.assert_called_once()
        else:
            with pytest.raises(acl.OCRACLParseError):
                parser.parse("input.pdf", "application/pdf")
            legacy.assert_not_called()


def test_shadow_does_not_mutate_documents_and_cleans_private_files(
    acl,
    settings,
    paperless_dirs,
):
    settings.OCR_SHADOW_MODE = True
    document = DocumentFactory(
        content="legacy text",
        filename="shadow-source.pdf",
        mime_type="application/pdf",
    )
    document.source_path.parent.mkdir(parents=True, exist_ok=True)
    document.source_path.write_bytes(b"original")
    before = Document.objects.values().get(pk=document.pk)
    observed = []

    @contextmanager
    def compare(path, mime, **kwargs):
        observed.append(path)
        assert path.is_file()
        assert kwargs["operation_key"].startswith("shadow-")
        assert kwargs["produce_archive"] is False
        yield SimpleNamespace(text="remote text")

    acl.compare_ocr = compare
    compare_document_ocr.run(document.pk, "eng")
    assert Document.objects.values().get(pk=document.pk) == before
    assert document.source_path.read_bytes() == b"original"
    assert observed and not observed[0].exists()


def test_shadow_failure_does_not_escape(acl, settings, paperless_dirs):
    settings.OCR_SHADOW_MODE = True
    document = DocumentFactory(
        filename="shadow-failure.pdf",
        mime_type="application/pdf",
    )
    document.source_path.parent.mkdir(parents=True, exist_ok=True)
    document.source_path.write_bytes(b"original")
    acl.compare_ocr = mock.Mock(side_effect=acl.OCRACLParseError("CIRCUIT_OPEN"))
    compare_document_ocr.run(document.pk, "eng")
    assert document.source_path.is_file()
