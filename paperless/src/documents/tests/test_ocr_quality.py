"""Character/word edits and incomplete comparisons must not masquerade as quality."""

import pytest

from documents.ocr_quality import MAX_COMPARISON_CHARACTERS
from documents.ocr_quality import compare_text_quality
from documents.ocr_quality import quality_category


def test_exact_unicode_and_layout_equivalence_preserves_accents():
    metrics = compare_text_quality("Ação\n  pública", "Ac\u0327a\u0303o pública")
    assert metrics["cer"] == metrics["wer"] == 0
    assert quality_category(metrics) == "ok"
    assert compare_text_quality("ação", "acao")["cer"] == 0.5


def test_character_and_word_substitutions_have_distinct_rates():
    metrics = compare_text_quality("cat dog", "cat dig")
    assert metrics["cer"] == pytest.approx(1 / 7)
    assert metrics["wer"] == 0.5
    assert quality_category(metrics) == "QualityBelowThreshold"


def test_insertions_can_exceed_one_and_empty_reference_is_not_a_pass():
    assert compare_text_quality("a", "aaaa")["cer"] == 3
    metrics = compare_text_quality("", "new text")
    assert metrics["cer"] is None and metrics["wer"] is None
    assert quality_category(metrics) == "NoReference"
    assert quality_category(compare_text_quality("", "")) == "ok"


def test_matching_prefix_does_not_certify_a_divergent_document_tail():
    prefix = "a" * MAX_COMPARISON_CHARACTERS
    metrics = compare_text_quality(prefix + "original", prefix + "different")
    assert metrics["cer"] == 0
    assert metrics["comparison_truncated"] == 1
    assert quality_category(metrics) == "IncompleteComparison"
    assert set(metrics) == {
        "cer", "wer", "reference_characters", "candidate_characters",
        "comparison_truncated",
    }
