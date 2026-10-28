"""Anti-Corruption Layer for the versioned OCR service contract."""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING
from typing import Self
from urllib.parse import quote

import httpx
from django.conf import settings
from celery import current_task

from documents.parsers import ParseError
from documents.parsers import make_thumbnail_from_pdf
from paperless.config import OcrConfig
from paperless.parsers.utils import get_page_count_for_pdf

if TYPE_CHECKING:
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


class OCRACLConfig:
    """Configuration owned by the external ACL package, read from environment."""

    def __init__(self) -> None:
        self.endpoint = os.getenv(
            "PAPERLESS_OCR_ACL_ENDPOINT",
            "http://127.0.0.1:18081",
        ).rstrip("/")
        self.api_token = os.getenv("PAPERLESS_OCR_ACL_API_TOKEN", "")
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
            os.getenv("PAPERLESS_OCR_ACL_MAX_DOCUMENT_BYTES", str(10 * 1024 * 1024)),
        )
        self.max_retries = max(
            0,
            int(os.getenv("PAPERLESS_OCR_ACL_MAX_RETRIES", "2")),
        )


def acl_feature_enabled() -> bool:
    """Return the opt-in flag; missing or unrecognized values stay disabled."""
    value = os.getenv("PAPERLESS_OCR_ACL_ENABLED", "false").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _current_task_id() -> str | None:
    request = getattr(current_task, "request", None)
    value = getattr(request, "id", None)
    return value if isinstance(value, str) and value else None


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
        task_id = (
            getattr(self.context, "task_id", None) if self.context else None
        ) or _current_task_id()
        correlation_id = (
            (getattr(self.context, "correlation_id", None) if self.context else None)
            or task_id
            or str(uuid.uuid4())
        )
        status = "error"
        error_code = "internal_error"
        try:
            if mime_type not in SUPPORTED_MIME_TYPES:
                raise OCRACLParseError("unsupported_mime", "MIME is outside ACL PoC scope")

            acl_config = OCRACLConfig()
            if acl_config.max_document_bytes <= 0:
                raise OCRACLParseError(
                    "configuration_error",
                    "ACL document limit must be positive",
                )
            size_bytes = document_path.stat().st_size
            if size_bytes > acl_config.max_document_bytes:
                raise OCRACLParseError("document_too_large", "Document exceeds ACL limit")

            if not isinstance(produce_archive, bool):
                raise OCRACLParseError("invalid_request", "produce_archive must be boolean")

            config = OcrConfig()
            mode = getattr(config.mode, "value", config.mode)
            if str(mode).lower() != "auto":
                raise OCRACLParseError("unsupported_mode", "ACL PoC supports AUTO mode only")
            language = str(config.language)
            if not LANGUAGE_PATTERN.fullmatch(language):
                raise OCRACLParseError("invalid_language", "OCR language is invalid")
            filename = document_path.name
            if not filename or len(filename) > 255 or any(ord(char) < 32 for char in filename):
                raise OCRACLParseError("invalid_filename", "Document filename is invalid")
            if not acl_config.api_token:
                raise OCRACLParseError("configuration_error", "ACL service token is not configured")
            if acl_config.timeout_seconds <= 0:
                raise OCRACLParseError("configuration_error", "ACL timeout must be positive")
            if acl_config.request_timeout_seconds <= 0:
                raise OCRACLParseError(
                    "configuration_error",
                    "ACL request timeout must be positive",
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
            headers = {
                "Authorization": f"Bearer {acl_config.api_token}",
                "Idempotency-Key": idempotency_key,
                "X-Correlation-ID": correlation_id,
            }
            deadline = started + acl_config.timeout_seconds
            with httpx.Client(timeout=acl_config.request_timeout_seconds) as client:

                def enviar() -> httpx.Response:
                    with document_path.open("rb") as document_stream:
                        return client.post(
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
                        )

                response = self._com_retentativa(enviar, acl_config, deadline)
                self._raise_for_response(response, "submit_failed", expected_status=202)
                accepted = self._json_object(response, "invalid_response")
                operation_id = accepted.get("operation_id")
                if (
                    accepted.get("contract_version") != CONTRACT_VERSION
                    or accepted.get("status") != "accepted"
                    or not isinstance(operation_id, str)
                    or not self._expiry_is_future(accepted.get("expires_at"))
                ):
                    raise OCRACLParseError("invalid_response", "Invalid job acceptance response")

                espera = POLL_INICIAL_SEGUNDOS
                while True:
                    if time.monotonic() >= deadline:
                        raise OCRACLParseError("timeout", "OCR operation exceeded its deadline")

                    def consultar() -> httpx.Response:
                        return client.get(
                            f"{acl_config.endpoint}/v1/ocr-jobs/{quote(operation_id, safe='')}",
                            headers=headers,
                            timeout=self._prazo_da_requisicao(acl_config, deadline),
                        )

                    state_response = self._com_retentativa(consultar, acl_config, deadline)
                    self._raise_for_response(state_response, "status_failed", expected_status=200)
                    result = self._json_object(state_response, "invalid_response")
                    if result.get("operation_id") != operation_id:
                        raise OCRACLParseError("invalid_response", "Operation identity mismatch")
                    if not self._expiry_is_future(result.get("expires_at")):
                        raise OCRACLParseError("invalid_response", "OCR operation has expired")
                    state = result.get("status")
                    if result.get("contract_version") != CONTRACT_VERSION:
                        raise OCRACLParseError("invalid_response", "Unsupported response contract version")
                    if state == "completed":
                        self._accept_result(
                            client,
                            result,
                            operation_id,
                            headers,
                            deadline,
                            produce_archive,
                            acl_config,
                        )
                        break
                    if state == "failed":
                        code = result.get("error_code")
                        safe_code = (
                            code
                            if isinstance(code, str)
                            and re.fullmatch(r"[a-z0-9_]{1,64}", code)
                            else "remote_failed"
                        )
                        raise OCRACLParseError(safe_code, "OCR service reported a failed operation")
                    if state not in {"accepted", "queued", "running"}:
                        raise OCRACLParseError("invalid_response", "OCR service returned an unknown status")
                    espera = self._esperar_antes_do_proximo_polling(
                        state_response,
                        espera,
                        deadline,
                    )
            status = "completed"
            error_code = ""
        except OCRACLParseError as exc:
            error_code = exc.code
            raise
        except httpx.TimeoutException as exc:
            error_code = "timeout"
            raise OCRACLParseError("timeout", "OCR service request timed out") from exc
        except httpx.HTTPStatusError as exc:
            error_code = "service_error"
            raise OCRACLParseError("service_error", "OCR service returned an error") from exc
        except httpx.HTTPError as exc:
            error_code = "transport_error"
            raise OCRACLParseError("transport_error", "OCR service is unavailable") from exc
        except (OSError, ValueError, TypeError) as exc:
            error_code = "invalid_input"
            raise OCRACLParseError("invalid_input", "ACL could not process the request") from exc
        except Exception as exc:
            error_code = "internal_error"
            raise OCRACLParseError("internal_error", "ACL could not complete OCR parsing") from exc
        finally:
            logger.info(
                json.dumps(
                    {
                        "event": "ocr_acl_parse",
                        "correlation_id": correlation_id,
                        "status": status,
                        "duration_ms": round((time.monotonic() - started) * 1000, 2),
                        "error_code": error_code or None,
                    },
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            )

    def _accept_result(
        self,
        client: httpx.Client,
        result: dict[str, object],
        operation_id: str,
        headers: dict[str, str],
        deadline: float,
        produce_archive: bool,
        acl_config: OCRACLConfig,
    ) -> None:
        text = result.get("text")
        if not isinstance(text, str):
            raise OCRACLParseError("invalid_response", "Completed result has no text")
        self.text = text
        result_date = result.get("date")
        if result_date is not None:
            if not isinstance(result_date, str):
                raise OCRACLParseError("invalid_response", "Result date is invalid")
            try:
                self.date = datetime.datetime.fromisoformat(result_date.replace("Z", "+00:00"))
            except ValueError as exc:
                raise OCRACLParseError("invalid_response", "Result date is invalid") from exc
        page_count = result.get("page_count")
        if page_count is not None:
            if not isinstance(page_count, int) or page_count < 0:
                raise OCRACLParseError("invalid_response", "Result page count is invalid")
            self.page_count = page_count

        artifacts = result.get("artifacts", [])
        if not isinstance(artifacts, list):
            raise OCRACLParseError("invalid_response", "Result artifacts are invalid")
        if not produce_archive:
            return
        pdfs = [
            artifact
            for artifact in artifacts
            if isinstance(artifact, dict) and artifact.get("media_type") == "application/pdf"
        ]
        if not pdfs:
            raise OCRACLParseError("invalid_response", "Requested archive artifact is missing")
        artifact = pdfs[0]
        artifact_id = artifact.get("id")
        expected_size = artifact.get("size_bytes")
        expected_sha256 = artifact.get("sha256")
        expires_at = artifact.get("expires_at")
        if (
            not isinstance(artifact_id, str)
            or not isinstance(expected_size, int)
            or expected_size < 1
            or not isinstance(expected_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
            or not self._expiry_is_future(expires_at)
        ):
            raise OCRACLParseError("invalid_response", "Archive metadata is invalid")
        if expected_size > acl_config.max_document_bytes:
            raise OCRACLParseError("artifact_too_large", "Archive artifact exceeds ACL limit")
        response = client.get(
            f"{acl_config.endpoint}/v1/ocr-jobs/{quote(operation_id, safe='')}"
            f"/artifacts/{quote(artifact_id, safe='')}",
            headers=headers,
            timeout=self._prazo_da_requisicao(acl_config, deadline),
        )
        self._raise_for_response(response, "artifact_failed", expected_status=200)
        payload = response.content
        actual_sha256 = hashlib.sha256(payload).hexdigest()
        if (
            response.headers.get("content-type", "").split(";", 1)[0] != "application/pdf"
            or len(payload) != expected_size
            or actual_sha256 != expected_sha256
            or response.headers.get("Digest") != f"sha-256={expected_sha256}"
            or not payload.startswith(b"%PDF-")
        ):
            raise OCRACLParseError("invalid_artifact", "Archive failed integrity validation")
        self.archive_path = self.tempdir / "archive.pdf"
        self.archive_path.write_bytes(payload)

    @staticmethod
    def _prazo_da_requisicao(acl_config: OCRACLConfig, deadline: float) -> float:
        restante = deadline - time.monotonic()
        return max(0.01, min(acl_config.request_timeout_seconds, restante))

    @staticmethod
    def _com_retentativa(
        chamada: Callable[[], httpx.Response],
        acl_config: OCRACLConfig,
        deadline: float,
    ) -> httpx.Response:
        espera = RETENTATIVA_INICIAL_SEGUNDOS
        ultima: httpx.HTTPError | None = None

        for tentativa in range(acl_config.max_retries + 1):
            if time.monotonic() >= deadline:
                break
            try:
                resposta = chamada()
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                ultima = exc
            else:
                if resposta.status_code not in STATUS_RETENTAVEIS:
                    return resposta
                ultima = None
                if tentativa == acl_config.max_retries:
                    return resposta

            restante = deadline - time.monotonic()
            if restante <= 0 or tentativa == acl_config.max_retries:
                break
            time.sleep(min(espera, restante))
            espera = min(espera * 2, RETENTATIVA_MAXIMA_SEGUNDOS)

        if ultima is not None:
            raise ultima
        raise OCRACLParseError("timeout", "OCR operation exceeded its deadline")

    @staticmethod
    def _esperar_antes_do_proximo_polling(
        resposta: httpx.Response,
        espera_atual: float,
        deadline: float,
    ) -> float:
        indicado = resposta.headers.get("Retry-After", "")
        try:
            espera = float(indicado) if indicado else espera_atual
        except ValueError:
            espera = espera_atual

        espera = max(POLL_INICIAL_SEGUNDOS, min(espera, POLL_MAXIMO_SEGUNDOS))
        restante = deadline - time.monotonic()
        if restante > 0:
            time.sleep(min(espera, restante))
        return min(espera * 2, POLL_MAXIMO_SEGUNDOS)

    @staticmethod
    def _raise_for_response(
        response: httpx.Response,
        code: str,
        *,
        expected_status: int,
    ) -> None:
        if response.status_code == 401 or response.status_code == 403:
            raise OCRACLParseError("unauthorized", "OCR service rejected service credentials")
        if response.status_code >= 400:
            raise OCRACLParseError(
                ACLDocumentParser._codigo_do_corpo(response, code),
                "OCR service rejected the request",
            )
        if response.status_code != expected_status:
            raise OCRACLParseError("invalid_response", "OCR service returned an unexpected status")

    @staticmethod
    def _codigo_do_corpo(response: httpx.Response, padrao: str) -> str:
        try:
            corpo = response.json()
        except ValueError:
            return padrao
        if not isinstance(corpo, dict):
            return padrao
        codigo = corpo.get("code")
        if isinstance(codigo, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", codigo):
            return codigo.lower()
        return padrao

    @staticmethod
    def _json_object(response: httpx.Response, code: str) -> dict[str, object]:
        try:
            body = response.json()
        except ValueError as exc:
            raise OCRACLParseError(code, "OCR service returned invalid JSON") from exc
        if not isinstance(body, dict):
            raise OCRACLParseError(code, "OCR service returned an invalid response object")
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
            datetime.timezone.utc,
        )

    def get_text(self) -> str:
        return self.text

    def get_date(self) -> datetime.datetime | None:
        return self.date

    def get_archive_path(self) -> Path | None:
        return self.archive_path

    def get_thumbnail(self, document_path: Path, mime_type: str) -> Path:
        return make_thumbnail_from_pdf(self.archive_path or document_path, self.tempdir)

    def get_page_count(self, document_path: Path, mime_type: str) -> int | None:
        if self.page_count is not None:
            return self.page_count
        if mime_type == "application/pdf":
            return get_page_count_for_pdf(document_path, log=logger)
        return None

    def extract_metadata(
        self,
        document_path: Path,
        mime_type: str,
    ) -> list[MetadataEntry]:
        return []


def route_to_acl_if_eligible(
    parser_class: type,
    mime_type: str,
    *,
    allow_remote: bool,
    enabled: bool = True,
) -> type:
    """Substitute ACL only for the legacy Tesseract winner in PoC scope."""
    if not enabled or not allow_remote or mime_type not in SUPPORTED_MIME_TYPES:
        return parser_class
    from paperless.parsers.tesseract import RasterisedDocumentParser

    if isinstance(parser_class, type) and issubclass(parser_class, RasterisedDocumentParser):
        return ACLDocumentParser
    return parser_class
