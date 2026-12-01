"""Adapt native, HTML-encoded passages into bounded plain text and code-point spans."""

import logging
import re
from dataclasses import dataclass
from html import unescape
from typing import Any, Literal

from search_service.contracts import Highlight, HighlightSpan

logger = logging.getLogger(__name__)

PRE_TAG = "<search-hit>"
POST_TAG = "</search-hit>"
MARKERS = re.compile(f"({re.escape(PRE_TAG)}|{re.escape(POST_TAG)})")
# The current mapping has neither postings offsets nor term vectors. Bound native reanalysis
# below the default index.highlight.max_analyzed_offset (1,000,000 UTF-16 code units).
MAX_ANALYZER_OFFSET = 500_000
MAX_RAW_FRAGMENT_CHARACTERS = 64_000
MAX_PRESENTATION_BYTES = 512 * 1024


@dataclass(frozen=True)
class HighlightOptions:
    fragment_size: int = 240
    max_fragments: int = 3


DEFAULT_HIGHLIGHT_OPTIONS = HighlightOptions()


def build_highlight_query(text_query: dict[str, Any], options: HighlightOptions) -> dict[str, Any]:
    return {
        "type": "unified",
        "encoder": "html",
        "pre_tags": [PRE_TAG],
        "post_tags": [POST_TAG],
        "highlight_query": text_query,
        "require_field_match": True,
        "fragment_size": options.fragment_size,
        "number_of_fragments": options.max_fragments,
        "no_match_size": 0,
        "order": "score",
        "max_analyzer_offset": MAX_ANALYZER_OFFSET,
        "fields": {"content": {}, "title": {"number_of_fragments": 1}},
    }


def convert_fragment(
    field: Literal["content", "title"], raw: str, options: HighlightOptions
) -> Highlight | None:
    if len(raw) > MAX_RAW_FRAGMENT_CHARACTERS:
        raise ValueError("oversized_fragment")
    pieces: list[str] = []
    offsets: list[tuple[int, int]] = []
    position = 0
    start: int | None = None
    for part in MARKERS.split(raw):
        if part == PRE_TAG:
            if start is not None:
                raise ValueError("nested_marker")
            start = position
        elif part == POST_TAG:
            if start is None or position == start:
                raise ValueError("unmatched_marker")
            offsets.append((start, position))
            start = None
        else:
            # Only our markers may be raw markup. The engine must encode document text first.
            if "<" in part or ">" in part:
                raise ValueError("unencoded_markup")
            decoded = unescape(part)
            pieces.append(decoded)
            position += len(decoded)
    if start is not None:
        raise ValueError("unclosed_marker")
    if not offsets:
        return None
    text = "".join(pieces)
    # Reject lone surrogates before they can break HTTP JSON/UTF-8 serialization.
    text.encode("utf-8")
    eligible = next(((a, b) for a, b in offsets if b - a <= options.fragment_size), None)
    if eligible is None:
        return None
    # Native fragment_size is approximate. Keep a complete native match inside the hard cap.
    a, b = eligible
    left = max(
        0, min(a - (options.fragment_size - (b - a)) // 2, len(text) - options.fragment_size)
    )
    right = left + options.fragment_size
    return Highlight(
        field=field,
        fragment=text[left:right],
        spans=[
            HighlightSpan(start=a - left, end=b - left)
            for a, b in offsets
            if left <= a < b <= right
        ],
    )


def convert_highlights(raw: object, options: HighlightOptions) -> list[Highlight]:
    if raw is None:
        return []
    if not isinstance(raw, dict):
        logger.warning("Discarded invalid search highlights: invalid_container")
        return []
    highlights: list[Highlight] = []
    # Prioritize OCR, then use a native title match if space remains. No source-text fallback.
    for field in ("content", "title"):
        fragments = raw.get(field, [])
        if not isinstance(fragments, list):
            logger.warning("Discarded invalid search highlights: invalid_field")
            continue
        for fragment in fragments[: options.max_fragments]:
            if len(highlights) == options.max_fragments:
                return highlights
            if not isinstance(fragment, str):
                logger.warning("Discarded invalid search highlights: invalid_fragment")
                continue
            try:
                converted = convert_fragment(field, fragment, options)
            except ValueError:
                # Do not log the fragment, query, field value, exception or document source.
                logger.warning("Discarded invalid search highlights: invalid_fragment")
                continue
            if converted is not None and converted not in highlights:
                highlights.append(converted)
    return highlights
