"""Real OCR regressions; skipped explicitly when the external toolchain is absent.

Run separately with: python -m unittest discover -s services/ocr-mock/tests -p test_engine_real.py -v
"""

from __future__ import annotations

import hashlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine

TOOLS = ("ocrmypdf", "tesseract", "pdftotext", "pdfinfo")
MISSING_TOOLS = [name for name in TOOLS if shutil.which(name) is None]


@unittest.skipIf(
    MISSING_TOOLS, "Real OCR tools unavailable: " + ", ".join(MISSING_TOOLS)
)
class RealEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import pikepdf
            from PIL import Image
            from PIL import ImageDraw
            from PIL import ImageFont
        except ImportError as error:
            raise unittest.SkipTest(
                "Real PDF/image fixture dependencies unavailable"
            ) from error
        cls.pikepdf = pikepdf
        cls.Image = Image
        cls.ImageDraw = ImageDraw
        for font in (
            "DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ):
            try:
                cls.font = ImageFont.truetype(font, 72)
                break
            except OSError:
                continue
        else:
            raise unittest.SkipTest(
                "A readable TrueType font is required for OCR fixtures"
            )

    def setUp(self):
        self.engine_patch = patch.object(engine, "ENGINE", "tesseract")
        self.engine_patch.start()
        self.addCleanup(self.engine_patch.stop)

    def image(self, text="SCANNED ORANGE DOCUMENT", *, transparent=False):
        image = self.Image.new(
            "RGBA" if transparent else "RGB",
            (1800, 600),
            (255, 255, 255, 0) if transparent else "white",
        )
        self.ImageDraw.Draw(image).text((100, 220), text, font=self.font, fill="black")
        return image

    def image_bytes(self, *, transparent=False, fmt="PNG"):
        output = io.BytesIO()
        self.image(transparent=transparent).save(output, fmt, dpi=(300, 300))
        return output.getvalue()

    def scan_pdf(self):
        output = io.BytesIO()
        self.image().save(output, "PDF", resolution=300)
        return output.getvalue()

    def digital_pdf(self):
        pdf = self.pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(432, 144))
        page.Resources = self.pikepdf.Dictionary(
            Font=self.pikepdf.Dictionary(
                F1=self.pikepdf.Dictionary(
                    Type=self.pikepdf.Name.Font,
                    Subtype=self.pikepdf.Name.Type1,
                    BaseFont=self.pikepdf.Name.Helvetica,
                )
            )
        )
        page.Contents = pdf.make_stream(
            b"BT /F1 16 Tf 30 80 Td (DIGITAL BLUE DOCUMENT) Tj ET"
        )
        output = io.BytesIO()
        pdf.save(output)
        pdf.close()
        return output.getvalue()

    def mixed_pdf(self):
        with (
            self.pikepdf.Pdf.open(io.BytesIO(self.digital_pdf())) as digital,
            self.pikepdf.Pdf.open(io.BytesIO(self.scan_pdf())) as scanned,
        ):
            pdf = self.pikepdf.Pdf.new()
            pdf.pages.extend(digital.pages)
            pdf.pages.extend(scanned.pages)
            pdf.pages.extend(digital.pages)
            output = io.BytesIO()
            pdf.save(output)
            pdf.close()
            return output.getvalue()

    def assert_result(self, document, mime, expected_pages, *words):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / ("document" + engine.EXTENSOES[mime])
            source.write_bytes(document)
            result = engine.processar(source.read_bytes(), mime, "eng")
            self.assertEqual(source.read_bytes(), document)
        self.assertEqual(result.page_count, expected_pages)
        self.assertEqual(result.sha256, hashlib.sha256(result.pdf).hexdigest())
        with self.pikepdf.Pdf.open(io.BytesIO(result.pdf)) as pdf:
            self.assertEqual(len(pdf.pages), expected_pages)
        for word in words:
            self.assertIn(word, result.text.upper())
        self.assertNotIn("[OCR skipped", result.text)
        return result

    def test_digital_pdf_preserves_original_text(self):
        self.assert_result(self.digital_pdf(), "application/pdf", 1, "DIGITAL", "BLUE")

    def test_image_only_pdf_is_recognized(self):
        self.assert_result(self.scan_pdf(), "application/pdf", 1, "SCANNED", "ORANGE")

    def test_mixed_multipage_pdf_keeps_both_kinds_of_text(self):
        result = self.assert_result(
            self.mixed_pdf(),
            "application/pdf",
            3,
            "DIGITAL",
            "BLUE",
            "SCANNED",
            "ORANGE",
        )
        self.assertEqual(result.text.upper().count("DIGITAL"), 2)

    def test_transparent_png_is_recognized(self):
        self.assert_result(
            self.image_bytes(transparent=True), "image/png", 1, "SCANNED", "ORANGE"
        )

    def test_jpeg_is_recognized(self):
        self.assert_result(
            self.image_bytes(fmt="JPEG"), "image/jpeg", 1, "SCANNED", "ORANGE"
        )

    def test_blank_valid_pdf_can_have_empty_text(self):
        output = io.BytesIO()
        self.Image.new("RGB", (1800, 600), "white").save(output, "PDF", resolution=300)
        result = self.assert_result(output.getvalue(), "application/pdf", 1)
        self.assertEqual(result.text, "")

    def test_invalid_document_and_unavailable_language(self):
        for data, language, code in (
            (b"invalid pdf", "eng", "input_invalid"),
            (self.digital_pdf(), "dev02_missing_language", "language_unavailable"),
        ):
            with (
                self.subTest(code=code),
                self.assertRaises(engine.EngineError) as error,
            ):
                engine.processar(data, "application/pdf", language)
            self.assertEqual(error.exception.code, code)


if __name__ == "__main__":
    unittest.main()
