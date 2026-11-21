"""Whitelist compiler and literal substring queries; never interpret caller DSL."""

import re
from datetime import datetime
from typing import Any

from opensearchpy import AsyncOpenSearch

from search_service.advanced import (
    And,
    Binary,
    Boost,
    Exists,
    Fuzzy,
    Node,
    Not,
    Or,
    Phrase,
    Prefix,
    Range,
    Term,
    Wildcard,
    glob_parts,
)
from search_service.contracts import SearchRequest
from search_service.dates import timestamp_microseconds
from search_service.errors import InvalidSearchQuery
from search_service.text import cjk_runs, contains_cjk, nfc, public_words_text, simple_chunks

PUBLIC_FIELD_PATHS = {
    name: f"public_search.{name}"
    for name in (
        "title",
        "content",
        "correspondent",
        "document_type",
        "storage_path",
        "original_filename",
        "tag",
        "checksum",
        "asn",
        "page_count",
        "num_notes",
        "created",
        "modified",
        "added",
        "notes.note",
        "notes.user",
        "custom_fields.name",
        "custom_fields.value",
        "barcodes.value",
        "barcodes.format",
    )
}
PUBLIC_FIELD_PATHS.update(
    {
        name: name
        for name in (
            "document_id",
            "correspondent_id",
            "document_type_id",
            "tag_ids",
            "owner_id",
        )
    }
)
PUBLIC_FIELD_PATHS["storage_path_id"] = "public_metadata.storage_path_id"


def any_of(queries: list[dict[str, Any]]) -> dict[str, Any]:
    if not queries:
        return {"match_none": {}}
    return {"bool": {"should": queries, "minimum_should_match": 1}}


def regex_literal(value: str) -> str:
    # Lucene regexp reserved characters, including optional operators even with flags=NONE.
    return "".join("\\" + c if c in '.?+*|{}[]()"\\#@&<>~' else c for c in value)


async def normalize_literals(client: AsyncOpenSearch, values: list[str]) -> dict[str, str]:
    if not values:
        return {}
    values = list(dict.fromkeys(values))
    response = await client.indices.analyze(
        body={
            "tokenizer": "keyword",
            "filter": ["lowercase", "asciifolding"],
            "text": [nfc(value) for value in values],
        },
    )
    tokens = response.get("tokens", [])
    if len(tokens) != len(values) or any(not isinstance(t.get("token"), str) for t in tokens):
        raise InvalidSearchQuery("The query literals could not be normalized.")
    return dict(zip(values, (t["token"] for t in tokens), strict=True))


