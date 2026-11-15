from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from migrate_activity2 import load_source


class TestActivity2MigrationInput(unittest.TestCase):
    def test_loads_and_orders_source_documents_with_fingerprint(self) -> None:
        source = Path(__file__).resolve().parents[1] / "dataset" / "documents_75.json"
        docs, fingerprint = load_source(source)
        self.assertEqual(len(docs), 75)
        self.assertEqual([doc["id"] for doc in docs], sorted(doc["id"] for doc in docs))
        self.assertEqual(len(fingerprint), 64)

    def test_rejects_duplicate_ids(self) -> None:
        doc = {"id": 1, "embedding": [0.0] * 64, "title": "x", "content": "x",
               "correspondent": "x", "document_type": "x", "checksum": "x", "modified": "2026-01-01"}
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "duplicate.json"
            source.write_text(json.dumps([doc, doc]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicado"):
                load_source(source)

    def test_rejects_wrong_embedding_dimensions(self) -> None:
        doc = {"id": 1, "embedding": [0.0], "title": "x", "content": "x",
               "correspondent": "x", "document_type": "x", "checksum": "x", "modified": "2026-01-01"}
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "bad-vector.json"
            source.write_text(json.dumps([doc]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "64 dimensões"):
                load_source(source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
