"""All success paths reach the real Django API and its configured search engine."""

# ruff: noqa: INP001
import uuid

from playwright.sync_api import expect
from ui import expect_documents
from ui import search
from ui import table


def test_text_search_and_clear(page, corpus):
    table(page)
    payload = search(page, "Test03 record 07")
    assert [doc["id"] for doc in payload["results"]] == [corpus["documents"][7]["id"]]
    expect_documents(page, [corpus["documents"][7]])
    with page.expect_response(
        lambda response: "/api/documents/?" in response.url,
    ) as pending:
        page.get_by_role("button", name="Clear search", exact=True).click()
    assert pending.value.status == 200
    assert pending.value.json()["count"] == 35
    expect(page.locator('pngx-document-list [role="alert"]')).to_have_count(0)


def test_preprocessed_ocr_content_is_indexed(page, corpus):
    table(page)
    payload = search(page, "jabuticabaocr")
    assert payload["count"] == 1
    assert "jabuticabaocr" not in corpus["documents"][0]["title"]
    expect_documents(page, [corpus["documents"][0]])
    assert len({doc["id"] for doc in payload["results"]}) == 1
    page.get_by_role("link", name=corpus["documents"][0]["title"], exact=True).click()
    expect(page.locator("pngx-document-detail")).to_be_visible()


def test_no_results_and_recovery(page):
    table(page)
    search(page, "test03corpus")
    payload = search(page, "test03nonexistentword")
    assert payload["count"] == 0 and payload["results"] == []
    expect(page.locator('pngx-document-list a[title="Edit document"]')).to_have_count(0)
    expect(page.locator("pngx-document-list")).to_contain_text("0 documents")
    expect(page.locator('pngx-document-list [role="alert"]')).to_have_count(0)
    assert search(page, "test03corpus")["count"] == 33


def test_global_search_entities_and_document_link(page, corpus):
    field = page.get_by_role("textbox", name="Search", exact=True)
    field.fill("test03corpus")
    dropdown = page.locator("pngx-global-search [ngbDropdownMenu]")
    expect(dropdown).to_be_visible()
    for name in ("Documents", "Tags", "Correspondents", "Document types"):
        expect(dropdown).to_contain_text(name)
    expect(dropdown).to_contain_text("test03corpus tag")
    field.fill("Test03 record 07")
    result = dropdown.locator("[ngbDropdownItem]").filter(has_text="Test03 record 07")
    expect(result).to_be_visible()
    result.click()
    expect(page.locator("pngx-document-detail")).to_be_visible()
    assert str(corpus["documents"][7]["id"]) in page.url


def test_large_card_highlights_unicode_and_sanitization(page):
    page.locator('label[for="displayModeLarge"]').click()
    page.locator("pngx-filter-editor").get_by_role(
        "button", name="Title & content", exact=True,
    ).click()
    page.locator("pngx-filter-editor").get_by_role(
        "button", name="Advanced search", exact=True,
    ).click()
    payload = search(page, "jabuticabaocr")
    assert payload["count"] == 1
    card = page.locator("pngx-document-card-large")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("jabuticabaocr")
    # This UI uses __search_hit__.highlights, not a separate snippet field.
    highlight = card.locator("b").filter(has_text="jabuticabaocr")
    expect(highlight).to_contain_text("jabuticabaocr")
    assert page.evaluate("window.test03xss") is None
    assert card.locator("script, [onerror], [onclick]").count() == 0
    assert card.evaluate("el => el.scrollWidth <= el.clientWidth + 2")
    search(page, "ação")
    expect(card).to_contain_text("ação")
    expect(card).to_contain_text("café")
    search(page, "test03xss")
    expect(card).to_contain_text("test03xss")
    assert page.evaluate("window.test03xss") is None
    assert card.locator("script, [onerror], [onclick]").count() == 0


def test_backend_mode_uses_real_engine_and_shadow_official_response(
    page, corpus, runtime,
):
    request_id = str(uuid.uuid4())
    page.set_extra_http_headers({"X-Request-ID": request_id})
    table(page)
    assert search(page, "test03corpus")["count"] == 33
    if corpus["mode"] != "legacy":
        runtime("observed", request_id=request_id)
    if corpus["mode"] == "shadow":
        runtime("fault", mode="unavailable")
        try:
            assert search(page, "Test03 record 07")["count"] == 1
        finally:
            runtime("fault", mode="healthy")