def compile_ast(
    node: Node, normalized: dict[str, str], stems: dict[str, str] | None = None
) -> dict[str, Any]:
    stems = stems or {}
    if isinstance(node, (And, Or)):
        children = [compile_ast(child, normalized, stems) for child in node.children]
        return {"bool": {"must": children}} if isinstance(node, And) else any_of(children)
    if isinstance(node, Not):
        return {"bool": {"must_not": [compile_ast(node.child, normalized, stems)]}}
    if isinstance(node, Boost):
        return {
            "function_score": {
                "query": compile_ast(node.child, normalized, stems),
                "functions": [{"weight": node.weight}],
                "boost_mode": "multiply",
            }
        }
    if isinstance(node, Binary):
        left = compile_ast(node.left, normalized, stems)
        right = compile_ast(node.right, normalized, stems)
        key = {"ANDNOT": "must_not", "ANDMAYBE": "should", "REQUIRE": "filter"}[node.op]
        return {"bool": {"must": [left], key: [right]}}
    field = PUBLIC_FIELD_PATHS[node.field]
    if (
        isinstance(node, (Term, Phrase))
        and isinstance(node.value, str)
        and (
            node.field in {"title", "content", "correspondent", "document_type", "tag"}
            and contains_cjk(node.value)
        )
    ):
        if sum(len(run) - 1 for run in cjk_runs(node.value)) > 64:
            raise InvalidSearchQuery("The CJK query exceeds the 64-bigram budget.")
        original = {
            "match_phrase" if isinstance(node, Phrase) else "match": {
                field: {
                    "query": public_words_text(node.value),
                    **({"slop": node.slop} if isinstance(node, Phrase) else {"operator": "and"}),
                }
            }
        }
        # Whitespace-separated words constrain each other. Multiple CJK runs glued
        # inside a single word are alternatives, as in Paperless's leaf widening.
        words = []
        for word in nfc(node.value).split():
            alternatives: list[dict[str, Any]] = [
                {"match": {field: {"query": public_words_text(word), "operator": "and"}}}
            ]
            for run in cjk_runs(word):
                alternatives.append(
                    {
                        "bool": {
                            "must": [
                                {"term": {f"public_search.cjk_{node.field}": run[i : i + 2]}}
                                for i in range(len(run) - 1)
                            ]
                        }
                    }
                )
            words.append(any_of(alternatives))
        return any_of([original, {"bool": {"must": words}}])
    if isinstance(node, Exists):
        return {"exists": {"field": field}}
    if isinstance(node, Range):
        return {
            "range": {
                field: {
                    key: (
                        timestamp_microseconds(datetime.fromisoformat(str(value)))
                        if node.field in {"modified", "added"}
                        else value
                    )
                    for key, value in node.model_dump().items()
                    if key in {"gt", "gte", "lt", "lte"} and value is not None
                }
            }
        }
    if isinstance(node, Term):
        if node.field in {"checksum", "created", "modified", "added"} or isinstance(
            node.value, int
        ):
            value = node.value
            if node.field in {"modified", "added"}:
                value = timestamp_microseconds(datetime.fromisoformat(str(value)))
            return {"term": {field: value}}
        assert isinstance(node.value, str)
        return {
            "match": {
                field: {
                    "query": public_words_text(node.value),
                    "operator": "and",
                    "zero_terms_query": "none",
                }
            }
        }
    if isinstance(node, Phrase):
        return {
            "match_phrase": {field: {"query": public_words_text(node.value), "slop": node.slop}}
        }
    if isinstance(node, Wildcard):
        from itertools import product

        parts = (
            glob_parts(node.value)
            if node.syntax == "glob-brackets-v1"
            else [
                ("operator" if part in {"*", "?"} else "literal", part)
                for part in re.split(r"([*?])", node.value)
                if part
            ]
        )
        options = []
        for kind, part in parts:
            if kind == "operator":
                options.append([".*" if part == "*" else "."])
            elif kind == "class":
                options.append(["[" + part + "]"])
            else:
                values = [normalized[part]]
                if node.field != "checksum":
                    values.append(stems.get(part, normalized[part]))
                options.append([regex_literal(v) for v in dict.fromkeys(values)])
        expansions = 1
        for forms in options:
            expansions *= len(forms)
        if expansions > 16:
            raise InvalidSearchQuery("Wildcard stemming expansion exceeds the 16-branch budget.")
        if node.syntax == "glob-brackets-v1" or expansions > 1:
            patterns = ["".join(p) for p in product(*options)]
            return any_of(
                [
                    {
                        "regexp": {
                            field: {
                                "value": p,
                                "flags": "NONE",
                                "max_determinized_states": 10000,
                                "rewrite": "constant_score",
                            }
                        }
                    }
                    for p in patterns
                ]
            )
        # Folding can turn fullwidth punctuation into ASCII * or ?. Only operators
        # present in the original AST are syntax; folded literal runs stay literals.
        pattern = "".join(
            piece
            if piece in {"*", "?"}
            else "".join("\\" + c if c in "\\*?" else c for c in normalized[piece])
            for piece in re.split(r"([*?])", node.value)
            if piece
        )
        return {"wildcard": {field: {"value": pattern, "rewrite": "constant_score"}}}
    pattern_value = normalized[node.value]
    if isinstance(node, Prefix):
        values = (
            list(dict.fromkeys([pattern_value, stems.get(node.value, pattern_value)]))
            if (node.field != "checksum")
            else [pattern_value]
        )
        queries = [{"prefix": {field: {"value": v, "rewrite": "constant_score"}}} for v in values]
        return queries[0] if len(queries) == 1 else any_of(queries)
    assert isinstance(node, Fuzzy)
    return {
        "fuzzy": {
            field: {
                "value": pattern_value,
                "fuzziness": node.distance,
                "prefix_length": 0,
                "max_expansions": 50,
                "transpositions": False,
                "rewrite": "constant_score",
            }
        }
    }


