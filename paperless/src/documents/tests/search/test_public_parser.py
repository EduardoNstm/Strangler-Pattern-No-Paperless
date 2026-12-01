"""The existing public AST, before analysis or backend emission."""

from datetime import UTC
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
import whoosh_compat as wc

from documents.search._errors import InvalidDateQuery
from documents.search._errors import InvalidNumberQuery
from documents.search._errors import MultipleSearchQueryErrors
from documents.search._errors import SearchQueryError
from documents.search._parser import DEFAULT_SEARCH_FIELDS
from documents.search._parser import parse_public_query
from documents.search._registry import get_field_registry


def term(text):
    return wc.ast.Term(field=wc.FieldRef("content"), text=text)


A, B, C = term("alpha"), term("beta"), term("gamma")


@pytest.mark.parametrize(
    "query,expected",
    [
        ("alpha OR beta AND gamma", wc.ast.Or((A, wc.ast.And((B, C))))),
        ("(alpha OR beta) AND gamma", wc.ast.And((wc.ast.Or((A, B)), C))),
        ("NOT alpha AND beta", wc.ast.And((wc.ast.Not(A), B))),
        ("alpha beta OR gamma", wc.ast.And((A, wc.ast.Or((B, C))))),
        ("alpha OR beta ANDNOT gamma", wc.ast.AndNot(wc.ast.Or((A, B)), C)),
        ("alpha ANDNOT beta OR gamma", wc.ast.AndNot(A, wc.ast.Or((B, C)))),
        ("alpha ANDMAYBE beta AND gamma", wc.ast.AndMaybe(A, wc.ast.And((B, C)))),
        ("alpha OR beta REQUIRE gamma", wc.ast.Require(wc.ast.Or((A, B)), C)),
        ("alpha ANDNOT beta ANDNOT gamma", wc.ast.AndNot(wc.ast.AndNot(A, B), C)),
    ],
)
def test_operator_precedence_and_associativity(query, expected):
    assert parse_public_query(f"content:({query})", UTC) == expected


@pytest.mark.parametrize(
    "query,expected",
    [
        ("type:Invoice", wc.ast.Term(wc.FieldRef("document_type"), "Invoice")),
        ("path:Archive", wc.ast.Term(wc.FieldRef("storage_path"), "Archive")),
        ("notes:urgent", wc.ast.Term(wc.FieldRef("notes", "note"), "urgent")),
        ("notes.user:alice", wc.ast.Term(wc.FieldRef("notes", "user"), "alice")),
        (
            "custom_fields:paid",
            wc.ast.Term(wc.FieldRef("custom_fields", "value"), "paid"),
        ),
        (
            "custom_fields.name:Status",
            wc.ast.Term(wc.FieldRef("custom_fields", "name"), "Status"),
        ),
        ("barcodes:ABC", wc.ast.Term(wc.FieldRef("barcodes", "value"), "ABC")),
        ("barcodes.format:QR", wc.ast.Term(wc.FieldRef("barcodes", "format"), "QR")),
        ("title:bank*", wc.ast.Prefix(wc.FieldRef("title"), "bank")),
        ("title:b?nk*", wc.ast.Wildcard(wc.FieldRef("title"), "b?nk*")),
        ("title:*", wc.ast.Every(wc.FieldRef("title"))),
        ("title:bank~2", wc.ast.Term(wc.FieldRef("title"), "bank~2")),
        (
            'title:"bank payment"~3',
            wc.ast.Phrase(wc.FieldRef("title"), "bank payment", slop=3),
        ),
        (
            'content:"payment notes: none"',
            wc.ast.Phrase(wc.FieldRef("content"), "payment notes: none"),
        ),
        ("content:bank^2.5", wc.ast.Boosted(term("bank"), 2.5)),
        (
            "tag:bank,paid",
            wc.ast.And(
                (
                    wc.ast.Term(wc.FieldRef("tag"), "bank"),
                    wc.ast.Term(wc.FieldRef("tag"), "paid"),
                ),
            ),
        ),
        ("tag:'bank,paid'", wc.ast.Term(wc.FieldRef("tag"), "bank,paid")),
        (
            "asn:[10 TO 20}",
            wc.ast.NumericRange(
                wc.FieldRef("asn"),
                10,
                20,
                incl_lo=True,
                incl_hi=False,
            ),
        ),
        ("", wc.ast.Nothing()),
    ],
)
def test_fields_phrases_patterns_and_ranges_keep_the_existing_ast(query, expected):
    assert parse_public_query(query, UTC) == expected


def test_unfielded_terms_expand_only_to_the_existing_defaults():
    parsed = parse_public_query("invoice", UTC)
    assert parsed == wc.ast.Or(
        (
            wc.ast.Boosted(wc.ast.Term(wc.FieldRef("title"), "invoice"), 2.0),
            *(
                wc.ast.Term(wc.FieldRef(field), "invoice")
                for field in DEFAULT_SEARCH_FIELDS[1:]
            ),
        ),
    )


@pytest.mark.parametrize("field", ["created", "modified", "added"])
def test_date_ranges_preserve_timezone_and_exclusive_upper_boundary(field):
    parsed = parse_public_query(f"{field}:2026-11-17", ZoneInfo("America/Fortaleza"))
    hour = 0 if field == "created" else 3
    assert parsed == wc.ast.DateRange(
        wc.FieldRef(field),
        datetime(2026, 11, 17, hour, tzinfo=UTC),
        datetime(2026, 11, 18, hour, tzinfo=UTC),
        incl_lo=True,
        incl_hi=False,
    )


@pytest.mark.parametrize(
    "query,error",
    [
        ("created:2026-02-30", InvalidDateQuery),
        ("created:[2020 to 2021", InvalidDateQuery),
        ("asn:banana", InvalidNumberQuery),
        ("page_count:-1", InvalidNumberQuery),
        ("asn:12*", SearchQueryError),
        ("notes.note:pay*", SearchQueryError),
        ("(" * 200 + "invoice" + ")" * 200, SearchQueryError),
    ],
)
def test_invalid_input_keeps_diagnostics_instead_of_becoming_text(query, error):
    with pytest.raises(error):
        parse_public_query(query, UTC)


def test_all_invalid_fields_are_reported_together():
    with pytest.raises(MultipleSearchQueryErrors) as raised:
        parse_public_query("created:invalid AND page_count:invalid", UTC)
    assert {error.field for error in raised.value.errors} == {"created", "page_count"}


@pytest.mark.parametrize("language", [None, "en", "pt"])
def test_parse_registry_keeps_the_ast_of_the_language_specific_registry(language):
    query = 'type:invoice AND ("Café 東京" OR tag:paid,pending) NOT asn:[1 TO 3]'
    reference = wc.parse(
        query,
        registry=get_field_registry(language),
        default_fields=DEFAULT_SEARCH_FIELDS,
        field_boosts={"title": 2.0},
        tz=UTC,
    )
    assert not reference.diagnostics
    assert parse_public_query(query, UTC) == reference.ast


def test_parser_never_opens_an_index_or_emits_a_backend_query(paperless_dirs):
    with (
        mock.patch("tantivy.Index", side_effect=AssertionError("index opened")),
        mock.patch(
            "documents.search._query.tantivy_emit",
            side_effect=AssertionError("query emitted"),
        ),
        mock.patch(
            "documents.search.get_backend",
            side_effect=AssertionError("backend requested"),
        ),
    ):
        assert isinstance(
            parse_public_query('title:"bank payment" AND NOT asn:[10 TO 20]', UTC),
            wc.ast.And,
        )
    assert not list(paperless_dirs.index_dir.iterdir())
