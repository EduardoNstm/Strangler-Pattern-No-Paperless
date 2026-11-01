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
from documents.parsers import ParseError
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
}
T = TypeVar("T")


class OCRACLConfig:
    """Configuration owned by the external ACL package, read from environment."""

    def __init__(self) -> None:
        self.endpoint = os.getenv(
            "PAPERLESS_OCR_ACL_ENDPOINT",
            "http://127.0.0.1:18081",
        ).rstrip("/")
        self.api_token = os.getenv("PAPERLESS_OCR_ACL_API_TOKEN", "")
        try:
            self.timeout_seconds = float(
                os.getenv("PAPERLESS_OCR_ACL_TIMEOUT_SECONDS", "30"),
            )
            self.request_timeout_seconds = float(
                os.getenv(
                    "PAPERLESS_OCR_ACL_REQUEST_TIMEOUT_SECONDS",
                    str(min(10.0, self.timeout_seconds)),
                ),
            )
            self.max_document_bytes = int(
                os.getenv(
                    "PAPERLESS_OCR_ACL_MAX_DOCUMENT_BYTES", str(10 * 1024 * 1024)
                ),
            )
            self.max_retries = int(os.getenv("PAPERLESS_OCR_ACL_MAX_RETRIES", "2"))
        except (ValueError, OverflowError) as exc:
            raise OCRACLParseError(
                "configuration_error", "Invalid ACL configuration"
            ) from exc
        _validate_acl_config(self)


def _validate_acl_config(config: OCRACLConfig) -> None:
    for value in (config.timeout_seconds, config.request_timeout_seconds):
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise OCRACLParseError(
                "configuration_error",
                "ACL timeouts must be finite and positive",
            )
    if type(config.max_retries) is not int or config.max_retries < 0:
        raise OCRACLParseError(
            "configuration_error",
            "ACL retry count must be a nonnegative integer",
        )
    if type(config.max_document_bytes) is not int or config.max_document_bytes <= 0:
        raise OCRACLParseError(
            "configuration_error", "ACL document limit must be positive"
        )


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


