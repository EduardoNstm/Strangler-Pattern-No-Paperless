"""Ingestion policy and bounded shadow comparisons through the reusable ACL."""

import logging
import random
import shutil
from contextlib import ExitStack
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.db import transaction

from documents.models import Document
from documents.ocr_quality import compare_text_quality
from documents.ocr_quality import quality_category
from paperless.telemetry import traceparent

logger = logging.getLogger("paperless.ocr.integration")
UNAVAILABLE = frozenset(
    {
        "CIRCUIT_OPEN",
        "timeout",
        "transport_error",
        "service_error",
        "engine_unavailable",
        "storage_error",
        "deadline_exceeded",
        "interrupted",
    },
)


def resilient_parser(remote_class, legacy_class):
    class ResilientParser:
        name, version = remote_class.name, remote_class.version
        uses_remote_service = True

        def __init__(self):
            self.stack = ExitStack()
            self.active = self.stack.enter_context(remote_class())
            self.context = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.stack.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.active, name)

        def configure(self, context):
            self.context = context
            self.active.configure(context)

        def parse(self, path, mime_type, **kwargs):
            from paperless_ocr_acl import OCRACLParseError

            try:
                return self.active.parse(path, mime_type, **kwargs)
            except OCRACLParseError as error:
                if (
                    settings.OCR_ERROR_POLICY != "legacy_fallback"
                    or error.code not in UNAVAILABLE
                    or not getattr(error, "fallback_safe", error.code == "CIRCUIT_OPEN")
                ):
                    raise
                logger.warning("OCR fallback category=%s", error.code)
                self.active = self.stack.enter_context(legacy_class())
                self.active.configure(self.context)
                # One local execution; never recursively select ACL again.
                return self.active.parse(path, mime_type, **kwargs)

    return ResilientParser


def schedule_shadow(document_id, language):
    if (
        not settings.OCR_SHADOW_MODE
        or random.random() >= settings.OCR_SHADOW_SAMPLE_RATE
    ):
        return

    def publish():
        try:
            compare_document_ocr.apply_async(
                args=(document_id, language),
                expires=60,
                retry=False,
            )
        except Exception:
            logger.info("OCR shadow category=PublicationFailed")
            from paperless.telemetry import operational_event

            operational_event("paperless.ocr_shadow", "PublicationFailed")

    transaction.on_commit(publish, robust=True)


@shared_task(
    name="documents.tasks.compare_document_ocr",
    queue="ocr_shadow",
    ignore_result=True,
    soft_time_limit=65,
    time_limit=75,
    max_retries=0,
)
def compare_document_ocr(document_id, language):
    if not settings.OCR_SHADOW_MODE:
        return
    # Shared admission guard bounds concurrency even with multiple worker hosts.
    owner = uuid4().hex
    if not cache.add("ocr-shadow-admission", owner, timeout=80):
        return
    started, category, similarity = monotonic(), "ok", None
    quality = {}
    try:
        from paperless_ocr_acl import compare_ocr

        document = (
            Document.objects.only("content", "filename", "mime_type")
            .filter(pk=document_id)
            .first()
        )
        if document is None or document.mime_type not in {
            "application/pdf",
            "image/png",
            "image/jpeg",
        }:
            return
        if document.source_path.stat().st_size > settings.OCR_SHADOW_MAX_BYTES:
            category = "InputLimit"
            return
        with TemporaryDirectory(
            prefix="paperless-ocr-shadow-",
            dir=settings.SCRATCH_DIR,
        ) as directory:
            private_path = Path(directory) / ("input" + document.source_path.suffix)
            shutil.copyfile(document.source_path, private_path)
            private_path.chmod(0o600)
            with compare_ocr(
                private_path,
                document.mime_type,
                timeout_seconds=settings.OCR_SHADOW_TIMEOUT,
                language=language,
                produce_archive=False,
                traceparent=traceparent(),
                operation_key="shadow-" + owner,
                correlation_id="shadow-" + owner,
                temp_root=directory,
            ) as result:
                quality = compare_text_quality(document.content or "", result.text)
                category = quality_category(quality)
                # Bounded comparison avoids quadratic work on full OCR bodies.
                similarity = round(
                    SequenceMatcher(
                        None,
                        (document.content or "")[:50000],
                        result.text[:50000],
                        autojunk=True,
                    ).ratio(),
                    6,
                )
    except Exception as error:
        category = (
            error.code
            if getattr(error, "code", None) in UNAVAILABLE
            else "ComparisonFailed"
        )
    finally:
        from paperless.telemetry import operational_event

        operational_event(
            "paperless.ocr_shadow",
            category,
            similarity=similarity,
            duration_ms=(monotonic() - started) * 1000,
            **quality,
        )
        if cache.get("ocr-shadow-admission") == owner:
            cache.delete("ocr-shadow-admission")
        logger.info(
            "OCR shadow category=%s similarity=%s duration_ms=%.2f",
            category,
            similarity,
            (monotonic() - started) * 1000,
        )
