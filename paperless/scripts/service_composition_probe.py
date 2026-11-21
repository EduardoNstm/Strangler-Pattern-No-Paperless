"""Runs inside the disposable Paperless container, against real HTTP services."""

# ruff: noqa: INP001, T201
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import time
import uuid

import httpx


def check(condition, code):
    if not condition:
        raise RuntimeError(code)


def run(phase, state):
    if os.environ.get("PAPERLESS_TELEMETRY_OTLP_ENDPOINT"):
        # Test ingestion begins only after the receiving and storage endpoints
        # accept requests; a started container alone is not readiness evidence.
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                with httpx.Client(timeout=3, trust_env=False) as telemetry:
                    ready = (
                        telemetry.get("http://otel-collector:13133/").status_code == 200
                    )
                    ready = (
                        ready
                        and telemetry.get("http://jaeger:16686/").status_code == 200
                    )
                if ready:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("TELEMETRY_RECEIVERS_NOT_READY")
    search_url = os.environ["PAPERLESS_SEARCH_SERVICE_URL"]
    ocr_url = os.environ["PAPERLESS_OCR_ACL_ENDPOINT"]
    search_token = os.environ["PAPERLESS_SEARCH_SERVICE_TOKEN"]
    ocr_token = os.environ["PAPERLESS_OCR_ACL_API_TOKEN"]
    with (
        httpx.Client(base_url=search_url, timeout=30, trust_env=False) as search,
        httpx.Client(base_url=ocr_url, timeout=30, trust_env=False) as ocr,
    ):
        search.headers["Authorization"] = "Bearer " + search_token
        ocr.headers["Authorization"] = "Bearer " + ocr_token
        for token in (None, "invalid-" + uuid.uuid4().hex, ocr_token):
            response = search.get(
                "/internal/v1/capabilities",
                headers={"Authorization": "Bearer " + token}
                if token
                else {"Authorization": ""},
            )
            check(response.status_code in {401, 403}, "SEARCH_M2M_NOT_ENFORCED")
        for token in (None, search_token):
            response = ocr.get(
                "/v1/ocr-jobs/" + str(uuid.uuid4()),
                headers={"Authorization": "Bearer " + token}
                if token
                else {"Authorization": ""},
            )
            check(response.status_code == 401, "OCR_M2M_NOT_ENFORCED")
        capabilities = search.get("/internal/v1/capabilities")
        check(capabilities.status_code == 200, "SEARCH_AUTH_OR_BACKEND_FAILED")
        generation = capabilities.json()["index_generation"]
        health = ocr.get("/health")
        check(health.status_code == 200 and health.json().get("ready"), "OCR_NOT_READY")
        kind = os.environ.get("COMPOSITION_OCR_KIND", "tesseract")
        check(
            health.json().get("engine")
            == ("ocrmypdf-tesseract" if kind == "tesseract" else "ocr-mock"),
            "OCR_ENGINE_MISMATCH",
        )
        if phase == "seed":
            # Raster input has no text layer. Recognition must execute on the OCR
            # service. Pillow is supplied by the Paperless runtime.
            from PIL import Image
            from PIL import ImageDraw
            from PIL import ImageFont

            picture = Image.new("RGB", (2400, 1100), "white")
            ImageDraw.Draw(picture).text(
                (100, 330),
                "BIBLIOTECA DOCUMENTO CENTRAL",
                font=ImageFont.load_default(size=90),
                fill="black",
            )
            raster = io.BytesIO()
            picture.save(raster, "PNG", dpi=(300, 300))
            key = str(uuid.uuid4())
            options = {
                "contract_version": "1",
                "mime_type": "image/png",
                "filename": "composition.png",
                "produce_archive": True,
                "ocr_mode": "AUTO",
                "language": "por+eng",
                "correlation_id": key,
                "task_id": key,
            }
            response = ocr.post(
                "/v1/ocr-jobs",
                headers={"Idempotency-Key": key, "X-Correlation-ID": key},
                files={
                    "document": ("composition.png", raster.getvalue(), "image/png"),
                    "options": (None, json.dumps(options), "application/json"),
                },
            )
            check(response.status_code == 202, "OCR_SUBMIT_FAILED")
            state = {
                "operation_id": response.json()["operation_id"],
                "generation": generation,
            }
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                response = ocr.get("/v1/ocr-jobs/" + state["operation_id"])
                check(response.status_code == 200, "OCR_POLL_FAILED")
                result = response.json()
                if result["status"] == "completed":
                    break
                check(
                    result["status"] in {"accepted", "queued", "running"},
                    "OCR_JOB_FAILED",
                )
                time.sleep(0.5)
            else:
                raise RuntimeError("OCR_JOB_TIMEOUT")
            if kind == "tesseract":
                text = result["text"].upper()
                check(
                    all(
                        word in text for word in ("BIBLIOTECA", "DOCUMENTO", "CENTRAL")
                    ),
                    "REAL_OCR_RECOGNITION_FAILED",
                )
            state["text_sha256"] = hashlib.sha256(result["text"].encode()).hexdigest()
            state["archive_sha256"] = result["artifacts"][0]["sha256"]
            state["query"] = "composition" + uuid.uuid4().hex
            # Seed through PAPERLESS ingestion so periodic reconciliation sees
            # a legitimate database row and its installed canonical files.
            import django

            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
            django.setup()
            from django.contrib.auth import get_user_model
            from django.contrib.auth.models import Permission
            from django.core.files.uploadedfile import SimpleUploadedFile
            from django.db.models import F
            from rest_framework.test import APIClient

            from documents.models import Document
            from documents.models import PaperlessTask
            from documents.models import SearchSyncState

            user = get_user_model().objects.create(
                username="composition-" + uuid.uuid4().hex,
                is_active=True,
            )
            user.user_permissions.add(
                *Permission.objects.filter(
                    content_type__app_label="documents",
                    codename__in=["add_document", "view_document"],
                ),
            )
            api = APIClient()
            api.force_authenticate(user)
            uploaded = api.post(
                "/api/documents/post_document/",
                {
                    "title": state["query"],
                    "document": SimpleUploadedFile(
                        "composition.png",
                        raster.getvalue(),
                        content_type="image/png",
                    ),
                },
                format="multipart",
                HTTP_HOST="localhost",
            )
            check(uploaded.status_code == 200, "PAPERLESS_INGESTION_SUBMIT_FAILED")
            state["trace_id"] = uploaded.get("traceparent", "").split("-")[1]
            deadline = time.monotonic() + 300
            document = None
            while time.monotonic() < deadline:
                document = Document.objects.filter(
                    title=state["query"],
                    owner=user,
                    root_document=None,
                ).first()
                if (
                    document
                    and SearchSyncState.objects.filter(
                        document_id=document.pk,
                        last_synced_version=F("source_version"),
                    ).exists()
                ):
                    break
                task = PaperlessTask.objects.filter(task_id=str(uploaded.data)).first()
                if task and task.status == PaperlessTask.Status.FAILURE:
                    categories = (task.result_data or {}).get("cause_types", [])
                    error_type = (
                        categories[-1]
                        if categories
                        else (task.result_data or {}).get("error_type", "Unknown")
                    )
                    allowed = {
                        "ConsumerError",
                        "ImportError",
                        "ModuleNotFoundError",
                        "PermissionError",
                        "AttributeError",
                        "FileNotFoundError",
                        "TypeError",
                        "ValidationError",
                        "ParseError",
                        "OperationalError",
                        "NameError",
                        "OCRACLParseError",
                        "ConsumerError",
                        "WorkerLostError",
                        "ValueError",
                    }
                    if error_type in allowed:
                        raise RuntimeError("PAPERLESS_INGESTION_" + error_type.upper())
                    raise RuntimeError("PAPERLESS_INGESTION_FAILED")
                time.sleep(1)
            if document is None:
                from documents.models import PaperlessTask

                task = PaperlessTask.objects.order_by("-date_created").first()
                if task is None:
                    raise RuntimeError("PAPERLESS_TASK_NOT_DISCOVERED")
                result = str(task.result_data or "")
                for category in (
                    "ImportError",
                    "ModuleNotFoundError",
                    "PermissionError",
                    "AttributeError",
                    "FileNotFoundError",
                    "TypeError",
                    "ValidationError",
                    "ParseError",
                    "OperationalError",
                ):
                    if category in result:
                        raise RuntimeError("PAPERLESS_INGESTION_" + category.upper())
                raise RuntimeError("PAPERLESS_INGESTION_" + str(task.status).upper())
            check(
                document.source_path.is_file() and document.thumbnail_path.is_file(),
                "PAPERLESS_CANONICAL_FILES_MISSING",
            )
            delivery = SearchSyncState.objects.filter(document_id=document.pk).first()
            if (
                delivery is None
                or delivery.last_synced_version != delivery.source_version
            ):
                categories = {
                    "SearchAuthenticationError",
                    "SearchAuthorizationError",
                    "SearchContractError",
                    "SearchResponseError",
                    "SearchUnavailableError",
                    "SearchVersionConflictError",
                    "SearchTimeoutError",
                    "Quarantined",
                    "DeliveryAttemptsExhausted",
                }
                category = (
                    delivery.last_error
                    if delivery and delivery.last_error in categories
                    else "NOT_CONFIRMED"
                )
                raise RuntimeError("PAPERLESS_DELIVERY_" + category.upper())
            state.update(
                document_id=document.pk,
                user_id=user.pk,
                username=user.username,
            )
        else:
            check(generation == state["generation"], "SEARCH_INDEX_GENERATION_LOST")
            response = ocr.get("/v1/ocr-jobs/" + state["operation_id"])
            check(response.status_code == 200, "OCR_JOB_NOT_PERSISTED")
            result = response.json()
            check(result.get("status") == "completed", "OCR_JOB_STATE_LOST")
            check(
                hashlib.sha256(result["text"].encode()).hexdigest()
                == state["text_sha256"],
                "OCR_TEXT_NOT_PERSISTED",
            )
        response = ocr.get(
            "/v1/ocr-jobs/" + state["operation_id"] + "/artifacts/archive-pdf",
        )
        check(
            response.status_code == 200
            and hashlib.sha256(response.content).hexdigest() == state["archive_sha256"],
            "OCR_ARTIFACT_NOT_PERSISTED",
        )
        query = {
            "query": state["query"],
            "authorization_scope": {"allowed_document_ids": [state["document_id"]]},
        }
        response = search.post("/internal/v1/search", json=query)
        check(response.status_code == 200, "SEARCH_QUERY_FAILED")
        check(
            response.json()["pagination"]["total"] == 1
            and response.json()["results"][0]["document_id"] == state["document_id"],
            "SEARCH_DOCUMENT_NOT_PERSISTED",
        )
        query["authorization_scope"]["allowed_document_ids"] = []
        response = search.post("/internal/v1/search", json=query)
        check(
            response.status_code == 200 and response.json()["pagination"]["total"] == 0,
            "SEARCH_SCOPE_NOT_ENFORCED",
        )
        # Exercise the actual Paperless client as well as raw M2M HTTP.
        import django

        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
        django.setup()
        from django.contrib.auth import get_user_model

        from documents.models import Document
        from documents.search.remote.authorization import (
            SearchAuthorizationScopeResolver,
        )
        from documents.search.remote.authorization import validate_search_response
        from documents.search.remote.client import SearchClient
        from documents.search.remote.config import query_generation
        from documents.search.remote.consumers import autocomplete
        from documents.search.remote.consumers import global_documents
        from documents.search.remote.consumers import similar_ids
        from documents.search.remote.documents import DocumentSearchPlan
        from documents.search.remote.documents import execute_document_search
        from documents.search.remote.documents import translate_document_query
        from documents.search.remote.schemas import SearchQuery

        actor = get_user_model().objects.get(pk=state["user_id"])
        token = query_generation.set(generation)
        try:
            with SearchClient() as client:
                check(
                    client.get_capabilities().index_generation == generation,
                    "PAPERLESS_SEARCH_CLIENT_FAILED",
                )
                for parameters in (
                    {"text": state["query"]},
                    {"title_search": state["query"]},
                    {"query": "title:" + state["query"]},
                ):
                    plan = DocumentSearchPlan(
                        translate_document_query(parameters),
                        Document.objects.all(),
                        last_page=False,
                    )
                    page = execute_document_search(
                        actor,
                        plan,
                        client=client,
                        include_all_ids=True,
                    )
                    check(
                        page.all_ids == [state["document_id"]],
                        "PUBLIC_AST_ADAPTER_FAILED",
                    )
                scope = SearchAuthorizationScopeResolver().resolve(actor)
                response = client.search_documents(
                    SearchQuery(query=state["query"]),
                    scope=scope,
                )
                validate_search_response(actor, scope, response)
                page = client.inventory(index_generation=generation)
                check(
                    any(
                        item.document_id == state["document_id"] and not item.deleted
                        for item in page.items
                    ),
                    "INVENTORY_CONTRACT_FAILED",
                )
            check(bool(autocomplete(actor, "compo", 3)), "SUGGEST_ADAPTER_FAILED")
            check(
                [item.pk for item in global_documents(actor, state["query"])]
                == [state["document_id"]],
                "GLOBAL_ADAPTER_FAILED",
            )
            check(
                similar_ids(actor, state["document_id"], 3) == [],
                "SIMILAR_ADAPTER_FAILED",
            )
        finally:
            query_generation.reset(token)

        # Verify delivered state through a remote PIT, then exercise candidate
        # backfill/manifest/CAS activation without deleting the active index.
        from django.core.management import call_command

        from documents.models import SearchRebuildRun
        from documents.search.remote.audit import run_remote_audit
        from documents.search.remote.reconciliation import SyncBusyError

        def audit_active():
            for _ in range(10):
                try:
                    with SearchClient() as client:
                        proof = run_remote_audit(client, batch_size=100, max_batches=10)
                    check(
                        proof.phase == "completed",
                        "REMOTE_RECONCILIATION_NOT_VERIFIED",
                    )
                    return
                except SyncBusyError:
                    time.sleep(1)
            raise RuntimeError("REMOTE_RECONCILIATION_BUSY")

        audit_active()
        if phase == "seed":
            call_command(
                "search_rebuild",
                batch_size=100,
                activate=True,
                stdout=io.StringIO(),
            )
            candidate = SearchRebuildRun.objects.get(status="active")
            check(
                candidate.source_generation == generation
                and candidate.generation != generation,
                "CANDIDATE_ACTIVATION_FAILED",
            )
            state["generation"] = generation = candidate.generation
            audit_active()

        check(
            get_user_model()
            .objects.filter(
                pk=state["user_id"],
                username=state["username"],
                is_active=True,
            )
            .exists(),
            "PAPERLESS_DATABASE_NOT_PERSISTED",
        )
        from documents.models import Document

        document = Document.objects.get(pk=state["document_id"])
        check(
            document.source_path.is_file() and document.thumbnail_path.is_file(),
            "PAPERLESS_FILES_NOT_PERSISTED",
        )
        # The immutable frontend must ship real bundles using a backend API
        # version actually exercised here; no placeholder UI is accepted.
        import re
        from pathlib import Path

        from django.conf import settings
        from rest_framework.test import APIClient

        frontend = Path(settings.STATIC_ROOT) / "frontend" / "en-US"
        index = frontend / "index.html"
        check(index.is_file(), "FRONTEND_ARTIFACT_MISSING")
        scripts = list(frontend.glob("main*.js"))
        check(bool(scripts), "FRONTEND_BUNDLE_MISSING")
        versions = set()
        for bundle in scripts:
            content = bundle.read_text(encoding="utf-8")
            versions.update(re.findall(r"version=([0-9]+)", content))
            # A dependency (PDF.js) also has an apiVersion, e.g. 6.3.289.
            # Accept only complete integer versions used by the public API.
            versions.update(re.findall(r"apiVersion\s*:\s*[\"']([0-9]+)[\"']", content))
        check(
            bool(versions)
            and versions.issubset(set(settings.REST_FRAMEWORK["ALLOWED_VERSIONS"])),
            "FRONTEND_API_VERSION_INCOMPATIBLE",
        )
        api = APIClient()
        api.force_authenticate(get_user_model().objects.get(pk=state["user_id"]))
        for version in versions:
            public = api.get(
                "/api/documents/",
                {"id": state["document_id"]},
                HTTP_HOST="localhost",
                HTTP_ACCEPT="application/json; version=" + version,
            )
            check(
                public.status_code == 200 and public.data["count"] == 1,
                "FRONTEND_DOCUMENT_API_INCOMPATIBLE",
            )
        if os.environ.get("PAPERLESS_TELEMETRY_OTLP_ENDPOINT"):
            import urllib.error
            import urllib.request

            # Prometheus must collect all services with separate credentials.
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                with urllib.request.urlopen(
                    "http://prometheus:9090/api/v1/targets",
                    timeout=5,
                ) as response:
                    targets = json.load(response)["data"]["activeTargets"]
                if len(targets) == 3 and all(
                    target["health"] == "up" for target in targets
                ):
                    break
                time.sleep(1)
            else:
                raise RuntimeError("METRICS_SCRAPES_NOT_READY")
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(
                        "http://jaeger:16686/api/traces/" + state["trace_id"],
                        timeout=5,
                    ) as response:
                        traces = json.load(response).get("data", [])
                except urllib.error.HTTPError:
                    traces = []
                services = {
                    process["serviceName"]
                    for trace in traces
                    for process in trace.get("processes", {}).values()
                }
                if {"paperless", "ocr", "search"}.issubset(services):
                    break
                time.sleep(1)
            else:
                missing = {"paperless", "ocr", "search"} - services
                raise RuntimeError(
                    "END_TO_END_TRACE_MISSING_" + "_".join(sorted(missing)).upper(),
                )
        return state


if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.read())
        result = run(request["phase"], request.get("state"))
        print("COMPOSITION_RESULT=" + json.dumps(result))
    except Exception as error:
        # Never print exception text: HTTP/runtime exceptions can contain secrets.
        code = (
            str(error)
            if isinstance(error, RuntimeError) and str(error).isupper()
            else "COMPOSITION_PROBE_FAILED"
        )
        if code == "COMPOSITION_PROBE_FAILED":
            trace = error.__traceback__
            lines = []
            while trace:
                if trace.tb_frame.f_code.co_filename == "<string>" or trace.tb_frame.f_code.co_filename.endswith("search_rebuild.py"):
                    lines.append(trace.tb_lineno)
                trace = trace.tb_next
            code += "_" + type(error).__name__.upper()
            code += "_L" + "_".join(str(line) for line in lines[-3:])
        print("COMPOSITION_FAILURE=" + code, file=sys.stderr)
        raise SystemExit(2) from None
