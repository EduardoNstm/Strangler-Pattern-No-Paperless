"""Small TEST-04 manual harness: reuse TEST-01 for a NEW local ingestion."""
import hashlib
import json
import os

from ocr_e2e_runtime import (bootstrap, stage, check, authenticated_client, upload,
                           wait_for_task, document_for_task, search, result)
from ocr_e2e_real_worker import make_scanned_png, recognized, validate_archive, WORDS


def main():
    bootstrap()
    from pathlib import Path
    from django.contrib.auth import get_user_model
    from paperless.config import OcrConfig, RemoteOCRConfig
    from paperless.models import ApplicationConfiguration
    from paperless.celery import app
    from documents.models import Document, PaperlessTask

    stage("rollback_prerequisites")
    check(os.environ.get("PAPERLESS_OCR_ACL_ENABLED") == "false", "ACL_NOT_DISABLED")
    # Confirm the already restarted Celery worker's environment independently.
    workers = app.control.inspect(timeout=5).stats()
    check(bool(workers), "CELERY_WORKER_UNAVAILABLE")
    check(ApplicationConfiguration.objects.exists(), "APPLICATION_CONFIGURATION_MISSING")
    ocr, remote = OcrConfig(), RemoteOCRConfig()
    check(str(ocr.mode) == "auto" and str(ocr.output_type) == "pdf", "ROLLBACK_CONFIG_CHANGED")
    check(remote.remote_ocr_by_default, "REMOTE_POLICY_CHANGED")
    png = make_scanned_png(os.environ["OCR_E2E_VISUAL_SEED"])
    with authenticated_client() as client:
        owner = get_user_model().objects.get(username=os.environ["OCR_E2E_USERNAME"])
        task = wait_for_task(upload(client, png))
        document = document_for_task(task)
        check(PaperlessTask.objects.filter(task_id__startswith=task.task_id[:8]).count() == 1,
              "AMBIGUOUS_LOCAL_LOG_CORRELATION")
        check(Document.objects.filter(original_filename=document.original_filename).count() == 1,
              "DUPLICATE_DOCUMENT")
        recognized(document.content)
        # The existing legacy parser returns None for raster originals (see
        # RasterisedDocumentParser.get_page_count). The generated archive must
        # still have exactly one page, checked by validate_archive/pdfinfo.
        check(document.page_count is None, "LEGACY_RASTER_PAGE_COUNT_CONTRACT_CHANGED")
        check(document.owner_id == task.owner_id == owner.pk, "LOCAL_OWNER_CHANGED")
        check(Path(document.source_path).read_bytes() == png, "LOCAL_ORIGINAL_CHANGED")
        validate_archive(Path(document.archive_path))
        for route in ("", "thumb/", "preview/", "download/?original=true", "download/"):
            check(client.get(f"/api/documents/{document.pk}/{route}").status_code == 200,
                  "LOCAL_DOCUMENT_HTTP_UNAVAILABLE")
        search(client, document.pk, "content:" + WORDS[0])
        result(archive_sha256=hashlib.sha256(Path(document.archive_path).read_bytes()).hexdigest(),
               filename=document.original_filename, owner_preserved=True,
               original_preserved=True, document_page_count=document.page_count,
               archive_page_count=1,
               unique_task_log_prefix=task.task_id[:8])