async def prepare_public_query(
    request: SearchRequest,
    client: AsyncOpenSearch,
    language: str = "none",
) -> dict[str, Any] | None:
    if request.mode == "advanced":
        assert request.ast is not None
        stack = [request.ast.root]
        literals = []
        while stack:
            node = stack.pop()
            if isinstance(node, (And, Or)):
                stack.extend(node.children)
            elif isinstance(node, (Not, Boost)):
                stack.append(node.child)
            elif isinstance(node, Binary):
                stack.extend([node.left, node.right])
            elif isinstance(node, (Prefix, Fuzzy)):
                literals.append(node.value)
            elif isinstance(node, Wildcard):
                literals.extend(part for kind, part in glob_parts(node.value) if kind == "literal")
        normalized = await normalize_literals(client, literals)
        stems = {}
        if language != "none":
            for literal in dict.fromkeys(literals):
                response = await client.indices.analyze(
                    body={
                        "tokenizer": "keyword",
                        "filter": [
                            "lowercase",
                            "asciifolding",
                            {"type": "snowball", "language": language},
                        ],
                        "text": nfc(literal),
                    }
                )
                if response.get("tokens"):
                    stems[literal] = response["tokens"][0]["token"]
        return compile_ast(request.ast.root, normalized, stems)
    if not request.query.strip():
        return None
    chunks = simple_chunks(request.query)
    normalized = await normalize_literals(client, chunks)
    fields = ["public_search.simple_title"]
    if request.mode == "simple":
        fields.append("public_search.simple_content")
    clauses = []
    for token in chunks:
        literal = regex_literal(normalized[token])
        pattern = f".*{literal}.*"
        if len(chunks) > 1 and normalized[token].isdecimal():
            pattern = f"({literal}.*|.*[ -/:-@[-`{{-~]{literal}.*)"
        clauses.append(
            any_of(
                [
                    {
                        "regexp": {
                            field: {
                                "value": pattern,
                                "flags": "NONE",
                                "max_determinized_states": 10000,
                                "rewrite": "constant_score",
                                "boost": 2 if field.endswith("title") else 1,
                            }
                        }
                    }
                    for field in fields
                ]
            )
        )
    alternatives = [{"bool": {"must": clauses}}] if clauses else []
    cjk = await client.indices.analyze(
        body={
            "tokenizer": {"type": "pattern", "group": 0, "pattern": CJK_PATTERN},
            "filter": [{"type": "ngram", "min_gram": 2, "max_gram": 2}, "lowercase"],
            "text": nfc(request.query),
        },
    )
    grams = list(dict.fromkeys(t["token"] for t in cjk.get("tokens", [])))
    if len(grams) > 64:
        raise InvalidSearchQuery("The CJK query exceeds the 64-bigram budget.")
    cjk_field = (
        "public_search.cjk_title" if request.mode == "title" else "public_search.cjk_content"
    )
    alternatives.extend({"term": {cjk_field: gram}} for gram in grams)
    return any_of(alternatives)


CJK_PATTERN = r"[\p{IsHan}\p{IsHiragana}\p{IsKatakana}\p{IsHangul}ーｰ〆ﾞﾟ]+"
