"""Real Django login and Angular routing, including a browser refresh."""

# ruff: noqa: INP001
import re

from playwright.sync_api import expect
from ui import expect_documents
from ui import login
from ui import rows
from ui import search
from ui import table


def test_unauthenticated_access(anonymous):
    anonymous.goto("/documents")
    expect(anonymous).to_have_url(re.compile(r"/accounts/login/\?next="))
    expect(anonymous.locator('input[name="login"]')).to_be_visible()
    response = anonymous.request.get("/api/documents/")
    assert response.status in (401, 403)


def test_login_and_session(anonymous, identity):
    login(anonymous, identity)
    assert anonymous.request.get("/api/documents/").status == 200
    anonymous.reload()
    expect(anonymous.locator("pngx-document-list")).to_be_visible()


def test_detail_back_refresh_preserves_search(page, corpus):
    table(page)
    payload = search(page, "Test03 record 07")
    assert payload["count"] == 1
    doc = corpus["documents"][7]
    expect_documents(page, [doc])
    rows(page).click()
    expect(page).to_have_url(re.compile(f"/documents/{doc['id']}"))
    expect(page.locator("pngx-document-detail")).to_be_visible()
    page.go_back()
    expect_documents(page, [doc])
    page.reload()
    expect_documents(page, [doc])
