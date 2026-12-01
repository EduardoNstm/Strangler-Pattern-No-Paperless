"""HTTP/ACL integration with real OCR and Paperless thumbnail tools.

Requires the Paperless test environment plus OCRmyPDF, Tesseract and Poppler.
The fast contract and getter regressions live in test_acl_parser.py.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import unicodedata

import pikepdf
import pytest
from PIL import Image
from test_acl_parser import acl_settings as acl_settings
from test_acl_parser import live_mock_server as live_mock_server
from test_acl_parser import local_ocr_config as local_ocr_config
from test_acl_parser import mock_server
from test_acl_parser import MOCK_SERVER_PATH

from paperless_ocr_acl import parser as acl_parser
from paperless_ocr_acl.parser import ACLDocumentParser

MISSING_TOOLS = [
    name
    for name in (*mock_server.engine.REQUIRED_TOOLS, "convert")
    if shutil.which(name) is None
]


@pytest.fixture(autouse=True)
def real_prerequisites():
    if MISSING_TOOLS:
        pytest.fail(
            "Real OCR/thumbnail prerequisites missing: " + ", ".join(MISSING_TOOLS)
        )
    languages = mock_server.engine._executar(["tesseract", "--list-langs"])
    if languages.returncode or not {
        "eng",
        "por",
    } <= mock_server.engine._idiomas_disponiveis(languages.stdout):
        pytest.fail("Real ACL OCR requires eng and por language data")


@pytest.mark.parametrize("produce_archive", [True, False])
@pytest.mark.parametrize("fixture_id", ["mixed", "alpha", "jpeg", "portuguese"])
def test_real_ocr_http_acl_and_thumbnails(
    acl_settings, tmp_path, monkeypatch, fixture_id, produce_archive, local_ocr_config
):
    monkeypatch.setattr(mock_server.engine, "ENGINE", "tesseract")
    # Only the test fixture's deadline changes; production timeout policy is unchanged.
    acl_parser.OCRACLConfig().timeout_seconds = 30.0
    corpus = MOCK_SERVER_PATH.parent / "tests" / "fixtures"
    entries = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))[
        "fixtures"
    ]
    entry = next(item for item in entries if item["id"] == fixture_id)
    payload = (corpus / entry["file"]).read_bytes()
    assert hashlib.sha256(payload).hexdigest() == entry["input_sha256"]
    mime = entry["mime"]
    local_ocr_config.return_value.language = entry["language"]
    source = tmp_path / entry["file"]
    source.write_bytes(payload)
    if mime == "application/pdf":
        with pikepdf.Pdf.open(source, allow_overwriting_input=True) as digital:
            with digital.open_metadata() as metadata:
                metadata["dc:title"] = "Original local metadata"
            digital.save(source)
    original = source.read_bytes()
    with ACLDocumentParser() as parser:
        directory = parser.tempdir
        parser.parse(source, mime, produce_archive=produce_archive)
        normalized = " ".join(
            "".join(
                char
                for char in unicodedata.normalize("NFD", parser.get_text().casefold())
                if not unicodedata.combining(char)
            ).split()
        )
        for word in entry["expected_words"]:
            plain_word = "".join(
                char
                for char in unicodedata.normalize("NFD", word.casefold())
                if not unicodedata.combining(char)
            )
            assert plain_word in normalized
        assert parser.get_page_count(source, mime) == entry["pages"]
        if mime == "application/pdf":
            assert "digital blue document" in normalized
            assert any(
                entry["key"] == "title" and entry["value"] == "Original local metadata"
                for entry in parser.extract_metadata(source, mime)
            )
        assert (parser.get_archive_path() is not None) == produce_archive
        if produce_archive:
            with pikepdf.Pdf.open(parser.get_archive_path()) as pdf:
                assert len(pdf.pages) == parser.get_page_count(source, mime)
        thumbnail = parser.get_thumbnail(source, mime)
        with Image.open(thumbnail) as rendered:
            assert rendered.format == "WEBP"
            assert rendered.width > 0 and rendered.height > 0
        job = next(iter(mock_server.test_runtime.jobs.values()))
        # ACL Unicode preservation is independent of the recognizer's accuracy.
        # The service's pinned real-engine suite checks the expected accents.
        assert parser.get_text() == job["result"]["text"]
        assert ("archive" in job) == produce_archive
        if produce_archive:
            remote_archive = mock_server.test_runtime.store.verify(
                job["result"]["operation_id"], job["archive"])
            assert hashlib.sha256(remote_archive.read_bytes()).hexdigest() == job["archive"]["sha256"]
        assert bool(job["result"]["artifacts"]) == produce_archive
    assert not directory.exists()
    assert source.read_bytes() == original
