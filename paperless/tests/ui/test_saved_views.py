"""Saved view CRUD uses the existing persisted format and UI controls."""

# ruff: noqa: INP001
import uuid

from playwright.sync_api import expect
from ui import filter_by
from ui import search
from ui import table


def test_saved_view_create_reopen_update_delete(page, clean_mutations):
    table(page)
    search(page, "test03corpus")
    filter_by(page, "Tags", "test03corpus tag")
    name = "Test03 view " + uuid.uuid4().hex[:8]
    page.get_by_role("button", name="Views", exact=True).click()
    page.get_by_role("button", name="Save as...", exact=True).click()
    dialog = page.locator("pngx-save-view-config-dialog")
    dialog.get_by_label("Name", exact=True).fill(name)
    dialog.get_by_label("Show in sidebar", exact=True).check()
    with page.expect_response(
        lambda response: (
            "/api/saved_views/" in response.url and response.request.method == "POST"
        ),
    ) as pending:
        dialog.get_by_role("button", name="Save", exact=True).click()
    assert pending.value.status == 201
    view = pending.value.json()
    assert view["filter_rules"]
    expect(dialog).to_have_count(0)
    page.goto("/dashboard")
    page.get_by_role("link", name=name, exact=True).click()
    expect(page.locator("pngx-document-list")).to_contain_text("17 documents")
    assert (
        page.request.get(f"/api/saved_views/{view['id']}/").json()["filter_rules"]
        == view["filter_rules"]
    )
    filter_by(page, "Document type", "test03corpus type")
    expect(page.locator("pngx-document-list")).to_contain_text("6 documents")
    page.get_by_role("button", name="Views", exact=True).click()
    with page.expect_response(
        lambda response: (
            f"/api/saved_views/{view['id']}/" in response.url
            and response.request.method in {"PUT", "PATCH"}
        ),
    ) as pending:
        page.get_by_role("button", name=f'Save "{name}"', exact=True).click()
    assert pending.value.status == 200
    page.goto("/dashboard")
    page.goto(f"/view/{view['id']}")
    expect(page.locator("pngx-document-list")).to_contain_text("6 documents")
    page.goto("/savedviews")
    name_input = page.get_by_label("Name", exact=True)
    expect(name_input).to_have_value(name)
    page.get_by_label("Documents page size", exact=True).fill("5")
    page.get_by_label("Documents page size", exact=True).press("Tab")
    with page.expect_response(
        lambda response: (
            f"/api/saved_views/{view['id']}/" in response.url
            and response.request.method in {"PUT", "PATCH"}
        ),
    ) as pending:
        page.get_by_role("button", name="Save", exact=True).click()
    assert pending.value.status == 200 and pending.value.json()["page_size"] == 5
    page.goto(f"/view/{view['id']}")
    expect(page.locator('pngx-document-list a[title="Edit document"]')).to_have_count(5)
    page.goto("/savedviews")
    item = (
        page.locator("pngx-saved-views")
        .get_by_role("listitem")
        .filter(has=page.get_by_label("Name", exact=True))
    )
    item.get_by_role("button", name="Delete", exact=True).click()
    with page.expect_response(
        lambda response: (
            f"/api/saved_views/{view['id']}/" in response.url
            and response.request.method == "DELETE"
        ),
    ) as pending:
        page.get_by_role("button", name="Yes", exact=True).click()
    assert pending.value.status == 204
    assert page.request.get(f"/api/saved_views/{view['id']}/").status == 404
