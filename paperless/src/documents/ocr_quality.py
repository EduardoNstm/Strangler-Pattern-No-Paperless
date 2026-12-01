"""Bounded OCR comparison metrics, without retaining document text."""

import unicodedata

from rapidfuzz.distance import Levenshtein

MAX_COMPARISON_CHARACTERS = 50_000


def compare_text_quality(reference, candidate):
    # Normalize Unicode composition and layout whitespace; retain case and
    # accents so recognition mistakes are not hidden by normalization.
    reference = " ".join(unicodedata.normalize("NFC", reference).split())
    candidate = " ".join(unicodedata.normalize("NFC", candidate).split())
    reference_length, candidate_length = len(reference), len(candidate)
    truncated = max(reference_length, candidate_length) > MAX_COMPARISON_CHARACTERS
    reference = reference[:MAX_COMPARISON_CHARACTERS]
    candidate = candidate[:MAX_COMPARISON_CHARACTERS]
    reference_words, candidate_words = reference.split(), candidate.split()

    def error_rate(original, recognized):
        if original:
            return Levenshtein.distance(original, recognized) / len(original)
        return None if recognized else 0.0

    cer = error_rate(reference, candidate)
    wer = error_rate(reference_words, candidate_words)
    return {
        "cer": cer,
        "wer": wer,
        "reference_characters": reference_length,
        "candidate_characters": candidate_length,
        "comparison_truncated": int(truncated),
    }


def quality_category(metrics):
    # A matching prefix of an oversized document cannot certify its full text.
    if metrics["comparison_truncated"]:
        return "IncompleteComparison"
    if metrics["cer"] is None:
        return "NoReference"
    return "ok" if metrics["cer"] <= 0.02 else "QualityBelowThreshold"
