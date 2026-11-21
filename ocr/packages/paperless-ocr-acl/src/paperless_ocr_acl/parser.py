"""Anti-Corruption Layer for the versioned OCR service contract."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Self
from typing import TypeVar
from urllib.parse import quote

import httpx
from celery import current_task
from django.conf import settings
from documents.parsers import make_thumbnail_from_pdf
from paperless.config import OcrConfig
from paperless.parsers.utils import extract_pdf_metadata
from paperless.parsers.utils import get_page_count_for_pdf

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from collections.abc import Awaitable
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager
    from types import TracebackType

    from paperless.parsers import MetadataEntry
    from paperless.parsers import ParserContext

from .client import OCRACLConfig, RemoteOCRClient, _validate_acl_config
from .errors import OCRACLParseError
from .comparison import request_data, safe_identifier

logger = logging.getLogger("paperless.parsing.ocr_acl")
CONTRACT_VERSION = "1"
SUPPORTED_MIME_TYPES = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}
LANGUAGE_PATTERN = re.compile(r"^[A-Za-z0-9_+-]{1,64}$")
STATUS_RETENTAVEIS = {502, 503, 504}
RETENTATIVA_INICIAL_SEGUNDOS = 0.25
RETENTATIVA_MAXIMA_SEGUNDOS = 2.0
POLL_INICIAL_SEGUNDOS = 0.1
POLL_MAXIMO_SEGUNDOS = 2.0
RESPONSE_CHUNK_BYTES = 64 * 1024
LOG_ERROR_CODES = {
    "CIRCUIT_OPEN",
    "unsupported_mime",
    "configuration_error",
    "document_too_large",
    "invalid_request",
    "unsupported_mode",
    "unsupported_output_type",
    "unsupported_processing_options",
    "invalid_language",
    "invalid_filename",
    "timeout",
    "service_error",
    "transport_error",
    "invalid_input",
    "internal_error",
    "invalid_response",
    "invalid_artifact",
    "artifact_too_large",
    "response_too_large",
    "submit_failed",
    "poll_failed",
    "artifact_failed",
    "remote_failed",
    "unauthorized",
    "not_found",
    "idempotency_conflict",
    "resource_limit",
    "unsupported_media",
    "input_invalid",
    "invalid_options",
    "language_unavailable",
    "engine_unavailable",
    "deadline_exceeded",
    "internal",
    "engine_failed",
    "cancelled",
    "interrupted",
    "storage_error",
}
T = TypeVar("T")


def acl_feature_enabled() -> bool:
    """Return the opt-in flag; missing or unrecognized values stay disabled."""
    value = os.getenv("PAPERLESS_OCR_ACL_ENABLED", "false").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _current_task_id() -> str | None:
    request = getattr(current_task, "request", None)
    value = getattr(request, "id", None)
    return value if isinstance(value, str) and value else None


def _normalized_choice(value: object) -> str | None:
    value = getattr(value, "value", value)
    return value.strip().casefold() if isinstance(value, str) else None


def _ocr_compatibility_error(
    config: OcrConfig,
    mime_type: str,
    *,
    ocr_mode: object | None = None,
    output_type: object | None = None,
) -> str | None:
    """Compare effective options with the fixed OCRmyPDF command in engine.py."""
    mode = config.mode if ocr_mode is None else ocr_mode
    output = config.output_type if output_type is None else output_type
    if _normalized_choice(mode) != "auto":
        return "unsupported_mode"
    if _normalized_choice(output) != "pdf":
        return "unsupported_output_type"

    # Paperless only selects pages for positive counts. Zero/negative counts
    # leave all pages selected; booleans and other types are not page counts.
    pages = config.pages
    if pages is not None and (type(pages) is not int or pages > 0):
        return "unsupported_processing_options"
    if (
        _normalized_choice(config.clean) != "none"
        or config.deskew is not False
        or config.rotate is not False
    ):
        return "unsupported_processing_options"

    # The service fixes image DPI at 300. DPI is unused for PDF inputs.
    dpi = config.image_dpi
    if (
        mime_type != "application/pdf"
        and dpi is not None
        and (type(dpi) not in (int, float) or dpi != 300)
    ):
        return "unsupported_processing_options"

    # An explicit nonnegative pixel limit changes OCRmyPDF's default policy.
    max_pixels = config.max_image_pixel
    if max_pixels is not None and (
        type(max_pixels) not in (int, float) or not max_pixels < 0
    ):
        return "unsupported_processing_options"
    if config.user_args is not None and (
        not isinstance(config.user_args, dict) or config.user_args != {}
    ):
        return "unsupported_processing_options"

    # Language is sent by contract. Archive generation is controlled by
    # produce_archive; rotation threshold (rotation off) and PDF/A color
    # conversion (PDF output) have no effect on this operation.
    return None


class ACLDocumentParser(RemoteOCRClient):
    """ParserProtocol adapter that calls the OCR service contract v1."""

    name = "Paperless OCR ACL PoC"
    version = "1.0"
    author = "Paperless-ngx Contributors"
    url = "https://github.com/paperless-ngx/paperless-ngx"
    uses_remote_service = True

    @classmethod
    def supported_mime_types(cls) -> dict[str, str]:
        return SUPPORTED_MIME_TYPES

    @classmethod
    def score(
        cls,
        mime_type: str,
        filename: str,
        path: Path | None = None,
    ) -> int | None:
        return 30 if mime_type in SUPPORTED_MIME_TYPES else None

    @property
    def can_produce_archive(self) -> bool:
        return True

    @property
    def requires_pdf_rendition(self) -> bool:
        return False

    def __init__(self, logging_group: object | None = None) -> None:
        settings.SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
        self.tempdir = Path(
            tempfile.mkdtemp(prefix="paperless-ocr-acl-", dir=settings.SCRATCH_DIR),
        )
        self.archive_path: Path | None = None
        self.text = ""
        self.date: datetime.datetime | None = None
        self.page_count: int | None = None
        self.context: ParserContext | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        shutil.rmtree(self.tempdir, ignore_errors=True)

    def configure(self, context: ParserContext) -> None:
        self.context = context

    def parse(
        self,
        document_path: Path,
        mime_type: str,
        *,
        produce_archive: bool = True,
    ) -> None:
        started = time.monotonic()
        task_id = getattr(self.context, "task_id", None) or _current_task_id()
        correlation_id = (
            getattr(self.context, "correlation_id", None)
            or task_id
            or str(uuid.uuid4())
        )
        status = "error"
        error_code = "internal_error"
        log_context: dict[str, object] = {}
        if mime_type in SUPPORTED_MIME_TYPES:
            log_context["mime_type"] = mime_type
        if task_id:
            log_context["task_id"] = task_id
        try:
            self._clear_result()
            if mime_type not in SUPPORTED_MIME_TYPES:
                raise OCRACLParseError(
                    "unsupported_mime", "MIME is outside ACL PoC scope"
                )

            acl_config = OCRACLConfig()
            _validate_acl_config(acl_config)
            deadline = started + acl_config.timeout_seconds
            size_bytes = document_path.stat().st_size
            log_context["input_bytes"] = size_bytes
            if size_bytes > acl_config.max_document_bytes:
                raise OCRACLParseError(
                    "document_too_large", "Document exceeds ACL limit"
                )

            if not isinstance(produce_archive, bool):
                raise OCRACLParseError(
                    "invalid_request", "produce_archive must be boolean"
                )

            config = OcrConfig()
            compatibility_error = _ocr_compatibility_error(
                config,
                mime_type,
                ocr_mode=getattr(self.context, "ocr_mode", None),
                output_type=getattr(self.context, "output_type", None),
            )
            if compatibility_error is not None:
                raise OCRACLParseError(
                    compatibility_error,
                    "OCR configuration is outside ACL scope",
                )
            language = getattr(self.context, "ocr_language", None)
            if language is None:
                language = config.language
            if not isinstance(language, str) or not LANGUAGE_PATTERN.fullmatch(
                language,
            ):
                raise OCRACLParseError("invalid_language", "OCR language is invalid")
            filename = document_path.name
            if (
                not filename
                or len(filename) > 255
                or any(ord(char) < 32 for char in filename)
            ):
                raise OCRACLParseError(
                    "invalid_filename", "Document filename is invalid"
                )
            if not acl_config.api_token:
                raise OCRACLParseError(
                    "configuration_error", "ACL service token is not configured"
                )

            idempotency_key = task_id or correlation_id
            options, headers = request_data(
                document_path, mime_type, language, produce_archive,
                idempotency_key, correlation_id, acl_config,
                getattr(self.context, "traceparent", None))
            log_context["task_id"] = options["task_id"]
            result = asyncio.run(
                self._parse_remote(
                    document_path,
                    mime_type,
                    options,
                    headers,
                    deadline,
                    acl_config,
                    produce_archive=produce_archive,
                    log_context=log_context,
                )
            )
            self._tempo_restante(deadline)
            self.text, self.date, self.page_count, self.archive_path = result
            status = "completed"
            error_code = ""
        except OCRACLParseError as exc:
            error_code = exc.code
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            error_code = "timeout"
            raise OCRACLParseError("timeout", "OCR service request timed out") from exc
        except httpx.HTTPStatusError as exc:
            error_code = "service_error"
            raise OCRACLParseError(
                "service_error", "OCR service returned an error"
            ) from exc
        except httpx.HTTPError as exc:
            error_code = "transport_error"
            raise OCRACLParseError(
                "transport_error", "OCR service is unavailable"
            ) from exc
        except (OSError, ValueError, TypeError) as exc:
            error_code = "invalid_input"
            raise OCRACLParseError(
                "invalid_input", "ACL could not process the request"
            ) from exc
        except Exception as exc:
            error_code = "internal_error"
            raise OCRACLParseError(
                "internal_error", "ACL could not complete OCR parsing"
            ) from exc
        finally:
            token = getattr(locals().get("acl_config"), "api_token", "")
            if not safe_identifier(correlation_id, token):
                correlation_id = None
            if not safe_identifier(log_context.get("task_id"), token):
                log_context.pop("task_id", None)
            if status != "completed":
                self._clear_result()
            logger.info(
                json.dumps(
                    {
                        "event": "ocr_acl_parse",
                        "correlation_id": correlation_id,
                        "status": status,
                        "duration_ms": round((time.monotonic() - started) * 1000, 2),
                        "error_code": (
                            error_code
                            if error_code in LOG_ERROR_CODES
                            else "remote_failed"
                        )
                        if error_code
                        else None,
                        **log_context,
                    },
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            )

    def _clear_result(self) -> None:
        self.text = ""
        self.date = None
        self.page_count = None
        self.archive_path = None
        for name in ("archive.pdf.part", "archive.pdf"):
            (self.tempdir / name).unlink(missing_ok=True)

    def get_text(self) -> str:
        return self.text

    def get_date(self) -> datetime.datetime | None:
        return self.date

    def get_archive_path(self) -> Path | None:
        return self.archive_path

    def get_thumbnail(self, document_path: Path, mime_type: str) -> Path:
        return make_thumbnail_from_pdf(
            self.archive_path or Path(document_path), self.tempdir
        )

    def get_page_count(self, document_path: Path, mime_type: str) -> int | None:
        if self.page_count is not None:
            return self.page_count
        if self.archive_path is not None or mime_type == "application/pdf":
            return get_page_count_for_pdf(
                self.archive_path or Path(document_path), log=logger
            )
        return None

    def extract_metadata(
        self,
        document_path: Path,
        mime_type: str,
    ) -> list[MetadataEntry]:
        if mime_type == "application/pdf":
            return extract_pdf_metadata(Path(document_path), log=logger)
        return []


def route_to_acl_if_eligible(
    parser_class: type,
    mime_type: str,
    *,
    allow_remote: bool,
    enabled: bool = True,
    ocr_mode: object | None = None,
    output_type: object | None = None,
    ocr_config: OcrConfig | None = None,
) -> type:
    """Route a Tesseract winner only when effective options match contract v1.

    Explicit mode/output override ocr_config. Resolve local configuration only
    after the cheap filters, and only if no effective configuration was given.
    None means the corresponding override was not supplied.
    """
    if not enabled or not allow_remote or mime_type not in SUPPORTED_MIME_TYPES:
        return parser_class
    from paperless.parsers.tesseract import RasterisedDocumentParser

    if not isinstance(parser_class, type) or not issubclass(
        parser_class,
        RasterisedDocumentParser,
    ):
        return parser_class

    # Invalid explicit choices cannot become eligible, and need no DB lookup.
    if ocr_mode is not None and _normalized_choice(ocr_mode) != "auto":
        return parser_class
    if output_type is not None and _normalized_choice(output_type) != "pdf":
        return parser_class
    try:
        config = OcrConfig() if ocr_config is None else ocr_config
    except (ValueError, TypeError):
        # Invalid global enum/config values must not opt a document into ACL.
        return parser_class
    compatibility_error = _ocr_compatibility_error(
        config,
        mime_type,
        ocr_mode=ocr_mode,
        output_type=output_type,
    )
    return ACLDocumentParser if compatibility_error is None else parser_class
