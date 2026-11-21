"""Fixture provenance and input hashes, independent of PDF/image/OCR libraries."""

import hashlib
import unittest

from ocr_corpus import CORPUS, content, normalize


class CorpusTests(unittest.TestCase):
    def test_digital_pdf_keeps_the_audited_binary_hash(self):
        entry = next(e for e in CORPUS if e["id"] == "digital")
        expected = "00a6266541316279d87ab78dadf2a6b319ad8591a4247dbdf835748737860178"
        self.assertEqual(entry["input_sha256"], expected)
        self.assertEqual(hashlib.sha256(content(entry)).hexdigest(), expected)

    def test_manifest_describes_the_seven_versioned_inputs(self):
        self.assertEqual(
            {e["id"] for e in CORPUS},
            {"digital", "scanned", "mixed", "alpha", "jpeg", "portuguese", "blank"},
        )
        self.assertEqual(len(CORPUS), 7)
        for entry in CORPUS:
            with self.subTest(fixture=entry["id"]):
                payload = content(entry)
                self.assertEqual(
                    hashlib.sha256(payload).hexdigest(), entry["input_sha256"]
                )
                self.assertEqual(entry["pages"], len(entry["text_layer_by_page"]))
                self.assertTrue(
                    all(type(layer) is bool for layer in entry["text_layer_by_page"])
                )
                self.assertIn(entry["language"], {"por", "eng"})
                signature = {
                    "application/pdf": b"%PDF-",
                    "image/png": b"\x89PNG\r\n\x1a\n",
                    "image/jpeg": b"\xff\xd8",
                }[entry["mime"]]
                self.assertTrue(payload.startswith(signature))
                self.assertIsInstance(entry["expected_words"], list)
                self.assertIsInstance(entry["expected_accents"], list)

    def test_word_normalization_keeps_accent_assertions_independent(self):
        self.assertEqual(normalize("  AÇÃO\n Café\t", accents=False), "acao cafe")
        self.assertEqual(normalize("  AC\u0327A\u0303O\n CAFÉ\t"), "ação café")


if __name__ == "__main__":
    unittest.main()
