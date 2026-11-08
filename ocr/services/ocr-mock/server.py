"""Dependency-free OCR contract mock for the isolated ACL PoC."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
import engine
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
OPENAPI_PATH = ROOT / "openapi.json"
ALLOWED_MIME_TYPES = {"application/pdf", "image/png", "image/jpeg"}
MAX_DOCUMENT_BYTES = int(os.getenv("OCR_MOCK_MAX_DOCUMENT_BYTES", 10 * 1024 * 1024))
RETENTION_SECONDS = int(os.getenv("OCR_MOCK_RETENTION_SECONDS", "300"))
TOKEN = os.getenv("OCR_MOCK_DEV_TOKEN", "")
logger = logging.getLogger("ocr_mock")
JOBS: dict[str, dict[str, object]] = {}
IDEMPOTENCY: dict[str, tuple[str, str]] = {}
LOCK = threading.Lock()

ERROR_CATALOG: dict[str, tuple[int, str, bool]] = {
    "unauthorized": (401, "UNAUTHORIZED", False),
    "not_found": (404, "NOT_FOUND", False),
    "idempotency_conflict": (409, "IDEMPOTENCY_CONFLICT", False),
    "request_too_large": (413, "RESOURCE_LIMIT", False),
    "document_too_large": (413, "RESOURCE_LIMIT", False),
    "unsupported_mime": (415, "UNSUPPORTED_MEDIA", False),
    "mime_mismatch": (415, "UNSUPPORTED_MEDIA", False),
    "invalid_content_length": (400, "INPUT_INVALID", False),
    "empty_request": (400, "INPUT_INVALID", False),
    "empty_document": (400, "INPUT_INVALID", False),
    "multipart_required": (400, "INPUT_INVALID", False),
    "document_and_options_required": (400, "INPUT_INVALID", False),
    "invalid_filename": (400, "INPUT_INVALID", False),
    "invalid_idempotency_key": (400, "INVALID_OPTIONS", False),
    "invalid_options_json": (400, "INVALID_OPTIONS", False),
    "unsupported_options": (400, "INVALID_OPTIONS", False),
    "unsupported_contract_version": (400, "INVALID_OPTIONS", False),
    "unsupported_mode": (400, "INVALID_OPTIONS", False),
    "invalid_produce_archive": (400, "INVALID_OPTIONS", False),
    "invalid_language": (400, "INVALID_OPTIONS", False),
    "invalid_correlation_id": (400, "INVALID_OPTIONS", False),
    "invalid_task_id": (400, "INVALID_OPTIONS", False),
    "correlation_mismatch": (400, "INVALID_OPTIONS", False),
    "input_invalid": (400, "INPUT_INVALID", False),
    "language_unavailable": (400, "LANGUAGE_UNAVAILABLE", False),
    "configuration_error": (500, "INTERNAL", False),
    "engine_failed": (500, "INTERNAL", True),
    "engine_unavailable": (503, "ENGINE_UNAVAILABLE", True),
    "deadline_exceeded": (504, "DEADLINE_EXCEEDED", True),
}
DEFAULT_ERROR = (400, "INPUT_INVALID", False)
ERROR_MESSAGES = {
    "UNAUTHORIZED": "Service credentials are missing or invalid",
    "NOT_FOUND": "The requested operation does not exist",
    "IDEMPOTENCY_CONFLICT": "Idempotency key was reused with a different request",
    "RESOURCE_LIMIT": "The request exceeds a configured limit",
    "UNSUPPORTED_MEDIA": "The document media type is outside the supported set",
    "INPUT_INVALID": "The request body could not be read",
    "INVALID_OPTIONS": "The request options are invalid",
    "LANGUAGE_UNAVAILABLE": "The requested OCR language is not available on this deployment",
    "ENGINE_UNAVAILABLE": "The OCR engine is not available on this deployment",
    "DEADLINE_EXCEEDED": "The OCR engine exceeded its time limit",
    "INTERNAL": "The service could not complete the request",
}


def _error_payload(reason: str, request_id: str, correlation_id: str) -> dict[str, object]:
    _, code, retryable = ERROR_CATALOG.get(reason, DEFAULT_ERROR)
    return {
        "code": code,
        "message": ERROR_MESSAGES.get(code, "The request could not be processed"),
        "retryable": retryable,
        "request_id": request_id,
        "correlation_id": correlation_id,
    }


def _log_event(event: str, *, level: int = logging.INFO, **fields: object) -> None:
    logger.log(
        level,
        json.dumps({"event": event, **fields}, separators=(",", ":"), sort_keys=True),
    )


def _job_fields(job: dict[str, object]) -> dict[str, object]:
    # Only scalar, approved metadata is copied, never document/text/PDF data.
    return {**job["log_context"], "status": job["result"]["status"]}


def _fail_job(operation_id: str, reason: str, duration_ms: float | None = None) -> None:
    if reason not in ERROR_CATALOG:
        reason = "engine_failed"
    fields = None
    with LOCK:
        job = JOBS.get(operation_id)
        if job is not None and job["result"]["status"] in {"accepted", "running"}:
            job["result"]["error_code"] = reason
            job["result"]["error"] = _error_payload(
                reason,
                job["request_id"],
                job["correlation_id"],
            )
            job["result"]["status"] = "failed"
            fields = _job_fields(job)
    if fields is not None:
        if duration_ms is not None:
            fields["duration_ms"] = duration_ms
        _log_event("ocr_job_failed", level=logging.ERROR, **fields, error_code=reason)


def _processar_job(
    operation_id: str,
    document: bytes,
    mime_type: str,
    language: str,
    produce_archive: bool,
    expires_at_text: str,
) -> None:
    """Roda o motor fora do ciclo da requisicao e atualiza o job no fim."""
    with LOCK:
        job = JOBS.get(operation_id)
        if job is None or job["result"]["status"] != "accepted":
            return
        job["result"]["status"] = "running"
        fields = _job_fields(job)
    _log_event("ocr_job_started", **fields)
    started = time.monotonic()
    try:
        resultado = engine.processar(document, mime_type, language)
    except engine.EngineError as exc:
        _fail_job(operation_id, exc.code, round((time.monotonic() - started) * 1000, 2))
        return
    except Exception:  # noqa: BLE001 - sanitize engine failures without traceback/content
        _fail_job(
            operation_id, "engine_failed", round((time.monotonic() - started) * 1000, 2)
        )
        return
    finally:
        del document
    duration_ms = round((time.monotonic() - started) * 1000, 2)

    artifact = {
        "id": "archive-pdf",
        "media_type": "application/pdf",
        "size_bytes": len(resultado.pdf),
        "sha256": resultado.sha256,
        "expires_at": expires_at_text,
    }
    with LOCK:
        job = JOBS.get(operation_id)
        if job is None:
            return
        if produce_archive:
            job["pdf"] = resultado.pdf
        job["result"]["text"] = resultado.text
        if resultado.page_count is not None:
            job["result"]["page_count"] = resultado.page_count
        job["result"]["artifacts"] = [artifact] if produce_archive else []
        job["result"]["status"] = "completed"
        job["log_context"]["output_bytes"] = len(resultado.pdf)
        if resultado.page_count is not None:
            job["log_context"]["page_count"] = resultado.page_count
        fields = _job_fields(job)
    fields["duration_ms"] = duration_ms
    _log_event("ocr_job_completed", **fields)


PDF_ARTIFACT = engine.PDF_MOCK
PDF_SHA256 = hashlib.sha256(PDF_ARTIFACT).hexdigest()


def _json_bytes(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


def _cleanup_expired_locked() -> list[dict[str, object]]:
    now = time.time()
    expired = [
        operation_id
        for operation_id, job in JOBS.items()
        if float(job["expires_at_epoch"]) <= now
    ]
    events = []
    for operation_id in expired:
        job = JOBS.pop(operation_id)
        events.append({**_job_fields(job), "status": "expired"})
    for key, (_, operation_id) in list(IDEMPOTENCY.items()):
        if operation_id not in JOBS:
            del IDEMPOTENCY[key]
    return events


def _log_expired(events: list[dict[str, object]]) -> None:
    for fields in events:
        _log_event("ocr_job_expired", **fields)


def _valid_identifier(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 200
        and all(char.isprintable() for char in value)
    )


class OCRMockHandler(BaseHTTPRequestHandler):
    server_version = "OCRMock/1.0"
    sys_version = ""

    def log_message(self, format: str, *args: object) -> None:
        # BaseHTTPRequestHandler error messages can contain request data.
        pass

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if str(code).isdigit():
            self._http_status = int(code)

    def _log_http_access(self) -> None:
        # Ignore raw access/error messages, URLs and unvalidated header values.
        path = getattr(self, "path", "").split("?", 1)[0]
        parts = path.strip("/").split("/")
        route = (
            path if path in {"/health", "/openapi.json", "/v1/ocr-jobs"} else "unknown"
        )
        if parts[:2] == ["v1", "ocr-jobs"]:
            if len(parts) == 3:
                route = "/v1/ocr-jobs/{operation_id}"
            elif len(parts) == 5 and parts[3] == "artifacts":
                route = "/v1/ocr-jobs/{operation_id}/artifacts/{id}"
        fields = {
            **self._log_context,
            "route": route,
            "duration_ms": round((time.monotonic() - self._request_started) * 1000, 2),
        }
        fields["status"] = self._http_status
        if self._error_code is not None:
            fields["error_code"] = self._error_code
        _log_event("http_access", **fields)

    def handle_one_request(self) -> None:
        self._request_started = time.monotonic()
        self._error_code: str | None = None
        self._http_status: int | None = None
        self._log_context: dict[str, object] = {}
        try:
            super().handle_one_request()
        finally:
            if self._http_status is not None:
                self._log_http_access()

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        error = payload.get("error_code") or payload.get("error")
        if isinstance(error, str):
            self._error_code = error
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, reason: str) -> None:
        status, _, _ = ERROR_CATALOG.get(reason, DEFAULT_ERROR)
        self._send_json(
            status,
            {
                **_error_payload(reason, str(uuid.uuid4()), self.headers.get("X-Correlation-ID", "")),
                "error": reason,
            },
        )

    def _authorized(self) -> bool:
        presented = self.headers.get("Authorization", "")
        expected = f"Bearer {TOKEN}"
        return bool(TOKEN) and hmac.compare_digest(
            presented.encode("utf-8"), expected.encode("utf-8")
        )

    def _discard_rejected_upload(self) -> None:
        # A close with unread multipart bytes can reset TCP while HTTPX is
        # still uploading, hiding the 401 behind a retryable transport error.
        # Send the refusal first, then drain raw bytes without parsing them.
        # Bound both bytes and total time even for an unauthenticated caller.
        try:
            remaining = min(
                max(0, int(self.headers.get("Content-Length", "0"))),
                MAX_DOCUMENT_BYTES + 64 * 1024,
            )
        except ValueError:
            return
        deadline = time.monotonic() + 1.0
        previous_timeout = self.connection.gettimeout()
        try:
            while remaining:
                budget = deadline - time.monotonic()
                if budget <= 0:
                    break
                self.connection.settimeout(budget)
                chunk = self.rfile.read1(min(remaining, 64 * 1024))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass
        finally:
            self.connection.settimeout(previous_timeout)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            health = engine.verificar_prontidao()
            self._send_json(200 if health.ready else 503, health.payload())
            return
        if self.path == "/openapi.json":
            payload = OPENAPI_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if not self._authorized():
            self._send_error("unauthorized")
            return
        parts = [unquote(part) for part in self.path.split("?")[0].strip("/").split("/")]
        if len(parts) == 3 and parts[:2] == ["v1", "ocr-jobs"]:
            with LOCK:
                expired = _cleanup_expired_locked()
                job = JOBS.get(parts[2])
                if job is not None:
                    result = dict(job["result"])
                    self._log_context = dict(job["log_context"])
            _log_expired(expired)
            if job is None:
                self._send_error("not_found")
            else:
                self._send_json(200, result)
            return
        if (
            len(parts) == 5
            and parts[:2] == ["v1", "ocr-jobs"]
            and parts[3] == "artifacts"
        ):
            with LOCK:
                expired = _cleanup_expired_locked()
                job = JOBS.get(parts[2])
                if job is not None:
                    self._log_context = dict(job["log_context"])
            _log_expired(expired)
            if (
                job is None
                or parts[4] != "archive-pdf"
                or not job["produce_archive"]
                or job["result"]["status"] != "completed"
            ):
                self._send_error("not_found")
                return
            pdf = job["pdf"]
            artefato = job["result"]["artifacts"][0]
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(pdf)))
            self.send_header("Digest", f"sha-256={artefato['sha256']}")
            self.end_headers()
            self.wfile.write(pdf)
            return
        self._send_error("not_found")

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/ocr-jobs":
            self._send_error("not_found")
            return
        if not self._authorized():
            self._send_error("unauthorized")
            self._discard_rejected_upload()
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_error("invalid_content_length")
            return
        if content_length <= 0:
            self._send_error("empty_request")
            return
        if content_length > MAX_DOCUMENT_BYTES + 64 * 1024:
            self._send_error("request_too_large")
            return
        body = self.rfile.read(content_length)
        try:
            document, document_mime, options = self._parse_multipart(body)
            del body
            self._validate_request(document, document_mime, options)
        except ValueError as exc:
            self._send_error(str(exc))
            return

        idempotency_key = self.headers.get("Idempotency-Key", "")
        correlation_id = options["correlation_id"]
        header_correlation = self.headers.get("X-Correlation-ID")
        if header_correlation is not None and header_correlation != correlation_id:
            self._send_error("correlation_mismatch")
            return
        self._log_context = {
            "correlation_id": correlation_id,
            "task_id": options["task_id"],
        }
        if not idempotency_key or len(idempotency_key) > 200:
            self._send_error("invalid_idempotency_key")
            return
        document_hash = hashlib.sha256(document).hexdigest()
        fingerprint = hashlib.sha256(
            document_hash.encode() + b"\0" + _json_bytes(options),
        ).hexdigest()
        conflict = False
        is_new = False
        # Version discovery must never run while holding the job lock.
        engine_name = engine.nome_do_motor()
        engine_version = engine.versao_do_motor()
        with LOCK:
            expired = _cleanup_expired_locked()
            previous = IDEMPOTENCY.get(idempotency_key)
            if previous and previous[0] != fingerprint:
                conflict = True
            elif previous:
                operation_id = previous[1]
            else:
                is_new = True
                operation_id = str(uuid.uuid4())
                expires_at = datetime.now(timezone.utc) + timedelta(
                    seconds=RETENTION_SECONDS,
                )
                expires_at_text = expires_at.isoformat().replace("+00:00", "Z")
                JOBS[operation_id] = {
                    "result": {
                        "contract_version": "1",
                        "operation_id": operation_id,
                        "status": "accepted",
                        "expires_at": expires_at_text,
                        "engine": engine_name,
                        "warnings": [],
                        "artifacts": [],
                    },
                    "produce_archive": options["produce_archive"],
                    "request_id": correlation_id or operation_id,
                    "correlation_id": correlation_id,
                    "expires_at": expires_at_text,
                    "expires_at_epoch": expires_at.timestamp(),
                    "log_context": {
                        "operation_id": operation_id,
                        "task_id": options["task_id"],
                        "correlation_id": correlation_id,
                        "engine": engine_name,
                        "mime_type": document_mime,
                        "input_bytes": len(document),
                    },
                }
                if engine_version is not None:
                    JOBS[operation_id]["result"]["engine_version"] = engine_version
                    JOBS[operation_id]["log_context"]["engine_version"] = engine_version
                IDEMPOTENCY[idempotency_key] = (fingerprint, operation_id)
            if not conflict:
                job = JOBS[operation_id]
                fields = _job_fields(job)
                self._log_context = dict(job["log_context"])
                accepted = {
                    "contract_version": "1",
                    "operation_id": operation_id,
                    "status": "accepted",
                    "request_id": job["request_id"],
                    "expires_at": job["expires_at"],
                }
        _log_expired(expired)
        if conflict:
            self._send_error("idempotency_conflict")
            return
        _log_event("ocr_job_accepted" if is_new else "ocr_job_reused", **fields)
        if is_new:
            try:
                threading.Thread(
                    target=_processar_job,
                    args=(
                        operation_id,
                        document,
                        document_mime,
                        str(options["language"]),
                        bool(options["produce_archive"]),
                        expires_at_text,
                    ),
                    daemon=True,
                ).start()
            except RuntimeError:
                _fail_job(operation_id, "engine_failed")
        self._send_json(202, accepted)

    def _parse_multipart(
        self,
        body: bytes,
    ) -> tuple[bytes, str, dict[str, object]]:
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("multipart/form-data;"):
            raise ValueError("multipart_required")
        message = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
            + body,
        )
        # The email parser tolerates a missing closing boundary. Such a body is
        # not a complete HTTP upload and must not create an OCR operation.
        if not message.is_multipart() or any(part.defects for part in message.walk()):
            raise ValueError("document_and_options_required")
        document: bytes | None = None
        document_mime: str | None = None
        options: dict[str, object] | None = None
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            value = part.get_payload(decode=True) or b""
            if name == "document":
                document = value
                document_mime = part.get_content_type()
            elif name == "options":
                try:
                    parsed = json.loads(value)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ValueError("invalid_options_json") from exc
                if isinstance(parsed, dict):
                    options = parsed
        if document is None or document_mime is None or options is None:
            raise ValueError("document_and_options_required")
        return document, document_mime, options

    def _validate_request(
        self,
        document: bytes,
        document_mime: str,
        options: dict[str, object],
    ) -> None:
        expected_options = {
            "contract_version",
            "mime_type",
            "filename",
            "produce_archive",
            "ocr_mode",
            "language",
            "correlation_id",
            "task_id",
        }
        if set(options) != expected_options:
            raise ValueError("unsupported_options")
        if not document:
            raise ValueError("empty_document")
        if len(document) > MAX_DOCUMENT_BYTES:
            raise ValueError("document_too_large")
        if options.get("contract_version") != "1":
            raise ValueError("unsupported_contract_version")
        if options.get("mime_type") not in ALLOWED_MIME_TYPES:
            raise ValueError("unsupported_mime")
        if document_mime != options["mime_type"]:
            raise ValueError("mime_mismatch")
        if options.get("ocr_mode") != "AUTO":
            raise ValueError("unsupported_mode")
        if not isinstance(options.get("produce_archive"), bool):
            raise ValueError("invalid_produce_archive")
        language = options.get("language")
        if (
            not isinstance(language, str)
            or not language
            or len(language) > 64
            or not all(char.isalnum() or char in "_+-" for char in language)
        ):
            raise ValueError("invalid_language")
        filename = options.get("filename")
        if (
            not isinstance(filename, str)
            or not filename
            or len(filename) > 255
            or "/" in filename
            or "\\" in filename
            or any(ord(char) < 32 for char in filename)
        ):
            raise ValueError("invalid_filename")
        for key in ("correlation_id", "task_id"):
            value = options.get(key)
            if not _valid_identifier(value):
                raise ValueError(f"invalid_{key}")


def main() -> None:
    if not TOKEN:
        raise SystemExit("OCR_MOCK_DEV_TOKEN must be set")
    if MAX_DOCUMENT_BYTES <= 0 or RETENTION_SECONDS <= 0:
        raise SystemExit("Mock document limit and retention must be positive")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    health = engine.verificar_prontidao()
    server = ThreadingHTTPServer(
        ("0.0.0.0", int(os.getenv("OCR_MOCK_PORT", "8080"))), OCRMockHandler
    )
    _log_event("server_started", port=server.server_port, **health.payload())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
