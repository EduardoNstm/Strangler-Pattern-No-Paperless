"""Translate public grammar nodes into the validated SEARCH wire language."""

import unicodedata
from datetime import UTC

from django.utils import timezone
from whoosh_compat import ast as public

from documents.search._errors import SearchQueryError
from documents.search._parser import parse_public_query
from documents.search.remote.ast import AdvancedQuery
from documents.search.remote.profile import require_public_query_configuration


def public_query_ast(query: str) -> AdvancedQuery:
    require_public_query_configuration()
    tree = parse_public_query(
        unicodedata.normalize("NFC", query),
        timezone.get_current_timezone(),
    )

    def translate(node, depth=1):
        if depth > 8:
            raise SearchQueryError("The search query is nested too deeply.")

        def visit(child):
            return translate(child, depth + 1)

        if isinstance(node, (public.And, public.Or)):
            children = [visit(child) for child in node.children]
            if len(children) == 1:
                return children[0]
            return {
                "op": "AND" if isinstance(node, public.And) else "OR",
                "children": children,
            }
        if isinstance(node, public.Not):
            return {"op": "NOT", "child": visit(node.child)}
        if isinstance(node, public.Boosted):
            return {
                "op": "boost",
                "child": visit(node.child),
                "weight": float(node.boost),
            }
        for kind, op, left, right in (
            (public.AndNot, "ANDNOT", "positive", "negative"),
            (public.AndMaybe, "ANDMAYBE", "required", "optional"),
            (public.Require, "REQUIRE", "scored", "filter_only"),
        ):
            if isinstance(node, kind):
                return {
                    "op": op,
                    "left": visit(getattr(node, left)),
                    "right": visit(getattr(node, right)),
                }
        if isinstance(node, public.Nothing):
            exists = {"op": "exists", "field": "document_id"}
            return {"op": "AND", "children": [exists, {"op": "NOT", "child": exists}]}
        ref = getattr(node, "field", None)
        field = str(ref) if ref is not None else "document_id"
        if isinstance(node, public.Every):
            return {"op": "exists", "field": field}
        if isinstance(node, (public.NumericRange, public.DateRange, public.TermRange)):
            result = {"op": "range", "field": field}
            for value, inclusive, included, excluded in (
                (node.lo, node.incl_lo, "gte", "gt"),
                (node.hi, node.incl_hi, "lte", "lt"),
            ):
                if value is not None:
                    if isinstance(node, public.DateRange):
                        value = (
                            value.date().isoformat()
                            if field == "created"
                            else value.astimezone(UTC).isoformat(
                                timespec="microseconds",
                            )
                        )
                    result[included if inclusive else excluded] = value
            return result
        if isinstance(node, public.Wildcard):
            return {
                "op": "wildcard",
                "field": field,
                "value": node.pattern,
                "syntax": "glob-brackets-v1",
            }
        for kind, op in (
            (public.Term, "term"),
            (public.Phrase, "phrase"),
            (public.Prefix, "prefix"),
            (public.Fuzzy, "fuzzy"),
        ):
            if isinstance(node, kind):
                result = {"op": op, "field": field, "value": node.text}
                if isinstance(node, public.Phrase):
                    # Whoosh slop=1 means adjacent; SEARCH uses Lucene slop=0.
                    result["slop"] = max(0, node.slop - 1)
                if isinstance(node, public.Fuzzy):
                    if node.prefix:
                        raise SearchQueryError(
                            "Fuzzy prefixes cannot be represented by SEARCH.",
                        )
                    result["distance"] = node.distance
                return result
        raise SearchQueryError("The search query could not be executed.")

    # A second, independent validation rejects engine nodes, unknown fields,
    # unsupported operators and unbounded trees before anything goes on the wire.
    return AdvancedQuery.model_validate({"version": 1, "root": translate(tree)})
