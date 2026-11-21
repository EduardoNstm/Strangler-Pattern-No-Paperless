"""One browser upload/consumer flow; fixture documents serve other scenarios."""

# ruff: noqa: INP001
import os
import re
import uuid

from playwright.sync_api import expect
from support.search_e2e_common import poll
from support.search_e2e_common import scanned_pdf
from ui import search
from ui import table


def test_upload_processing_search_delete_restore(page, runtime, clean_mutations):
    seed = uuid.uuid4().hex
    name = "test03upload" + seed
    page.goto("/dashboard")
    widget = page.locator("pngx-upload-file-widget")
    expect(widget).to_be_visible()
    with page.expect_response(
        lambda response: "/api/documents/post_document/" in response.url,
    ) as pending:
        widget.locator('input[type="file"]').set_input_files(
            {
                "name": name + ".pdf",
                "mimeType": "application/pdf",
                "buffer": scanned_pdf(seed),
            },
        )
    assert pending.value.status == 200
    task_id = pending.value.json()
    expect(widget).to_contain_text(name + ".pdf")

    # Bounded polling of actual Celery task state, no fixed OCR sleeps.
    def completed_task():
        response = page.request.get("/api/tasks/", params={"task_id": task_id})
        assert response.status == 200
        payload = response.json()
        tasks = payload if isinstance(payload, list) else payload["results"]
        assert len(tasks) <= 1
        if tasks and tasks[0]["status"].upper() in {"SUCCESS", "FAILURE", "REVOKED"}:
            assert tasks[0]["task_id"] == task_id
            return tasks[0]
        return None

    task = poll(
        completed_task,
        "UPLOAD_PROCESSING_TIMEOUT",
        timeout=float(os.environ["SEARCH_E2E_TIMEOUT"]),
    )
    assert task["status"].upper() == "SUCCESS", "UPLOAD_CONSUMER_FAILED"
    document_id = (task.get("result_data") or {}).get("document_id") or task.get(
        "related_document",
    )
    assert document_id, "UPLOAD_PROCESSING_TIMEOUT"
    runtime("synchronize", id=int(document_id))
    page.goto("/documents")
    table(page)
    payload = search(page, name)
    assert payload["count"] == 1
    doc = payload["results"][0]
    assert doc["id"] == int(document_id)
    # Mock engine is labelled as such; --ocr-kind real requires real recognition.
    expected = (
        "BIBLIOTECA"
        if os.environ["SEARCH_E2E_OCR_KIND"] == "real"
        else "OCR mock result"
    )
    assert (
        expected.lower()
        in page.request.get(f"/api/documents/{document_id}/").json()["content"].lower()
    )
    assert search(page, expected)["count"] >= 1
    page.goto(f"/documents/{document_id}")
    expect(page.locator("pngx-document-detail")).to_be_visible()
    expect(page.get_by_label("Title", exact=True)).to_have_value(doc["title"])
    page.get_by_role("button", name="Delete", exact=True).click()
    expect(page.locator("pngx-confirm-dialog")).to_contain_text(doc["title"])
    with page.expect_response(
        lambda response: (
            response.request.method == "DELETE"
            and f"/api/documents/{document_id}/" in response.url
        ),
    ) as pending:
        page.locator("pngx-confirm-dialog").get_by_role(
            "button",
            # The accessible name includes the dialog's hidden countdown text.
            name=re.compile(r"^Move to trash"),
        ).click()
    assert pending.value.status == 204
    page.goto("/documents")
    table(page)
    assert search(page, name)["count"] == 0
    page.goto("/trash")
    row = page.get_by_role("row").filter(has_text=name)
    expect(row).to_be_visible()
    with page.expect_response(
        lambda response: (
            "/api/trash/" in response.url and response.request.method == "POST"
        ),
    ) as pending:
        row.get_by_role("button", name="Restore", exact=True).click()
    assert pending.value.status == 200
    runtime("synchronize", id=int(document_id))
    page.goto("/documents")
    table(page)
    assert search(page, name)["count"] == 1
