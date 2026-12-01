"""Desktop/mobile essential search, filters, pagination and keyboard behavior."""

# ruff: noqa: INP001
import pytest
from playwright.sync_api import expect
from ui import document_response
from ui import filter_by
from ui import search


@pytest.mark.parametrize(("width", "height"), [(1440, 1000), (390, 844)])
def test_responsive_search_filters_pagination_error(page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    assert search(page, "test03corpus")["count"] == 33
    filter_by(page, "Tags", "test03corpus tag")
    expect(page.locator("pngx-document-list")).to_contain_text("17 documents")
    navigation = page.get_by_role("navigation", name="Default pagination").first
    with page.expect_response(document_response):
        navigation.get_by_role("link", name="Next", exact=True).click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")
    field = page.locator('pngx-filter-editor input[role="combobox"].form-control-sm')
    box = field.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= width + 2
    page.route(
        "**/api/documents/?**",
        lambda route: route.fulfill(status=503, json={"detail": "Search unavailable"}),
    )
    field.fill("test03nonexistentword")
    field.press("Enter")
    alert = page.locator('pngx-document-list [role="alert"]')
    expect(alert).to_be_visible()
    assert alert.evaluate("el => el.scrollWidth <= el.clientWidth + 2")


def test_keyboard_search_focus_and_filter(page):
    field = page.locator('pngx-filter-editor input[role="combobox"].form-control-sm')
    # The application's existing / shortcut focuses global search.
    field.evaluate("el => el.blur()")
    page.keyboard.press("/")
    expect(page.get_by_role("textbox", name="Search", exact=True)).to_be_focused()
    field.focus()
    expect(field).to_be_focused()
    assert field.evaluate(
        "el => { const s=getComputedStyle(el); return s.boxShadow !== 'none' || s.outlineStyle !== 'none'; }",
    )
    field.fill("test03corpus")
    with page.expect_response(document_response) as pending:
        page.keyboard.press("Enter")
    assert pending.value.status == 200
    field.press("Tab")
    assert page.evaluate("document.activeElement !== document.body")
    tag = page.locator(
        'pngx-filter-editor pngx-filterable-dropdown[title="Tags"]',
    ).get_by_role(
        "button",
        name="Tags",
        exact=True,
    )
    tag.focus()
    page.keyboard.press("Enter")
    expect(
        page.locator("pngx-filter-editor").get_by_placeholder("Filter tags"),
    ).to_be_visible()
    page.keyboard.press("Escape")
    # Global search has an accessible name and keyboard result navigation.
    global_search = page.get_by_role("textbox", name="Search", exact=True)
    global_search.focus()
    global_search.fill("Test03 record 07")
    expect(page.locator("pngx-global-search")).to_contain_text("Test03 record 07")
    global_search.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(page.locator("pngx-document-detail")).to_be_visible()
