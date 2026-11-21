"""TEST-01, against real services. Invoke scripts/test-search-e2e.sh (or Python runner)."""
# ruff: noqa: INP001

import json
import os
import uuid
from pathlib import Path

import pytest
from support.search_e2e_plan import CASES

MODE = os.environ.get("SEARCH_E2E_MODE")
# Direct collection remains useful, but execution without the runner fails closed.
SELECTED = CASES.get(MODE, tuple(name for values in CASES.values() for name in values))
pytest_plugins = ["support.search_e2e_harness"]


@pytest.mark.parametrize("scenario", SELECTED, ids=SELECTED)
def test_search_e2e(search_compose, e2e_authentication, scenario):
    from support.ocr_e2e_harness import compose_run
    from support.ocr_e2e_harness import correlated_events
    from support.search_e2e_harness import run_case
    from support.search_e2e_harness import wait_paperless
    from support.search_e2e_harness import wait_service

    if scenario in {"search_restart", "worker_restart"}:
        service = "search-service" if scenario == "search_restart" else "paperless"
        try:
            prepared = run_case(
                search_compose,
                scenario,
                e2e_authentication,
                action="prepare_restart",
            )
            compose_run(search_compose, ["restart", service], timeout=60)
            if service == "search-service":
                wait_service(
                    search_compose,
                    service,
                    float(os.environ["SEARCH_E2E_TIMEOUT"]),
                )
            wait_paperless(search_compose, float(os.environ["SEARCH_E2E_TIMEOUT"]))
            run_case(
                search_compose,
                scenario,
                {
                    "username": "ocr-e2e-" + uuid.uuid4().hex,
                    "password": uuid.uuid4().hex,
                },
                action="verify_restart",
                values={
                    "SEARCH_E2E_RESTART_DOCUMENT_ID": str(
                        prepared["restart_document_id"],
                    ),
                },
            )
        finally:
            # Even a failed restart must not poison the remaining scenarios.
            compose_run(
                search_compose,
                [
                    "exec",
                    "-T",
                    "-e",
                    "E2E_CONTROL_TOKEN",
                    "paperless",
                    "python3",
                    "-c",
                    "import os,httpx; r=httpx.put('http://search-proxy:8000/__fault', headers={'X-E2E-Control':os.environ['E2E_CONTROL_TOKEN']}, json={'mode':'healthy'}, timeout=5); assert r.status_code==204",
                ],
                env={"E2E_CONTROL_TOKEN": os.environ["E2E_CONTROL_TOKEN"]},
            )
    else:
        result = run_case(search_compose, scenario, e2e_authentication)
        if scenario == "ocr_image_pdf":
            correlated_events(search_compose, result)
        if scenario in {"legacy_search_benchmark", "concurrent_uploads"}:
            # Keep measured numeric evidence, excluding task context, credentials
            # and extracted OCR text from the worker's general result object.
            fields = {
                "benchmark",
                "baseline",
                "corpus_size",
                "corpus_sha256",
                "concurrency",
                "documents",
                "upload_http_seconds",
                "end_to_end_seconds",
                "queue_wait_seconds",
                "ingestion_seconds",
                "document_to_index_receipt_seconds",
                "search_visibility_upper_bound_seconds",
            }
            destination = Path(os.environ["SEARCH_E2E_REPORT_DIR"]) / (
                scenario + ".json"
            )
            destination.write_text(
                json.dumps(
                    {key: result[key] for key in fields if key in result}, indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
