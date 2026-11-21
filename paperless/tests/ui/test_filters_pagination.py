"""Validate displayed identities/order across complete pages, not just controls."""

# ruff: noqa: INP001
import re

import pytest
from playwright.sync_api import expect
from ui import document_response
from ui import expect_documents
from ui import filter_by
from ui import search
from ui import table


@pytest.mark.parametrize(
    ("control", "value", "divisor"),
    [
        ("Tags", "test03corpus tag", 2),
        ("Correspondent", "test03corpus correspondent", 2),
        ("Document type", "test03corpus type", 3),
    ],
)
def test_filter_apply_remove(page, corpus, control, value, divisor):
    table(page)
    search(page, "test03corpus")
    filter_by(page, control, value)
    response = page.request.get(
        "/api/documents/",
        params={
            "query": "test03corpus",
            "page_size": 100,
            {
                "Tags": "tags__id__all",
                "Correspondent": "correspondent__id",
                "Document type": "document_type__id",
            }[control]: corpus[
                {
                    "Tags": "tag",
                    "Correspondent": "correspondent",
                    "Document type": "document_type",
                }[control]
            ],
        },
    )
    assert response.status == 200
    assert response.json()["count"] == len(
        [doc for i, doc in enumerate(corpus["documents"]) if i % divisor == 0],
    )
    visible = page.locator(
        'pngx-document-list a[title="Edit document"]',
    ).all_text_contents()
    assert visible and all(int(title[-2:]) % divisor == 0 for title in visible)
    expect(page.locator("pngx-document-list")).to_contain_text(
        f"{response.json()['count']} documents",
    )
    with page.expect_response(document_response) as pending:
        page.locator("pngx-filter-editor").get_by_role(
            "button", name="Reset filters", exact=True,
        ).click()
    assert pending.value.status == 200 and pending.value.json()["count"] == 35


def test_combined_filters_and_created_date(page, corpus):
    table(page)
    search(page, "test03corpus")
    filter_by(page, "Tags", "test03corpus tag")
    filter_by(page, "Document type", "test03corpus type")
    dates = page.locator("pngx-filter-editor pngx-dates-dropdown")
    dates.get_by_role("button", name="Dates", exact=True).click()
    # Locate date inputs through their existing adjacent semantic picker button.
    date_from = dates.get_by_role(
        "button",
        name="Open created from date picker",
    ).locator("..")
    date_to = dates.get_by_role("button", name="Open created to date picker").locator(
        "..",
    )
    with page.expect_response(document_response):
        date_from.locator("input").fill("2026-01-01")
        date_from.locator("input").press("Tab")
    with page.expect_response(document_response) as pending:
        date_to.locator("input").fill("2026-01-15")
        date_to.locator("input").press("Tab")
    payload = pending.value.json()
    assert pending.value.status == 200
    expected = [
        doc
        for i, doc in enumerate(corpus["documents"])
        if i % 6 == 0 and doc["created"] <= "2026-01-15"
    ]
    assert payload["count"] == len(expected)
    assert {doc["id"] for doc in payload["results"]} == {doc["id"] for doc in expected}
    assert corpus["private_id"] not in {doc["id"] for doc in payload["results"]}


@pytest.mark.parametrize(
    ("field", "descending"),
    [("Title", False), ("Created", False), ("Created", True), ("Search score", True)],
)
def test_global_sort_across_pages(page, corpus, field, descending):
    table(page)
    if field == "Search score":
        editor = page.locator("pngx-filter-editor")
        editor.get_by_role("button", name="Title & content", exact=True).click()
        editor.get_by_role("button", name="Advanced search", exact=True).click()
    search(page, "test03corpus")
    page.get_by_role("button", name="Sort", exact=True).click()
    with page.expect_response(document_response):
        page.locator('[aria-labelledby="dropdownBasic1"]').get_by_role(
            "button",
            name=field,
            exact=True,
        ).click()
    page.get_by_role("button", name="Sort", exact=True).click()
    reverse = "True" if descending else "False"
    if not page.locator("#listSortReverse" + reverse).is_checked():
        with page.expect_response(document_response):
            page.locator('label[for="listSortReverse' + reverse + '"]').click()
    page.locator('pngx-filter-editor input[role="combobox"].form-control-sm').click()
    actual = []
    navigation = page.get_by_role("navigation", name="Default pagination").first
    while True:
        titles = page.locator(
            'pngx-document-list a[title="Edit document"]',
        ).all_text_contents()
        actual.extend(titles)
        next_page = navigation.get_by_role("link", name="Next", exact=True)
        if next_page.get_attribute("aria-disabled") == "true":
            break
        with page.expect_response(document_response):
            next_page.click()
    assert len(actual) == 33 and len(set(actual)) == 33
    if field == "Search score":
        response = page.request.get(
            "/api/documents/",
            params={"query": "test03corpus", "ordering": "-score", "page_size": 100},
        )
        assert response.status == 200
        expected = response.json()["results"]
        assert actual == [doc["title"] for doc in expected]
        scores = [doc["__search_hit__"]["score"] for doc in expected]
        assert scores == sorted(scores, reverse=True)
        return
    key = "title" if field == "Title" else "created"
    by_title = {doc["title"]: doc[key] for doc in corpus["documents"]}
    values = [by_title[title] for title in actual]
    assert values == sorted(values, reverse=descending)


def test_pagination_next_previous_last_and_filter_preserved(page, corpus):
    table(page)
    payload = search(page, "test03corpus")
    assert payload["count"] == 33 and len(payload["results"]) == 10
    expect_documents(page, payload["results"])
    navigation = page.get_by_role("navigation", name="Default pagination").first
    with page.expect_response(document_response) as pending:
        navigation.get_by_role("link", name="Next", exact=True).click()
    second = pending.value.json()
    assert pending.value.status == 200
    assert "test03corpus" in pending.value.url
    assert not (
        {doc["id"] for doc in payload["results"]}
        & {doc["id"] for doc in second["results"]}
    )
    expect_documents(page, second["results"])
    with page.expect_response(document_response) as pending:
        navigation.get_by_role("link", name="Previous", exact=True).click()
    expect_documents(page, pending.value.json()["results"])
    with page.expect_response(document_response) as pending:
        navigation.get_by_role("link", name=re.compile(r"^4$")).click()
    assert len(pending.value.json()["results"]) == 3
    expect_documents(page, pending.value.json()["results"])
    expect(page.locator("pngx-document-list")).to_contain_text("33 documents")