class OCRACLParseError(ParseError):
    """A parser error with a stable, content-free classification code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ACLDocumentParser:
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
            options = {
                "contract_version": CONTRACT_VERSION,
                "mime_type": mime_type,
                "filename": filename,
                "produce_archive": produce_archive,
                "ocr_mode": "AUTO",
                "language": language,
                "correlation_id": correlation_id,
                "task_id": task_id or idempotency_key,
            }
            log_context["task_id"] = options["task_id"]
            headers = {
                "Authorization": f"Bearer {acl_config.api_token}",
                "Idempotency-Key": idempotency_key,
                "X-Correlation-ID": correlation_id,
            }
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

    async def _parse_remote(
        self,
        document_path: Path,
        mime_type: str,
        options: dict[str, object],
        headers: dict[str, str],
        deadline: float,
        acl_config: OCRACLConfig,
        *,
        produce_archive: bool,
        log_context: dict[str, object] | None = None,
    ) -> tuple[str, datetime.datetime | None, int | None, Path | None]:
        if log_context is None:
            log_context = {}
        self._tempo_restante(deadline)

        async def check_request_budget(request: httpx.Request) -> None:
            # HTTPX calls this after building the request, immediately before
            # sending it. Include multipart preparation in the same budget.
            request.extensions["timeout"] = httpx.Timeout(
                self._prazo_da_requisicao(acl_config, deadline),
            ).as_dict()

        async with httpx.AsyncClient(
            event_hooks={"request": [check_request_budget]}
        ) as client:
            # HTTPX's scalar timeout limits phases/inactivity, not total duration.
            # Schedule cooperative I/O cancellation at the operation deadline,
            # without worker request threads. Synchronous JSON/hash/
            # disk work is checked before/after and cannot be interrupted instantly.
            # Client cleanup is outside this scope so cancellation still closes it.
            async with asyncio.timeout(self._tempo_restante(deadline)):

                @asynccontextmanager
                async def enviar(timeout: float) -> AsyncIterator[httpx.Response]:
                    self._tempo_restante(deadline)
                    with document_path.open("rb") as document_stream:
                        async with client.stream(
                            "POST",
                            f"{acl_config.endpoint}/v1/ocr-jobs",
                            headers=headers,
                            files={
                                "document": (
                                    document_path.name,
                                    document_stream,
                                    mime_type,
                                ),
                                "options": (
                                    None,
                                    json.dumps(options),
                                    "application/json",
                                ),
                            },
                            timeout=timeout,
                        ) as response:
                            yield response

                async def acceptance(response: httpx.Response) -> dict[str, object]:
                    await self._raise_for_response(
                        response,
                        "submit_failed",
                        expected_status=202,
                        deadline=deadline,
                    )
                    return await self._json_object(
                        response, "invalid_response", deadline
                    )

                accepted = await self._com_retentativa(
                    enviar, acceptance, acl_config, deadline
                )
                operation_id = accepted.get("operation_id")
                if (
                    accepted.get("contract_version") != CONTRACT_VERSION
                    or accepted.get("status") != "accepted"
                    or not isinstance(operation_id, str)
                    or not self._expiry_is_future(accepted.get("expires_at"))
                ):
                    raise OCRACLParseError(
                        "invalid_response", "Invalid job acceptance response"
                    )
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}", operation_id):
                    log_context["operation_id"] = operation_id

                operation_url = (
                    f"{acl_config.endpoint}/v1/ocr-jobs/{quote(operation_id, safe='')}"
                )
                espera = POLL_INICIAL_SEGUNDOS
                while True:

                    def consultar(
                        timeout: float,
                    ) -> AbstractAsyncContextManager[httpx.Response]:
                        return client.stream(
                            "GET", operation_url, headers=headers, timeout=timeout
                        )

                    async def state(
                        response: httpx.Response,
                    ) -> tuple[dict[str, object], httpx.Headers]:
                        await self._raise_for_response(
                            response,
                            "status_failed",
                            expected_status=200,
                            deadline=deadline,
                        )
                        return await self._json_object(
                            response, "invalid_response", deadline
                        ), response.headers

                    result, response_headers = await self._com_retentativa(
                        consultar,
                        state,
                        acl_config,
                        deadline,
                    )
                    if result.get("operation_id") != operation_id:
                        raise OCRACLParseError(
                            "invalid_response", "Operation identity mismatch"
                        )
                    if not self._expiry_is_future(result.get("expires_at")):
                        raise OCRACLParseError(
                            "invalid_response", "OCR operation has expired"
                        )
                    if result.get("contract_version") != CONTRACT_VERSION:
                        raise OCRACLParseError(
                            "invalid_response", "Unsupported response contract version"
                        )
                    for field in ("engine", "engine_version"):
                        value = result.get(field)
                        if isinstance(value, str) and re.fullmatch(
                            r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}", value
                        ):
                            log_context[field] = value
                    status = result.get("status")
                    if status == "completed":
                        return await self._accept_result(
                            client,
                            result,
                            operation_id,
                            headers,
                            deadline,
                            acl_config,
                            produce_archive=produce_archive,
                            log_context=log_context,
                        )
                    if status == "failed":
                        code = result.get("error_code")
                        legacy_code = (
                            code
                            if isinstance(code, str)
                            and re.fullmatch(r"[a-z0-9_]{1,64}", code)
                            else "remote_failed"
                        )
                        safe_code = self._structured_error_code(
                            result.get("error"), legacy_code
                        )
                        raise OCRACLParseError(
                            safe_code, "OCR service reported a failed operation"
                        )
                    if status not in {"accepted", "queued", "running"}:
                        raise OCRACLParseError(
                            "invalid_response", "OCR service returned an unknown status"
                        )
                    espera = await self._esperar_antes_do_proximo_polling(
                        response_headers,
                        espera,
                        deadline,
                    )

    async def _accept_result(
        self,
        client: httpx.AsyncClient,
        result: dict[str, object],
        operation_id: str,
        headers: dict[str, str],
        deadline: float,
        acl_config: OCRACLConfig,
        *,
        produce_archive: bool,
        log_context: dict[str, object] | None = None,
    ) -> tuple[str, datetime.datetime | None, int | None, Path | None]:
        self._tempo_restante(deadline)
        text = result.get("text")
        if not isinstance(text, str):
            raise OCRACLParseError("invalid_response", "Completed result has no text")
        date = None
        result_date = result.get("date")
        if result_date is not None:
            if not isinstance(result_date, str):
                raise OCRACLParseError("invalid_response", "Result date is invalid")
            try:
                date = datetime.datetime.fromisoformat(
                    result_date.replace("Z", "+00:00")
                )
            except ValueError as exc:
                self._tempo_restante(deadline)
                raise OCRACLParseError(
                    "invalid_response", "Result date is invalid"
                ) from exc
        self._tempo_restante(deadline)
        page_count = result.get("page_count")
        if "page_count" in result and (type(page_count) is not int or page_count < 1):
            raise OCRACLParseError("invalid_response", "Result page count is invalid")
        if log_context is not None and page_count is not None:
            log_context["page_count"] = page_count

        artifacts = result.get("artifacts", [])
        if not isinstance(artifacts, list):
            raise OCRACLParseError("invalid_response", "Result artifacts are invalid")
        if not produce_archive:
            self._tempo_restante(deadline)
            return text, date, page_count, None
        artifact = None
        for candidate in artifacts:
            self._tempo_restante(deadline)
            if (
                isinstance(candidate, dict)
                and candidate.get("media_type") == "application/pdf"
            ):
                artifact = candidate
                break
        if artifact is None:
            raise OCRACLParseError(
                "invalid_response", "Requested archive artifact is missing"
            )
        artifact_id = artifact.get("id")
        expected_size = artifact.get("size_bytes")
        expected_sha256 = artifact.get("sha256")
        expires_at = artifact.get("expires_at")
        if (
            not isinstance(artifact_id, str)
            or type(expected_size) is not int
            or expected_size < 1
            or not isinstance(expected_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
            or not self._expiry_is_future(expires_at)
        ):
            raise OCRACLParseError("invalid_response", "Archive metadata is invalid")
        if expected_size > acl_config.max_document_bytes:
            raise OCRACLParseError(
                "artifact_too_large", "Archive artifact exceeds ACL limit"
            )
        artifact_url = (
            f"{acl_config.endpoint}/v1/ocr-jobs/{quote(operation_id, safe='')}"
            f"/artifacts/{quote(artifact_id, safe='')}"
        )
        partial_path = self.tempdir / "archive.pdf.part"

        @asynccontextmanager
        async def baixar(timeout: float) -> AsyncIterator[httpx.Response]:
            try:
                async with client.stream(
                    "GET", artifact_url, headers=headers, timeout=timeout
                ) as response:
                    yield response
            except BaseException:
                # Also discard a successful body if closing the response fails.
                partial_path.unlink(missing_ok=True)
                raise

        async def salvar(response: httpx.Response) -> None:
            try:
                await self._raise_for_response(
                    response,
                    "artifact_failed",
                    expected_status=200,
                    deadline=deadline,
                )
                if (
                    response.headers.get("content-type", "").split(";", 1)[0]
                    != "application/pdf"
                    # Contract v1 intentionally uses a hexadecimal Digest value.
                    or response.headers.get("Digest") != f"sha-256={expected_sha256}"
                ):
                    raise OCRACLParseError(
                        "invalid_artifact", "Archive failed integrity validation"
                    )
                self._tempo_restante(deadline)
                digest = hashlib.sha256()
                size = 0
                signature = b""
                with partial_path.open("wb") as output:
                    async for chunk in self._response_chunks(response, deadline):
                        size += len(chunk)
                        if size > acl_config.max_document_bytes:
                            raise OCRACLParseError(
                                "artifact_too_large",
                                "Archive artifact exceeds ACL limit",
                            )
                        if size > expected_size:
                            raise OCRACLParseError(
                                "invalid_artifact", "Archive exceeds announced size"
                            )
                        signature = (signature + chunk)[:5]
                        digest.update(chunk)
                        self._tempo_restante(deadline)
                        output.write(chunk)
                        self._tempo_restante(deadline)
                self._tempo_restante(deadline)
                actual_sha256 = digest.hexdigest()
                self._tempo_restante(deadline)
                if (
                    size != expected_size
                    or actual_sha256 != expected_sha256
                    or signature != b"%PDF-"
                ):
                    raise OCRACLParseError(
                        "invalid_artifact", "Archive failed integrity validation"
                    )
                self._tempo_restante(deadline)
            except BaseException:
                # Includes cooperative cancellation. A retry must start empty.
                partial_path.unlink(missing_ok=True)
                raise

        await self._com_retentativa(baixar, salvar, acl_config, deadline)
        self._tempo_restante(deadline)
        archive_path = partial_path.replace(self.tempdir / "archive.pdf")
        self._tempo_restante(deadline)
        if log_context is not None:
            log_context["output_bytes"] = expected_size
        return text, date, page_count, archive_path

    @staticmethod
    def _tempo_restante(deadline: float) -> float:
        restante = deadline - time.monotonic()
        if restante <= 0:
            raise OCRACLParseError("timeout", "OCR operation exceeded its deadline")
        return restante

    @staticmethod
    def _prazo_da_requisicao(acl_config: OCRACLConfig, deadline: float) -> float:
        return min(
            acl_config.request_timeout_seconds,
            ACLDocumentParser._tempo_restante(deadline),
        )

    @staticmethod
    async def _com_retentativa(
        chamada: Callable[[float], AbstractAsyncContextManager[httpx.Response]],
        consumir: Callable[[httpx.Response], Awaitable[T]],
        acl_config: OCRACLConfig,
        deadline: float,
    ) -> T:
        espera = RETENTATIVA_INICIAL_SEGUNDOS
        for tentativa in range(acl_config.max_retries + 1):
            timeout = ACLDocumentParser._prazo_da_requisicao(acl_config, deadline)
            retry_after = None
            terminal_error: BaseException | None = None
            try:
                async with chamada(timeout) as resposta:
                    ACLDocumentParser._tempo_restante(deadline)
                    if (
                        resposta.status_code not in STATUS_RETENTAVEIS
                        or tentativa == acl_config.max_retries
                    ):
                        try:
                            return await consumir(resposta)
                        except (httpx.TimeoutException, httpx.TransportError):
                            raise
                        except BaseException as exc:
                            terminal_error = exc
                            raise
                    retry_after = resposta.headers.get("Retry-After")
            except (httpx.TimeoutException, httpx.TransportError):
                # A close failure must not turn a contract/integrity/disk error
                # or cancellation into a fresh request, nor mask its classification.
                if terminal_error is not None:
                    raise terminal_error
                ACLDocumentParser._tempo_restante(deadline)
                if tentativa == acl_config.max_retries:
                    raise
            # Response/file contexts have closed before backoff or another try.
            delay = ACLDocumentParser._retry_after(
                retry_after, espera, RETENTATIVA_MAXIMA_SEGUNDOS
            )
            await ACLDocumentParser._esperar(delay, deadline)
            espera = min(espera * 2, RETENTATIVA_MAXIMA_SEGUNDOS)

        raise AssertionError("Unreachable retry state")

    @staticmethod
    def _retry_after(value: str | None, default: float, maximum: float) -> float:
        # Only RFC delay-seconds (nonnegative integer) are interpreted. Dates,
        # fractions, signs, NaN and infinity fall back to bounded backoff.
        if value is not None and re.fullmatch(r"[0-9]+", value.strip()):
            try:
                return min(float(value), maximum)
            except (ValueError, OverflowError):
                pass
        return default

    @staticmethod
    async def _esperar(delay: float, deadline: float) -> None:
        await asyncio.sleep(min(delay, ACLDocumentParser._tempo_restante(deadline)))
        ACLDocumentParser._tempo_restante(deadline)

    @staticmethod
    async def _esperar_antes_do_proximo_polling(
        headers: httpx.Headers,
        espera_atual: float,
        deadline: float,
    ) -> float:
        espera = ACLDocumentParser._retry_after(
            headers.get("Retry-After"), espera_atual, POLL_MAXIMO_SEGUNDOS
        )
        await ACLDocumentParser._esperar(espera, deadline)
        return min(espera_atual * 2, POLL_MAXIMO_SEGUNDOS)

    @staticmethod
    async def _response_chunks(
        response: httpx.Response, deadline: float
    ) -> AsyncIterator[bytes]:
        # Pull without HTTPX's chunk_size aggregation: even short trickle chunks
        # get checked individually. Split large decoded chunks before disk/hash work.
        chunks = response.aiter_bytes().__aiter__()
        while True:
            ACLDocumentParser._tempo_restante(deadline)
            try:
                chunk = await anext(chunks)
            except StopAsyncIteration:
                break
            ACLDocumentParser._tempo_restante(deadline)
            for offset in range(0, len(chunk), RESPONSE_CHUNK_BYTES):
                ACLDocumentParser._tempo_restante(deadline)
                yield chunk[offset : offset + RESPONSE_CHUNK_BYTES]
        ACLDocumentParser._tempo_restante(deadline)

    @staticmethod
    async def _raise_for_response(
        response: httpx.Response,
        code: str,
        *,
        expected_status: int,
        deadline: float,
    ) -> None:
        ACLDocumentParser._tempo_restante(deadline)
        if response.status_code == 401 or response.status_code == 403:
            raise OCRACLParseError(
                "unauthorized", "OCR service rejected service credentials"
            )
        if response.status_code >= 400:
            raise OCRACLParseError(
                await ACLDocumentParser._codigo_do_corpo(response, code, deadline),
                "OCR service rejected the request",
            )
        if response.status_code != expected_status:
            raise OCRACLParseError(
                "invalid_response", "OCR service returned an unexpected status"
            )

    @staticmethod
    async def _codigo_do_corpo(
        response: httpx.Response, padrao: str, deadline: float
    ) -> str:
        try:
            corpo = await ACLDocumentParser._json_object(
                response, "invalid_response", deadline
            )
        except httpx.TransportError:
            # Once a permanent HTTP refusal is known, an unreadable error body
            # must not turn it into a transport retry (especially a new POST).
            ACLDocumentParser._tempo_restante(deadline)
            return padrao
        except OCRACLParseError as exc:
            if exc.code == "timeout":
                raise
            return padrao
        return ACLDocumentParser._structured_error_code(corpo, padrao)

    @staticmethod
    def _structured_error_code(error: object, default: str) -> str:
        if not isinstance(error, dict):
            return default
        codigo = error.get("code")
        if isinstance(codigo, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", codigo):
            return codigo.lower()
        return default

    @staticmethod
    async def _json_object(
        response: httpx.Response, code: str, deadline: float
    ) -> dict[str, object]:
        payload = bytearray()
        async for chunk in ACLDocumentParser._response_chunks(response, deadline):
            payload.extend(chunk)
        ACLDocumentParser._tempo_restante(deadline)
        try:
            body = json.loads(payload)
        except ValueError as exc:
            ACLDocumentParser._tempo_restante(deadline)
            raise OCRACLParseError(code, "OCR service returned invalid JSON") from exc
        ACLDocumentParser._tempo_restante(deadline)
        if not isinstance(body, dict):
            raise OCRACLParseError(
                code, "OCR service returned an invalid response object"
            )
        return body

    @staticmethod
    def _expiry_is_future(value: object) -> bool:
        if not isinstance(value, str):
            return False
        try:
            expiry = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return False
        return expiry.tzinfo is not None and expiry > datetime.datetime.now(
            datetime.UTC,
        )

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
