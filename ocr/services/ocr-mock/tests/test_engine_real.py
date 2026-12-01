"""Real recognition. Explicit selection fails if prerequisites are absent.

python -m unittest discover -s services/ocr-mock/tests -p test_engine_real.py -v
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine
from http_support import OCRHTTPTestCase, server
from ocr_corpus import CORPUS, content, normalize


def require_real_tools():
    missing = [name for name in engine.REQUIRED_TOOLS if shutil.which(name) is None]
    if missing:
        raise RuntimeError("Real OCR prerequisites missing: " + ", ".join(missing))
    import pikepdf  # noqa: F401
    from PIL import Image  # noqa: F401

    languages = engine._executar(["tesseract", "--list-langs"])
    if languages.returncode or not {"eng", "por"} <= engine._idiomas_disponiveis(
        languages.stdout
    ):
        raise RuntimeError("Real OCR requires both eng and por language data")


class RealEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_real_tools()

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="test-real-ocr-")
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.addCleanup(patch.stopall)
        patch.object(engine, "ENGINE", "tesseract").start()
        patch.object(engine.tempfile, "tempdir", str(self.base)).start()

    def extract(self, payload, name):
        pdf = self.base / name
        pdf.write_bytes(payload)
        result = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(pdf), "-"],
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        return result.stdout.decode("utf-8")

    def assert_result(self, identifier):
        import pikepdf

        entry = next(e for e in CORPUS if e["id"] == identifier)
        payload = content(entry)
        self.assertEqual(hashlib.sha256(payload).hexdigest(), entry["input_sha256"])
        result = engine.processar(payload, entry["mime"], entry["language"])
        self.assertEqual(result.page_count, entry["pages"])
        self.assertEqual(result.sha256, hashlib.sha256(result.pdf).hexdigest())
        self.assertFalse(list(self.base.glob("ocr-engine-*")), "Engine scratch leaked")
        with pikepdf.Pdf.open(io.BytesIO(result.pdf)) as pdf:
            self.assertEqual(len(pdf.pages), entry["pages"])
            check = getattr(pdf, "check_pdf_syntax", None) or pdf.check
            self.assertFalse(check())
        extracted = self.extract(result.pdf, "result.pdf")
        self.assertEqual(normalize(result.text), normalize(extracted))
        for word in entry["expected_words"]:
            self.assertIn(
                normalize(word, accents=False), normalize(extracted, accents=False)
            )
        self.assertNotIn("[OCR skipped", result.text)
        if not entry["expected_words"]:
            self.assertEqual(normalize(extracted), "")
        if entry["mime"] == "application/pdf":
            original = self.extract(payload, "input.pdf")
            pages = original.split("\f")[: entry["pages"]]
            self.assertEqual(
                [bool(normalize(page)) for page in pages], entry["text_layer_by_page"]
            )
            if identifier == "digital":
                self.assertEqual(normalize(original), normalize(extracted))
            if identifier == "mixed":
                output_pages = extracted.split("\f")
                self.assertIn("digital blue document", normalize(output_pages[0]))
                self.assertIn("scanned orange document", normalize(output_pages[1]))
        return result

    def test_digital_pdf_preserves_original_text(self):
        self.assert_result("digital")

    def test_image_only_pdf_is_recognized(self):
        self.assert_result("scanned")

    def test_mixed_multipage_pdf_keeps_both_kinds_of_text(self):
        self.assert_result("mixed")

    def test_transparent_png_is_recognized(self):
        from PIL import Image

        entry = next(e for e in CORPUS if e["id"] == "alpha")
        with Image.open(io.BytesIO(content(entry))) as image:
            self.assertEqual(image.mode, "RGBA")
            self.assertEqual(image.getpixel((0, 0))[3], 0)
        self.assert_result("alpha")

    def test_jpeg_is_recognized(self):
        self.assert_result("jpeg")

    def test_portuguese_words_are_recognized(self):
        self.assert_result("portuguese")

    def test_portuguese_accents_are_preserved(self):
        entry = next(e for e in CORPUS if e["id"] == "portuguese")
        result = engine.processar(content(entry), entry["mime"], entry["language"])
        for word in entry["expected_accents"]:
            self.assertIn(normalize(word), normalize(result.text))

    def test_blank_valid_pdf_can_have_empty_text(self):
        self.assert_result("blank")


class RealHTTPFailureTests(OCRHTTPTestCase):
    @classmethod
    def setUpClass(cls):
        require_real_tools()
        super().setUpClass()

    def setUp(self):
        super().setUp()
        selected = patch.object(engine, "ENGINE", "tesseract")
        selected.start()
        self.addCleanup(selected.stop)

    def test_corrupt_document_and_unavailable_language_are_accepted_then_fail(self):
        for data, language, reason, code in (
            (b"invalid pdf", "eng", "input_invalid", "INPUT_INVALID"),
            (
                content(CORPUS[0]),
                "test02_missing_language",
                "language_unavailable",
                "LANGUAGE_UNAVAILABLE",
            ),
        ):
            with self.subTest(reason=reason):
                status, _, body = self.post_job(
                    key=reason, payload=data, options_override={"language": language}
                )
                self.assertEqual(status, 202)
                accepted = json.loads(body)
                result = self.esperar_terminal(accepted["operation_id"])
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error_code"], reason)
                self.assertEqual(result["error"]["code"], code)
                self.assertIs(result["error"]["retryable"], False)
                self.assertEqual(result["error"]["request_id"], accepted["request_id"])
                self.assertEqual(result["error"]["correlation_id"], "corr-1")
                self.assertEqual(result["artifacts"], [])
                self.assertNotIn("pdf", self.httpd.runtime.jobs[accepted["operation_id"]])
                status, _, body = self.request(
                    "GET",
                    f"/v1/ocr-jobs/{accepted['operation_id']}/artifacts/archive-pdf",
                    headers={"Authorization": "Bearer test-only-token"},
                )
                self.assertEqual(status, 404)
                self.assertEqual(json.loads(body)["code"], "NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
