"""Verify authorization in the DOM and in real HTTP responses."""

# ruff: noqa: INP001
import os

from playwright.sync_api import expect
from ui import login
from ui import search
from ui import table


def test_distinct_users_never_receive_private_results(page, browser, corpus):
    table(page)
    assert search(page, "test03secret")["count"] == 1
    context = browser.new_context(
        base_url=os.environ["SEARCH_UI_BASE_URL"],
        locale="en-US",
    )
    try:
        other = context.new_page()
        login(
            other,
            (os.environ["SEARCH_UI_USER_B"], os.environ["SEARCH_UI_PASSWORD_B"]),
        )
        table(other)
        result = search(other, "test03secret")
        assert result["count"] == 0 and result["results"] == []
        assert "private synthetic" not in str(result)
        response = other.request.get(f"/api/documents/{corpus['private_id']}/")
        assert response.status in (403, 404)
        expect(other.locator("pngx-document-list")).not_to_contain_text(
            "Test03 confidential record",
        )
        other.get_by_role("textbox", name="Search", exact=True).fill("test03secret")
        expect(other.locator("pngx-global-search")).to_contain_text("No results")
        expect(other.locator("pngx-global-search")).not_to_contain_text(
            "Test03 confidential record",
        )
    finally:
        context.close()


def test_permission_revocation_rechecks_http_and_browser(
    page, runtime, clean_mutations,
):
    doc = runtime("revocable")
    table(page)
    assert search(page, "test03revocable")["count"] == 1
    runtime("revoke", id=doc["id"])
    page.reload()
    assert search(page, "test03revocable")["count"] == 0
    assert page.request.get(f"/api/documents/{doc['id']}/").status in (403, 404)
    expect(page.locator("pngx-document-list")).not_to_contain_text("Test03 revocable")
