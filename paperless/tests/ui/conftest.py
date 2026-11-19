"""Isolated browser contexts; credentials live in the runner environment only."""

# ruff: noqa: INP001
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from support.host import from_environment
from support.host import invoke
from ui import login
from ui import safe_trace


def pytest_collection_modifyitems(config, items):
    if os.environ.get("SEARCH_UI_MODE") in {"legacy", "shadow"}:
        selected = [item for item in items if not item.get_closest_marker("external")]
        config.hook.pytest_deselected(
            items=[item for item in items if item not in selected],
        )
        items[:] = selected


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    setattr(item, "report_" + call.when, outcome.get_result())


@pytest.fixture(scope="session")
def runtime():
    compose = from_environment()
    return lambda action, **values: invoke(compose, os.environ.copy(), action, values)


@pytest.fixture(scope="session")
def corpus(runtime):
    return json.loads(os.environ["SEARCH_UI_CORPUS"])


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def identity():
    return os.environ["SEARCH_UI_USER_A"], os.environ["SEARCH_UI_PASSWORD_A"]


@pytest.fixture
def clean_mutations(runtime):
    yield
    runtime("cleanup")


@pytest.fixture
def anonymous(browser, runtime, request):
    context = browser.new_context(
        base_url=os.environ["SEARCH_UI_BASE_URL"],
        locale="en-US",
        viewport={"width": 1440, "height": 1000},
        service_workers="block",
    )
    page = context.new_page()
    page.set_default_timeout(10000)
    yield page
    setup = getattr(request.node, "report_setup", None)
    call = getattr(request.node, "report_call", None)
    if (setup and setup.failed) or (
        "page" not in request.fixturenames and call and call.failed
    ):
        directory = Path(os.environ["SEARCH_UI_REPORTS"]) / re.sub(
            r"[^A-Za-z0-9_-]", "_", request.node.name
        )
        directory.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=str(directory / "failure.png"),
            full_page=True,
            mask=[page.locator('input[type="password"], input[name="login"]')],
        )
    context.close()


@pytest.fixture
def page(anonymous, identity, request):
    login(anonymous, identity)
    context = anonymous.context
    events, errors = [], []
    anonymous.on("pageerror", lambda error: errors.append(type(error).__name__))
    anonymous.on(
        "console",
        lambda message: (
            events.append({"console": message.type})
            if message.type == "error"
            else None
        ),
    )
    anonymous.on(
        "response",
        lambda response: (
            events.append(
                {
                    "path": re.sub(
                        r"\?.*",
                        "",
                        response.url.split(os.environ["SEARCH_UI_BASE_URL"])[-1],
                    ),
                    "status": response.status,
                },
            )
            if response.status >= 400
            else None
        ),
    )
    context.tracing.start(screenshots=True, snapshots=False, sources=False)
    yield anonymous
    failed = getattr(request.node, "report_call", None)
    if (failed is not None and failed.failed) or errors:
        directory = Path(os.environ["SEARCH_UI_REPORTS"]) / re.sub(
            r"[^A-Za-z0-9_-]",
            "_",
            request.node.name,
        )
        directory.mkdir(parents=True, exist_ok=True)
        anonymous.screenshot(
            path=str(directory / "failure.png"),
            full_page=True,
            mask=[anonymous.locator('input[type="password"], input[name="login"]')],
        )
        with tempfile.TemporaryDirectory(prefix="test03-trace-") as temporary:
            raw = Path(temporary) / "raw.zip"
            context.tracing.stop(path=raw)
            safe_trace(
                raw,
                directory / "trace.zip",
                [
                    os.environ["SEARCH_UI_PASSWORD_A"],
                    os.environ["SEARCH_UI_PASSWORD_B"],
                ],
            )
        (directory / "events.json").write_text(
            json.dumps({"events": events, "javascript_errors": errors}, indent=2),
            encoding="utf-8",
        )
    else:
        context.tracing.stop()
    if request.node.get_closest_marker("external") is None:
        assert not errors, "Unexpected JavaScript error (see events.json on failure)"
