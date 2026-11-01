"""HTTP/ACL integration with real OCR and Paperless thumbnail tools.

Requires the Paperless test environment plus OCRmyPDF, Tesseract and Poppler.
The fast contract and getter regressions live in test_acl_parser.py.
"""

from __future__ import annotations

import io
import shutil

import pikepdf
import pytest
from PIL import Image, ImageDraw, ImageFont
from test_acl_parser import acl_settings as acl_settings
from test_acl_parser import live_mock_server as live_mock_server
from test_acl_parser import local_ocr_config as local_ocr_config
from test_acl_parser import mock_server

from paperless_ocr_acl import parser as acl_parser
from paperless_ocr_acl.parser import ACLDocumentParser

MISSING_TOOLS = [
    name
    for name in ("ocrmypdf", "tesseract", "pdftotext", "pdfinfo", "convert")
    if shutil.which(name) is None
]
pytestmark = pytest.mark.skipif(
    bool(MISSING_TOOLS),
    reason="Real OCR/thumbnail tools unavailable: " + ", ".join(MISSING_TOOLS),
)


@pytest.mark.parametrize("produce_archive", [True, False])
@pytest.mark.parametrize("mime", ["application/pdf", "image/png", "image/jpeg"])
def test_real_ocr_http_acl_and_thumbnails(
    acl_settings, tmp_path, monkeypatch, mime, produce_archive
):
    monkeypatch.setattr(mock_server.engine, "ENGINE", "tesseract")
    # Only the test fixture's deadline changes; production timeout policy is unchanged.
    acl_parser.OCRACLConfig().timeout_seconds = 30.0
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 72)
    except OSError:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf", 72
        )
    transparent = mime == "image/png"
    image = Image.new(
        "RGBA" if transparent else "RGB",
        (1800, 600),
        (255, 255, 255, 0) if transparent else "white",
    )
    ImageDraw.Draw(image).text(
        (100, 220), "SCANNED ORANGE DOCUMENT", font=font, fill="black"
    )
    source = tmp_path / ("source" + mock_server.engine.EXTENSOES[mime])
    if mime == "application/pdf":
        scanned_bytes = io.BytesIO()
        image.save(scanned_bytes, "PDF", resolution=300)
        scanned_bytes.seek(0)
        with (
            pikepdf.Pdf.open(io.BytesIO(mock_server.PDF_ARTIFACT)) as digital,
            pikepdf.Pdf.open(scanned_bytes) as scanned,
        ):
            digital.pages.extend(scanned.pages)
            with digital.open_metadata() as metadata:
                metadata["dc:title"] = "Original local metadata"
            digital.save(source)
    else:
        image.save(source, dpi=(300, 300))
    original = source.read_bytes()
    with ACLDocumentParser() as parser:
        directory = parser.tempdir
        parser.parse(source, mime, produce_archive=produce_archive)
        assert "SCANNED" in parser.get_text().upper()
        assert "ORANGE" in parser.get_text().upper()
        assert parser.get_page_count(source, mime) == (
            2 if mime == "application/pdf" else 1
        )
        if mime == "application/pdf":
            assert "OCR mock artifact" in parser.get_text()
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
        job = next(iter(mock_server.JOBS.values()))
        assert ("pdf" in job) == produce_archive
        assert bool(job["result"]["artifacts"]) == produce_archive
    assert not directory.exists()
    assert source.read_bytes() == original
