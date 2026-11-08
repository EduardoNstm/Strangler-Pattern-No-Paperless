#!/usr/bin/env python3
"""Suíte de testes automatizados para validação da PoC do Laboratório 6 (Tarefas 1 e 2)."""

from __future__ import annotations

import math
import unittest

from dataset.generate_dataset import EMBEDDING_DIM, embed_text, generate_documents
from poc_elasticsearch import execute_elasticsearch_poc
from poc_pgvector import execute_pgvector_poc


class TestLab6SearchPoC(unittest.TestCase):
    def test_dataset_has_75_documents_within_50_to_100_range(self) -> None:
        docs = generate_documents()
        self.assertEqual(len(docs), 75)
        self.assertTrue(50 <= len(docs) <= 100)
        for doc in docs:
            self.assertEqual(len(doc["embedding"]), EMBEDDING_DIM)
            norm = math.sqrt(sum(x * x for x in doc["embedding"]))
            self.assertAlmostEqual(norm, 1.0, places=3)

    def test_pgvector_poc_indexing_and_queries(self) -> None:
        report = execute_pgvector_poc()
        self.assertEqual(report["summary"]["documents_indexed"], 75)
        for q in report["full_text_search"]:
            self.assertGreater(q["hits_count"], 0)
            self.assertTrue(q["top1_expected_category_match"])
        for q in report["filtered_search"]:
            self.assertGreater(q["hits_count"], 0)
        for q in report["semantic_vector_search"]:
            self.assertEqual(q["top3_category_precision"], 1.0)
            self.assertEqual(q["strict_lexical_and_hits"], 0)

    def test_elasticsearch_poc_indexing_and_queries(self) -> None:
        report = execute_elasticsearch_poc()
        self.assertEqual(report["summary"]["documents_indexed"], 75)
        for q in report["full_text_search"]:
            self.assertGreater(q["hits_count"], 0)
            self.assertTrue(q["top1_expected_category_match"])
        for q in report["filtered_search"]:
            self.assertGreater(q["hits_count"], 0)
        for q in report["semantic_vector_search"]:
            self.assertEqual(q["top3_category_precision"], 1.0)
            self.assertEqual(q["strict_lexical_and_hits"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
