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
    "input_invalid": (400, "INPUT_INVALID", False),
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
    "ENGINE_UNAVAILABLE": "The OCR engine is not available on this deployment",
    "DEADLINE_EXCEEDED": "The OCR engine exceeded its time limit",
    "INTERNAL": "The service could not complete the request",
}


def _processar_job(
    operation_id: str,
    document: bytes,
    mime_type: str,
    language: str,
    produce_archive: bool,
    expires_at_text: str,
) -> None:
    """Roda o motor fora do ciclo da requisicao e atualiza o job no fim."""
    try:
        texto, pdf, pdf_sha256 = engine.processar(document, mime_type, language)
    except engine.EngineError as exc:
        with LOCK:
            job = JOBS.get(operation_id)
            if job is not None:
                job["result"]["status"] = "failed"
                job["result"]["error_code"] = exc.code
        return
    except Exception:
        logger.exception("falha inesperada no motor de OCR")
        with LOCK:
            job = JOBS.get(operation_id)
            if job is not None:
                job["result"]["status"] = "failed"
                job["result"]["error_code"] = "engine_failed"
        return

    artifact = {
        "id": "archive-pdf",
        "media_type": "application/pdf",
        "size_bytes": len(pdf),
        "sha256": pdf_sha256,
        "expires_at": expires_at_text,
    }
    with LOCK:
        job = JOBS.get(operation_id)
        if job is None:
            return
        job["pdf"] = pdf
        job["result"]["status"] = "completed"
        job["result"]["text"] = texto
        job["result"]["artifacts"] = [artifact] if produce_archive else []


PDF_ARTIFACT = engine.PDF_MOCK
PDF_SHA256 = hashlib.sha256(PDF_ARTIFACT).hexdigest()


def _json_bytes(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


def _cleanup_expired_locked() -> None:
    now = time.time()
    expired = [
        operation_id
        for operation_id, job in JOBS.items()
        if float(job["expires_at_epoch"]) <= now
    ]
    for operation_id in expired:
        del JOBS[operation_id]
    for key, (_, operation_id) in list(IDEMPOTENCY.items()):
        if operation_id not in JOBS:
            del IDEMPOTENCY[key]


class OCRMockHandler(BaseHTTPRequestHandler):
    server_version = "OCRMock/1.0"
    sys_version = ""

    def log_message(self, format: str, *args: object) -> None:
        # The standard access log can include request data; keep only route/status.
        logger.info(
            json.dumps(
                {
                    "event": "http_access",
                    "status": int(args[1]) if len(args) > 1 and str(args[1]).isdigit() else None,
                    "route": self.path.split("?", 1)[0],
                    "correlation_id": self.headers.get("X-Correlation-ID"),
                    "duration_ms": round((time.monotonic() - self._request_started) * 1000, 2),
                    "error_code": getattr(self, "_error_code", None),
                },
                separators=(",", ":"),
            ),
        )

    def __init__(self, *args: object, **kwargs: object) -> None:
        self._request_started = time.monotonic()
        self._error_code: str | None = None
        super().__init__(*args, **kwargs)

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        error = payload.get("error")
        if isinstance(error, str):
            self._error_code = error
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, reason: str) -> None:
        status, code, retryable = ERROR_CATALOG.get(reason, DEFAULT_ERROR)
        self._send_json(
            status,
            {
                "code": code,
                "message": ERROR_MESSAGES.get(code, "The request could not be processed"),
                "retryable": retryable,
                "request_id": str(uuid.uuid4()),
                "correlation_id": self.headers.get("X-Correlation-ID", ""),
                "error": reason,
            },
        )

    def _authorized(self) -> bool:
        presented = self.headers.get("Authorization", "")
        expected = f"Bearer {TOKEN}"
        return bool(TOKEN) and hmac.compare_digest(presented, expected)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send_json(200, {"status": "ok"})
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
                _cleanup_expired_locked()
                job = JOBS.get(parts[2])
            if job is None:
                self._send_error("not_found")
            else:
                self._send_json(200, job["result"])
            return
        if (
            len(parts) == 5
            and parts[:2] == ["v1", "ocr-jobs"]
            and parts[3] == "artifacts"
        ):
            with LOCK:
                _cleanup_expired_locked()
                job = JOBS.get(parts[2])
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
            self._validate_request(document, document_mime, options)
        except ValueError as exc:
            self._send_error(str(exc))
            return

        idempotency_key = self.headers.get("Idempotency-Key", "")
        correlation_id = self.headers.get("X-Correlation-ID", "")
        if not idempotency_key or len(idempotency_key) > 200:
            self._send_error("invalid_idempotency_key")
            return
        document_hash = hashlib.sha256(document).hexdigest()
        fingerprint = hashlib.sha256(
            document_hash.encode() + b"\0" + _json_bytes(options),
        ).hexdigest()
        conflict = False
        with LOCK:
            _cleanup_expired_locked()
            previous = IDEMPOTENCY.get(idempotency_key)
            if previous and previous[0] != fingerprint:
                conflict = True
            elif previous:
                operation_id = previous[1]
            else:
                operation_id = str(uuid.uuid4())
                expires_at = datetime.now(timezone.utc) + timedelta(
                    seconds=RETENTION_SECONDS,
                )
                expires_at_text = expires_at.isoformat().replace("+00:00", "Z")
                JOBS[operation_id] = {
                    "result": {
                        "contract_version": "1",
                        "operation_id": operation_id,
                        "status": "running",
                        "expires_at": expires_at_text,
                        "engine": engine.nome_do_motor(),
                        "engine_version": engine.versao_do_motor(),
                        "warnings": [],
                        "artifacts": [],
                    },
                    "produce_archive": options["produce_archive"],
                    "expires_at": expires_at_text,
                    "expires_at_epoch": expires_at.timestamp(),
                    "pdf": b"",
                }
                IDEMPOTENCY[idempotency_key] = (fingerprint, operation_id)
                threading.Thread(
                    target=_processar_job,
                    args=(
                        operation_id,
                        document,
                        document_mime,
                        str(options.get("language", "")),
                        bool(options["produce_archive"]),
                        expires_at_text,
                    ),
                    daemon=True,
                ).start()
        if conflict:
            self._send_error("idempotency_conflict")
            return
        self._send_json(
            202,
            {
                "contract_version": "1",
                "operation_id": operation_id,
                "status": "accepted",
                "request_id": correlation_id or operation_id,
                "expires_at": JOBS[operation_id]["expires_at"],
            },
        )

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
            if not isinstance(value, str) or not value or len(value) > 200:
                raise ValueError(f"invalid_{key}")


def main() -> None:
    if not TOKEN:
        raise SystemExit("OCR_MOCK_DEV_TOKEN must be set")
    if MAX_DOCUMENT_BYTES <= 0 or RETENTION_SECONDS <= 0:
        raise SystemExit("Mock document limit and retention must be positive")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    server = ThreadingHTTPServer(("0.0.0.0", int(os.getenv("OCR_MOCK_PORT", "8080"))), OCRMockHandler)
    logger.info(json.dumps({"event": "server_started", "port": server.server_port}))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
