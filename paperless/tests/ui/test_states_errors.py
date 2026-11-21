"""Controlled visual faults are separate from real service/M2M faults."""

# ruff: noqa: INP001
from urllib.parse import parse_qs
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from ui import advanced
from ui import document_response
from ui import rows
from ui import search
from ui import table


def test_loading_indicator_real_response_and_no_duplicate_request(page):
    table(page)
    advanced(page)
    held = []

    def delay(route):
        if "test03corpus" in route.request.url:
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/documents/?**", delay)
    field = page.locator('pngx-filter-editor input[role="combobox"].form-control-sm')
    field.fill("test03corpus")
    field.press("Enter")
    expect(
        page.locator('pngx-document-list [role="status"].spinner-border'),
    ).to_be_visible()
    expect(field).to_be_enabled()
    assert len(held) == 1
    with page.expect_response(document_response) as pending:
        held.pop().continue_()
    assert pending.value.status == 200 and pending.value.json()["count"] == 33
    expect(
        page.locator('pngx-document-list [role="status"].spinner-border'),
    ).to_have_count(0)
    assert not held


def test_obsolete_response_does_not_replace_new_query(page):
    table(page)
    advanced(page)
    held = []

    def delay(route):
        params = parse_qs(urlsplit(route.request.url).query)
        if any(value == ["test03corpus"] for value in params.values()):
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/documents/?**", delay)
    field = page.locator('pngx-filter-editor input[role="combobox"].form-control-sm')
    field.fill("test03corpus")
    field.press("Enter")
    expect(
        page.locator('pngx-document-list [role="status"].spinner-border'),
    ).to_be_visible()
    payload = search(page, "Test03 record 07")
    assert payload["count"] == 1
    for route in held:
        route.continue_()
    expect(rows(page)).to_have_text(["Test03 record 07"])
    expect(field).to_have_value("Test03 record 07")


@pytest.mark.parametrize("failure", ["http_503", "invalid_json", "network"])
def test_visual_error_and_recovery(page, failure):
    table(page)
    search(page, "Test03 record 07")

    def fail(route):
        if failure == "network":
            route.abort("connectionreset")
        elif failure == "invalid_json":
            route.fulfill(status=200, content_type="application/json", body="{invalid")
        else:
            route.fulfill(
                status=503,
                content_type="application/json",
                body='{"detail":"Search temporarily unavailable"}',
            )

    page.route("**/api/documents/?**", fail)
    field = page.locator('pngx-filter-editor input[role="combobox"].form-control-sm')
    field.fill("test03corpus")
    field.press("Enter")
    alert = page.locator('pngx-document-list [role="alert"]')
    expect(alert).to_be_visible()
    expect(alert).to_contain_text("Error while loading documents")
    expect(page.locator('input[name="login"]')).to_have_count(0)
    expect(alert).not_to_contain_text("Traceback")
    # Existing documents must not be presented as valid results of the failed query.
    expect(rows(page)).to_have_count(0)
    page.unroute("**/api/documents/?**", fail)
    assert search(page, "Test03 record 08")["count"] == 1


@pytest.mark.external
@pytest.mark.parametrize("fault", ["unavailable", "timeout", "credential", "error"])
def test_real_search_service_failure_is_not_login_or_empty_success(
    page,
    runtime,
    fault,
):
    table(page)
    search(page, "Test03 record 07")
    runtime("fault", mode=fault)
    try:
        field = page.locator(
            'pngx-filter-editor input[role="combobox"].form-control-sm',
        )
        with page.expect_response(document_response) as pending:
            field.fill("test03corpus")
            field.press("Enter")
        response = pending.value
        assert response.status >= 500
        assert "results" not in response.json()
        assert "/accounts/login" not in page.url
        expect(page.locator('pngx-document-list [role="alert"]')).to_be_visible()
        expect(rows(page)).to_have_count(0)
        assert (
            page.request.get("/api/documents/", params={"query": "test03corpus"}).status
            >= 500
        )
    finally:
        runtime("fault", mode="healthy")
    assert search(page, "Test03 record 08")["count"] == 1
