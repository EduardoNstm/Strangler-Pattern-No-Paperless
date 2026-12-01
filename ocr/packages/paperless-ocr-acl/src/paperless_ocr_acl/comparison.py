"""Public shadow OCR API. The caller owns comparison and fallback decisions.

Use ``with compare_ocr(path, mime, timeout_seconds=10) as result: ...``.
Text is returned only as result data; repr and logs never include it. The PDF
exists only inside the context. Reuse operation_key/correlation_id together
when retrying an uncertain submission; each default call has a fresh identity.
"""

import asyncio
import copy
import datetime
import json
import logging
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .client import (CONTRACT_VERSION, LANGUAGE_PATTERN, SUPPORTED_MIME_TYPES,
                     OCRACLConfig, RemoteOCRClient, _validate_acl_config)
from .errors import OCRACLParseError

logger = logging.getLogger("paperless.parsing.ocr_acl")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")
TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})\Z")


def safe_identifier(value, token=""):
    return (isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None
            and (not token or token not in value))


def request_data(path, mime_type, language, produce_archive, operation_key,
                 correlation_id, config, traceparent=None):
    """Shared validation and authentication for canonical and shadow calls."""
    _validate_acl_config(config)
    if mime_type not in SUPPORTED_MIME_TYPES:
        raise OCRACLParseError("unsupported_mime", "Unsupported document MIME")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise OCRACLParseError("invalid_input", "Document cannot be read") from exc
    if size > config.max_document_bytes:
        raise OCRACLParseError("document_too_large", "Document exceeds ACL limit")
    if type(produce_archive) is not bool:
        raise OCRACLParseError("invalid_request", "produce_archive must be boolean")
    if not isinstance(language, str) or not LANGUAGE_PATTERN.fullmatch(language):
        raise OCRACLParseError("invalid_language", "Invalid OCR language")
    if not path.name or len(path.name) > 255 or any(ord(c) < 32 for c in path.name):
        raise OCRACLParseError("invalid_filename", "Invalid document filename")
    if not config.api_token:
        raise OCRACLParseError("configuration_error", "ACL token is not configured")
    if not all(safe_identifier(value, config.api_token) for value in (operation_key, correlation_id)):
        raise OCRACLParseError("invalid_request", "Invalid operation identity")
    options = {"contract_version": CONTRACT_VERSION, "mime_type": mime_type,
               "filename": path.name, "produce_archive": produce_archive,
               "ocr_mode": "AUTO", "language": language,
               "correlation_id": correlation_id, "task_id": operation_key}
    headers = {"Authorization": f"Bearer {config.api_token}",
               "Idempotency-Key": operation_key, "X-Correlation-ID": correlation_id}
    if isinstance(traceparent, str):
        match = TRACEPARENT.fullmatch(traceparent)
        if match and int(match[1], 16) and int(match[2], 16) and config.api_token not in traceparent:
            headers["traceparent"] = traceparent
    return options, headers


@dataclass(frozen=True)
class ComparisonResult:
    text: str = field(repr=False)
    date: datetime.datetime | None
    page_count: int | None
    archive_path: Path | None
    operation_key: str
    correlation_id: str
    operation_id: str | None


@contextmanager
def compare_ocr(
    document_path: Path | str,
    mime_type: str,
    *,
    timeout_seconds: float | None = None,
    language: str = "eng",
    produce_archive: bool = True,
    operation_key: str | None = None,
    correlation_id: str | None = None,
    traceparent: str | None = None,
    config: OCRACLConfig | None = None,
    temp_root: Path | str | None = None,
) -> Iterator[ComparisonResult]:
    """Run isolated remote OCR under its own deadline and temporary directory.

    Raises OCRACLParseError (including CIRCUIT_OPEN), never applies fallback.
    Remote retention remains managed by the service's durable lifecycle.
    """
    started = time.monotonic()
    config = copy.copy(config) if config is not None else OCRACLConfig()
    if timeout_seconds is not None:
        config.timeout_seconds = timeout_seconds
    _validate_acl_config(config)
    operation_key = operation_key or f"shadow-{uuid.uuid4()}"
    correlation_id = correlation_id or operation_key
    path = Path(document_path)
    options, headers = request_data(path, mime_type, language, produce_archive,
                                    operation_key, correlation_id, config, traceparent)
    context = {}
    status = "error"
    code = "internal_error"
    with tempfile.TemporaryDirectory(prefix="ocr-shadow-", dir=temp_root) as directory:
        try:
            result = asyncio.run(RemoteOCRClient(directory)._parse_remote(
                path, mime_type, options, headers, started + config.timeout_seconds,
                config, produce_archive=produce_archive, log_context=context))
            RemoteOCRClient._tempo_restante(started + config.timeout_seconds)
            status, code = "completed", None
        except OCRACLParseError as exc:
            code = exc.code
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            code = "timeout"
            raise OCRACLParseError(code, "OCR comparison timed out") from exc
        except httpx.HTTPError as exc:
            code = "transport_error"
            raise OCRACLParseError(code, "OCR comparison unavailable") from exc
        except (OSError, ValueError, TypeError) as exc:
            code = "invalid_input"
            raise OCRACLParseError(code, "OCR comparison input is invalid") from exc
        except Exception as exc:
            code = "internal_error"
            raise OCRACLParseError(code, "OCR comparison failed") from exc
        finally:
            # Do not forward arbitrary remote codes, text or response metadata.
            logger.info(json.dumps({"event": "ocr_shadow_completed",
                "correlation_id": correlation_id, "status": status,
                "error_code": code if code in {None, "timeout", "transport_error", "CIRCUIT_OPEN"} else "remote_failed",
                "duration_ms": round((time.monotonic() - started) * 1000, 2)},
                separators=(",", ":"), sort_keys=True))
        yield ComparisonResult(*result, operation_key, correlation_id,
                               context.get("operation_id"))
