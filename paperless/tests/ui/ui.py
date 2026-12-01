"""Small helpers for controls actually present in the compiled Angular UI."""

# ruff: noqa: INP001
from __future__ import annotations

import json
import re
import zipfile
from urllib.parse import parse_qs
from urllib.parse import urlsplit

try:
    from playwright.sync_api import expect
except ModuleNotFoundError:  # pragma: no cover - host helper tests without browser deps
    expect = None


def document_response(response):
    return (
        urlsplit(response.url).path == "/api/documents/"
        and response.request.method == "GET"
    )


def login(page, identity):
    page.goto("/documents")
    expect(page.locator('input[name="login"]')).to_be_visible()
    page.locator('input[name="login"]').fill(identity[0])
    page.locator('input[name="password"]').fill(identity[1])
    page.locator('button[type="submit"]').click()
    expect(page.locator("pngx-document-list")).to_be_visible(timeout=30000)
    expect(page.locator("pngx-root")).to_have_attribute(
        "ng-version",
        re.compile(r"\d+\.\d+\.\d+"),
    )


def search(page, term):
    field = page.locator('pngx-filter-editor input[role="combobox"].form-control-sm')
    expect(field).to_be_visible()
    same_value = field.input_value() == term
    advanced_mode = (
        page.locator("pngx-filter-editor")
        .get_by_role("button", name="Advanced search", exact=True)
        .is_visible()
    )
    if advanced_mode:
        # Blur dismisses an autocomplete popup left by the previous query.
        field.press("Tab")
        field.focus()
    with page.expect_response(
        lambda response: (
            document_response(response)
            and any(
                term in values
                for values in parse_qs(urlsplit(response.url).query).values()
            )
        ),
    ) as pending:
        field.fill(term)
        # Title/content searches already submit after the application's debounce.
        # Advanced queries and unchanged queries require Enter.
        if advanced_mode or same_value:
            field.press("Enter")
    response = pending.value
    assert response.status == 200, f"SEARCH_HTTP_{response.status}"
    payload = response.json()
    assert isinstance(payload.get("count"), int) and isinstance(
        payload.get("results"),
        list,
    )
    expect(
        page.locator('pngx-document-list [role="status"].spinner-border'),
    ).to_have_count(0)
    return payload


def advanced(page):
    editor = page.locator("pngx-filter-editor")
    editor.get_by_role("button", name="Title & content", exact=True).click()
    editor.get_by_role("button", name="Advanced search", exact=True).click()


def table(page):
    page.locator('label[for="displayModeDetails"]').click()
    return page.locator("pngx-document-list tbody")


def rows(page):
    return page.locator('pngx-document-list a[title="Edit document"]')


def expect_documents(page, documents):
    expect(rows(page)).to_have_text([doc["title"] for doc in documents])
    actual_ids = rows(page).evaluate_all(
        "els => els.map(el => Number(el.getAttribute('href').split('/').pop()))",
    )
    assert actual_ids == [doc["id"] for doc in documents]


def filter_by(page, title, value):
    dropdown = page.locator(
        f'pngx-filter-editor pngx-filterable-dropdown[title="{title}"]',
    )
    dropdown.get_by_role("button", name=title, exact=True).click()
    dropdown.get_by_placeholder(
        "Filter "
        + {
            "Tags": "tags",
            "Correspondent": "correspondents",
            "Document type": "document types",
        }[title],
    ).fill(value)
    with page.expect_response(document_response) as pending:
        dropdown.get_by_role("menuitem", name=re.compile(re.escape(value))).click()
    assert pending.value.status == 200
    page.locator('pngx-filter-editor input[role="combobox"].form-control-sm').click()


def safe_trace(source, destination, secrets):
    """Retain operation/screenshot traces, excluding network/cookie/body snapshots.

    Playwright network traces include session cookies even after login. These
    files are deliberately removed; requests have separate path/status evidence.
    """

    def redact(value):
        if isinstance(value, dict):
            return {
                key: redact(item)
                for key, item in value.items()
                if key.lower().replace("-", "").replace("_", "")
                not in {
                    "headers",
                    "cookies",
                    "cookie",
                    "setcookie",
                    "authorization",
                    "storagestate",
                    "postdata",
                    "sessionid",
                    "csrftoken",
                }
            }
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, "[REDACTED]")
        return value

    with (
        zipfile.ZipFile(source) as incoming,
        zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as outgoing,
    ):
        for name in incoming.namelist():
            if name.endswith((".network", ".stacks")):
                continue
            data = incoming.read(name)
            if name.endswith(".trace"):
                lines = []
                for line in data.decode().splitlines():
                    event = json.loads(line)
                    if event.get("type") in {"resource-snapshot", "frame-snapshot"}:
                        continue
                    text = json.dumps(redact(event))
                    lines.append(text)
                data = ("\n".join(lines) + "\n").encode()
            elif not name.endswith((".jpeg", ".png")):
                continue
            outgoing.writestr(name, data)
