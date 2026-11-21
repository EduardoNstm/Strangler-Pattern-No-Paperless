"""Parse the public grammar without opening an index or emitting a query.

The result is whoosh-compat's existing, normalized, unanalyzed AST. It is an
internal representation, not an approved SEARCH HTTP contract. In particular,
analysis, CJK/fuzzy expansion and backend capability checks happen later.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from typing import Final

import whoosh_compat as wc
from whoosh_compat.errors import Diagnostic
from whoosh_compat.errors import DiagnosticKind

from documents.search._errors import InvalidDateQuery
from documents.search._errors import InvalidNumberQuery
from documents.search._errors import MultipleSearchQueryErrors
from documents.search._errors import SearchQueryError
from documents.search._fields import PUBLIC_FIELDS

if TYPE_CHECKING:
    from datetime import tzinfo

logger = logging.getLogger("paperless.search")

DEFAULT_SEARCH_FIELDS: Final[tuple[str, ...]] = (
    "title",
    "content",
    "correspondent",
    "document_type",
    "tag",
)
_FIELD_BOOSTS: Final = {"title": 2.0}
# Parsing needs field kinds, aliases and subpaths, but no text analyzers. The
# emitter uses the language-specific registry after this stage has completed.
_PARSE_REGISTRY = wc.FieldRegistry(PUBLIC_FIELDS)


def parse_public_query(raw_query: str, tz: tzinfo) -> wc.ast.Node:
    """Reuse the legacy grammar and diagnostics, leaving all text unanalyzed.

    Callers retain their existing input length limits. A clean parse does not
    imply executability: text ranges and JSON existence queries, for example,
    can still be rejected by an emitter. Do not turn those failures into a
    plain-text or fuzzy search.
    """
    result = wc.parse(
        raw_query,
        registry=_PARSE_REGISTRY,
        default_fields=DEFAULT_SEARCH_FIELDS,
        field_boosts=_FIELD_BOOSTS,
        tz=tz,
    )
    if result.diagnostics:
        raise _diagnostics_to_error(result.diagnostics)
    return result.ast


_PATTERN_ON_KINDS: Final = frozenset(
    {
        DiagnosticKind.PATTERN_ON_NUMERIC,
        DiagnosticKind.PATTERN_ON_BOOLEAN_EXISTS,
        DiagnosticKind.PATTERN_ON_SUBPATH,
    },
)


def _diagnostics_to_error(diagnostics: tuple[Diagnostic, ...]) -> SearchQueryError:
    errors = [_single_diagnostic_to_error(d) for d in diagnostics]
    return errors[0] if len(errors) == 1 else MultipleSearchQueryErrors(errors)


def _single_diagnostic_to_error(d: Diagnostic) -> SearchQueryError:
    field_name = str(d.field) if d.field is not None else None
    if d.kind is DiagnosticKind.BAD_DATE:
        return InvalidDateQuery(field_name, d.raw_value)
    if d.kind is DiagnosticKind.BAD_NUMBER:
        return InvalidNumberQuery(field_name, d.raw_value)
    if d.kind is DiagnosticKind.TOO_DEEP:
        return SearchQueryError("The search query is nested too deeply.")
    if d.kind in _PATTERN_ON_KINDS:
        kind_label = f" ({d.field_kind.name.lower()})" if d.field_kind else ""
        return SearchQueryError(
            f"Wildcard patterns are not supported for field "
            f"{field_name!r}{kind_label}.",
        )
    if d.kind is DiagnosticKind.SINGLE_CHAR_BRACKET_RANGE:
        field_label = f" for field {field_name!r}" if field_name else ""
        return SearchQueryError(
            f"{d.raw_value!r} looks like a bracket range{field_label}, but "
            "'[' is not a wildcard character on its own. Combine it with a "
            "wildcard, e.g. a trailing '*', or double-quote the value to "
            "search it as literal text.",
        )
    logger.warning(
        "Unmapped parse diagnostic %s: %s",
        d.kind,
        d.message,
    )  # pragma: no cover
    return SearchQueryError(
        "The search query could not be executed.",
    )  # pragma: no cover
