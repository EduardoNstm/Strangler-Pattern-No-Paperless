"""Dependency-free OCR contract mock for the isolated ACL PoC."""

from __future__ import annotations

import hashlib
import copy
import hmac
import io
import json
import logging
import math
import os
import select
import signal
import socket
import sqlite3
import tempfile
import threading
import time
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from email import policy
from email.parser import BytesParser
from concurrent.futures import ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer as StandardHTTPServer
import engine
from processes import Supervisor
from storage import JobStore
from observability import METRICS, CURRENT_TRACE, Trace, identifier, log_span, span
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
OPENAPI_PATH = ROOT / "openapi.json"
ALLOWED_MIME_TYPES = {"application/pdf", "image/png", "image/jpeg"}
MAX_DOCUMENT_BYTES = int(os.getenv("OCR_MOCK_MAX_DOCUMENT_BYTES", 10 * 1024 * 1024))
RETENTION_SECONDS = int(os.getenv("OCR_MOCK_RETENTION_SECONDS", "300"))
MAX_WORKERS = int(os.getenv("OCR_MOCK_MAX_WORKERS", "2"))
MAX_QUEUE = int(os.getenv("OCR_MOCK_MAX_QUEUE", "2"))
MAX_HTTP_CONNECTIONS = int(os.getenv("OCR_MOCK_MAX_HTTP_CONNECTIONS", "16"))
MAX_RETAINED_JOBS = int(os.getenv("OCR_MOCK_MAX_RETAINED_JOBS", "128"))
MAX_RETAINED_BYTES = int(os.getenv("OCR_MOCK_MAX_RETAINED_BYTES", 256 * 1024 * 1024))
CLEANUP_INTERVAL_SECONDS = float(os.getenv("OCR_MOCK_CLEANUP_INTERVAL_SECONDS", "1"))
UPLOAD_TIMEOUT_SECONDS = float(os.getenv("OCR_MOCK_UPLOAD_TIMEOUT_SECONDS", "15"))
SHUTDOWN_SECONDS = float(os.getenv("OCR_MOCK_SHUTDOWN_SECONDS", "10"))
RETRY_AFTER_SECONDS = int(os.getenv("OCR_MOCK_RETRY_AFTER_SECONDS", "1"))
TOKEN = os.getenv("OCR_MOCK_DEV_TOKEN", "")
MONITORING_TOKEN = os.getenv("OCR_MONITORING_TOKEN", "")
logger = logging.getLogger("ocr_mock")
DATA_DIR = os.getenv("OCR_MOCK_DATA_DIR", str(ROOT / "data"))
LOCK = threading.Lock()
JOB_METADATA_BYTES = 65536  # Conservative charge for dictionaries, keys and log metadata.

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
    "capacity_exhausted": (503, "ENGINE_UNAVAILABLE", True),
    "service_stopping": (503, "ENGINE_UNAVAILABLE", True),
    "artifact_too_large": (413, "RESOURCE_LIMIT", False),
    "cancelled": (409, "CANCELLED", False),
    "service_interrupted": (500, "INTERRUPTED", True),
    "storage_error": (503, "STORAGE_ERROR", True),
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
    "CANCELLED": "The OCR operation was cancelled",
    "INTERRUPTED": "The OCR operation was interrupted by a service restart",
    "STORAGE_ERROR": "The service could not persist or verify operation data",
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
    for name in ("correlation_id", "task_id"):
        if name in fields:
            fields[name] = identifier(fields[name], (TOKEN, MONITORING_TOKEN))
    trace = CURRENT_TRACE.get()
    if trace:
        fields.update(trace.fields())
    logger.log(
        level,
        json.dumps({"event": event, **fields}, separators=(",", ":"), sort_keys=True),
    )


def _job_fields(job: dict[str, object]) -> dict[str, object]:
    # Only scalar, approved metadata is copied, never document/text/PDF data.
    return {**job["log_context"], "status": job["result"]["status"]}


def _finish_locked(runtime, job):
    # Guarantee terminal retention without shortening the expiry already sent.
    expiry = max(datetime.now(timezone.utc) + timedelta(seconds=RETENTION_SECONDS),
                 datetime.fromtimestamp(job["expires_at_epoch"], timezone.utc))
    job["expires_at_epoch"] = expiry.timestamp()
    job["result"]["expires_at"] = expiry.isoformat().replace("+00:00", "Z")
    for artifact in job["result"].get("artifacts", []):
        artifact["expires_at"] = job["result"]["expires_at"]
    job["retained_bytes"] = (len(_json_bytes(job["result"])) + job["input"]["size_bytes"]
                             + job.get("archive", {}).get("size_bytes", 0) + JOB_METADATA_BYTES)
    job["capacity_bytes"] = (runtime.reservation_bytes if job["result"]["operation_id"] in runtime.active
                             else job["retained_bytes"])


class Cancellation:
    def __init__(self, *events):
        self.events = events

    def is_set(self):
        return any(event.is_set() for event in self.events)


class JobRuntime:
    """Bounded execution backed by a private, exclusively owned store."""

    def __init__(self, data_dir=None):
        self.store = JobStore(data_dir or DATA_DIR)
        try:
            self.store.recover_deletions()
            self.jobs, self.idempotency = self.store.load()
        except BaseException:
            self.store.close()
            raise
        self.executor = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="ocr-job")
        self.supervisor = Supervisor()
        self.cancel = threading.Event()
        self.stop_cleanup = threading.Event()
        self.accepting = True
        self.closed = False
        self.inflight = 0
        self.pending = 0
        self.replay_uploads = 0
        self.futures = set()
        self.active = set()
        self.busy = set()
        self.readers = {}
        self.storage_ready_until = 0.0
        self.storage_ready = False
        self.cancellations = {}
        self.future_lock = threading.Lock()
        self.reservation_bytes = (MAX_DOCUMENT_BYTES + engine.MAX_ARTIFACT_BYTES
                                  + 6 * engine.MAX_TEXT_BYTES + 2 * JOB_METADATA_BYTES)
        try:
            self._recover()
        except BaseException:
            METRICS.failure("recovery")
            self.executor.shutdown(wait=True, cancel_futures=True)
            self.supervisor.stop()
            self.store.close()
            raise
        self.janitor = threading.Thread(target=self._janitor, name="ocr-expiry", daemon=True)
        self.janitor.start()

    def _recover(self):
        with LOCK:
            _cleanup_expired_locked(self)
        for operation, job in self.jobs.items():
            status = job["result"]["status"]
            METRICS.recovery(status)
            if status == "running":
                _fail_job(self, operation, "service_interrupted")
            elif status == "accepted":
                # Recovery preserves the original wall-clock deadline.
                try:
                    self.store.verify(operation, job["input"])
                except OSError:
                    METRICS.failure("recovery")
                    _fail_job(self, operation, "storage_error")
                else:
                    job["capacity_bytes"] = self.reservation_bytes
            elif status == "completed" and job.get("archive"):
                try:
                    self.store.verify(operation, job["archive"])
                except OSError:
                    METRICS.failure("recovery")
                    _invalidate_completed(self, operation)
            if job["result"]["status"] != "completed":
                self.store.path(operation, "archive.pdf").unlink(missing_ok=True)
            self.store.path(operation, "archive.pdf.tmp").unlink(missing_ok=True)
            if job["result"]["status"] in {"completed", "failed", "cancelled"}:
                # Release reservations left behind by a crash after terminal
                # commit but before the worker's final bookkeeping.
                if job["capacity_bytes"] != job["retained_bytes"]:
                    job["capacity_bytes"] = job["retained_bytes"]
                    self.store.save(job)
        with LOCK:
            _cleanup_expired_locked(self)
            self._dispatch_recovered_locked()

    def reserve(self, key):
        with LOCK:
            expired = _cleanup_expired_locked(self)
            reason = None
            replay = None
            if not self.accepting:
                reason = "service_stopping"
            elif key in self.idempotency:
                replay = self.idempotency[key][1]
                self.readers[replay] = self.readers.get(replay, 0) + 1
                self.replay_uploads += 1
            elif (self.inflight >= MAX_WORKERS + MAX_QUEUE
                  or any(job["result"]["status"] == "accepted" and op not in self.active
                         for op, job in self.jobs.items())
                  or len(self.jobs) + self.pending >= MAX_RETAINED_JOBS
                  or sum(job["capacity_bytes"] for job in self.jobs.values())
                  + (self.pending + 1) * self.reservation_bytes > MAX_RETAINED_BYTES):
                reason = "capacity_exhausted"
            else:
                self.inflight += 1
                self.pending += 1
        _log_expired(expired)
        return reason, replay

    def release(self, replay):
        with LOCK:
            if replay is not None:
                self.readers[replay] -= 1
                self.replay_uploads -= 1
            else:
                self.pending -= 1
                self.inflight -= 1

    def submit_locked(self, operation_id, ready=None):
        if not self.accepting:
            raise RuntimeError("service_stopping")
        self.active.add(operation_id)
        self.cancellations[operation_id] = threading.Event()
        try:
            future = self.executor.submit(self._work, operation_id, ready)
        except Exception:
            self.active.remove(operation_id)
            self.cancellations.pop(operation_id, None)
            raise
        with self.future_lock:
            self.futures.add(future)
        future.add_done_callback(lambda done: self._forget_future(done, operation_id))

    def _dispatch_recovered_locked(self):
        if not self.accepting:
            return
        for operation, job in self.jobs.items():
            if self.inflight >= MAX_WORKERS + MAX_QUEUE:
                break
            if job["result"]["status"] == "accepted" and operation not in self.active:
                try:
                    self.submit_locked(operation)
                except RuntimeError:
                    return  # Keep the durable backlog for the next dispatch pass.
                self.inflight += 1

    def _forget_future(self, future, operation_id):
        if future.cancelled():
            # Queued accepted jobs stay durable for the next coordinator.
            with LOCK:
                self.active.discard(operation_id)
                self.cancellations.pop(operation_id, None)
                self.inflight -= 1
        with self.future_lock:
            self.futures.discard(future)

    def _work(self, operation_id, ready=None):
        try:
            if ready is not None:
                ready.wait()
            job = self.jobs[operation_id]
            with LOCK:
                self.busy.add(operation_id)
            deadline = time.monotonic() + max(0, job["deadline_at"] - time.time())
            cancellation = Cancellation(self.cancel, self.cancellations[operation_id])
            with span("ocr.queue", job.get("traceparent")) as trace:
                _log_event("ocr_job_dequeued", **_job_fields(job),
                           queue_ms=max(0, (time.time() - job.get("queued_at", time.time())) * 1000))
            with span("ocr.execute", trace.traceparent), engine.execution(deadline, cancellation, self.supervisor):
                _processar_job(self, operation_id)
        except Exception:
            _fail_job(self, operation_id, "engine_failed")
        finally:
            with LOCK:
                self.active.discard(operation_id)
                self.busy.discard(operation_id)
                self.cancellations.pop(operation_id, None)
                self.inflight -= 1
                job = self.jobs.get(operation_id)
                if job and job["result"]["status"] in {"completed", "failed", "cancelled"}:
                    if job["result"]["status"] != "completed":
                        for name in ("archive.pdf", "archive.pdf.tmp"):
                            self.store.path(operation_id, name).unlink(missing_ok=True)
                    updated = copy.deepcopy(job)
                    _finish_locked(self, updated)
                    self.store.save(updated)
                    job.update(updated)
                self._dispatch_recovered_locked()
            _log_event("ocr_capacity", **self.snapshot())

    def _janitor(self):
        while not self.stop_cleanup.wait(CLEANUP_INTERVAL_SECONDS):
            try:
                with LOCK:
                    expired = _cleanup_expired_locked(self)
                    self._dispatch_recovered_locked()
                _log_expired(expired)
                if expired:
                    _log_event("ocr_capacity", **self.snapshot())
            except (OSError, sqlite3.Error):
                _log_event("ocr_storage_failed", level=logging.ERROR)

    def close(self):
        if self.closed:
            return
        with LOCK:
            self.accepting = False
        self.stop_cleanup.set()
        self.janitor.join(timeout=2)
        with self.future_lock:
            futures = list(self.futures)
        _, unfinished = wait(futures, timeout=SHUTDOWN_SECONDS)
        if unfinished:
            self.cancel.set()
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.supervisor.stop()
        _, unfinished = wait([future for future in futures if not future.done()], timeout=2)
        if unfinished:
            # Keep exclusive ownership if a non-cooperative worker still lives.
            raise RuntimeError("OCR workers did not stop; storage ownership retained")
        self.executor.shutdown(wait=True)
        with LOCK:
            self.store.close()
            self.closed = True

    def snapshot(self):
        with LOCK:
            busy = len(self.busy)
            queued = sum(job["result"]["status"] == "accepted" for job in self.jobs.values())
            reserved = sum(job["capacity_bytes"] for job in self.jobs.values()) + self.pending * self.reservation_bytes
            saturation = max(self.inflight / (MAX_WORKERS + MAX_QUEUE),
                             (len(self.jobs) + self.pending) / MAX_RETAINED_JOBS,
                             reserved / MAX_RETAINED_BYTES)
            return {"inflight": self.inflight, "pending_uploads": self.pending,
                    "workers_busy": busy, "queue_depth": queued,
                    "saturation": saturation,
                    "replay_uploads": self.replay_uploads,
                    "retained_jobs": len(self.jobs),
                    "retained_bytes": sum(job.get("retained_bytes", 0) for job in self.jobs.values()),
                    "reserved_bytes": sum(job["capacity_bytes"] for job in self.jobs.values())
                    + self.pending * self.reservation_bytes,
                    "max_workers": MAX_WORKERS, "max_queue": MAX_QUEUE,
                    "max_retained_jobs": MAX_RETAINED_JOBS,
                    "max_retained_bytes": MAX_RETAINED_BYTES}

    def ready(self):
        with LOCK:
            if not self.accepting or self.closed:
                return False
            if time.monotonic() >= self.storage_ready_until:
                try:
                    self.store.probe()
                    self.storage_ready = True
                except (OSError, sqlite3.Error):
                    self.storage_ready = False
                self.storage_ready_until = time.monotonic() + 2.0
            return self.storage_ready


def _terminal_locked(runtime, job, status, reason=None):
    previous_status = job["result"]["status"]
    updated = copy.deepcopy(job)
    updated["result"]["status"] = status
    if reason:
        updated["result"].pop("text", None)
        updated["result"].pop("page_count", None)
        updated["result"]["artifacts"] = []
        updated.pop("archive", None)
        updated["result"]["error_code"] = reason
        updated["result"]["error"] = _error_payload(reason, job["request_id"], job["correlation_id"])
    _finish_locked(runtime, updated)
    runtime.store.save(updated)
    job.update(updated)
    if previous_status != status:
        METRICS.job(status)


def _invalidate_completed(runtime, operation_id):
    with LOCK:
        _terminal_locked(runtime, runtime.jobs[operation_id], "failed", "storage_error")


def _fail_job(runtime, operation_id: str, reason: str, duration_ms: float | None = None) -> None:
    if reason not in ERROR_CATALOG:
        reason = "engine_failed"
    fields = None
    with LOCK:
        job = runtime.jobs.get(operation_id)
        if job is not None and job["result"]["status"] in {"accepted", "running"}:
            _terminal_locked(runtime, job, "failed", reason)
            fields = _job_fields(job)
    if fields is not None:
        if duration_ms is not None:
            fields["duration_ms"] = duration_ms
        _log_event("ocr_job_failed", level=logging.ERROR, **fields, error_code=reason)


def _processar_job(runtime, operation_id: str) -> None:
    """Persist running before invoking the engine, and completed after files."""
    with LOCK:
        job = runtime.jobs.get(operation_id)
        if job is None or job["result"]["status"] != "accepted":
            return
        updated = copy.deepcopy(job)
        updated["result"]["status"] = "running"
        runtime.store.save(updated)
        job.update(updated)
        fields = _job_fields(job)
    _log_event("ocr_job_started", **fields)
    started = time.monotonic()
    try:
        engine._remaining()
        document = runtime.store.verify(operation_id, job["input"])
        with span("ocr.engine"):
            resultado = engine.processar(document, job["mime_type"], job["language"])
        engine._remaining()
        if (len(resultado.pdf) > engine.MAX_ARTIFACT_BYTES
                or len(resultado.text.encode("utf-8")) > engine.MAX_TEXT_BYTES):
            raise engine.EngineError("artifact_too_large")
        archive = None
        if job["produce_archive"]:
            archive = runtime.store.write(operation_id, "archive.pdf", [resultado.pdf])
        engine._remaining()
        with LOCK:
            # Cancellation wins over an engine that returns after cancellation.
            if job["result"]["status"] != "running":
                return
            updated = copy.deepcopy(job)
            if archive:
                updated["archive"] = archive
            updated["result"]["text"] = resultado.text
            if resultado.page_count is not None:
                updated["result"]["page_count"] = resultado.page_count
            updated["result"]["artifacts"] = [{
                "id": "archive-pdf", "media_type": "application/pdf",
                "size_bytes": archive["size_bytes"], "sha256": archive["sha256"],
                "expires_at": job["result"]["expires_at"],
            }] if archive else []
            updated["result"]["status"] = "completed"
            updated["log_context"]["output_bytes"] = len(resultado.pdf)
            if resultado.page_count is not None:
                updated["log_context"]["page_count"] = resultado.page_count
            _finish_locked(runtime, updated)
            runtime.store.save(updated)
            job.update(updated)
            METRICS.job("completed")
            if resultado.page_count is not None:
                METRICS.observe("pages", resultado.page_count)
            fields = _job_fields(job)
    except engine.EngineError as exc:
        _fail_job(runtime, operation_id, exc.code, round((time.monotonic() - started) * 1000, 2))
        return
    except (OSError, sqlite3.Error):
        _fail_job(runtime, operation_id, "storage_error")
        return
    except Exception:
        _fail_job(runtime, operation_id, "engine_failed", round((time.monotonic() - started) * 1000, 2))
        return
    finally:
        METRICS.observe("processing_seconds", time.monotonic() - started)
    _log_event("ocr_job_completed", **fields, duration_ms=round((time.monotonic() - started) * 1000, 2))


PDF_ARTIFACT = engine.PDF_MOCK
PDF_SHA256 = hashlib.sha256(PDF_ARTIFACT).hexdigest()


def _json_bytes(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


def _cleanup_expired_locked(runtime) -> list[dict[str, object]]:
    now = time.time()
    expired = [
        operation_id for operation_id, job in runtime.jobs.items()
        if job["result"]["status"] in {"completed", "failed", "cancelled"}
        and not runtime.readers.get(operation_id, 0) and operation_id not in runtime.active
        and float(job["expires_at_epoch"]) <= now
    ]
    events = []
    for operation_id in expired:
        # Tombstone is committed before touching files. A crash at any step
        # is resumed by the next coordinator or the next janitor pass.
        runtime.store.collect(operation_id)
        METRICS.job("expired")
        job = runtime.jobs.pop(operation_id)
        runtime.readers.pop(operation_id, None)
        events.append({**_job_fields(job), "status": "expired"})
        for key, (_, retained) in list(runtime.idempotency.items()):
            if retained == operation_id:
                del runtime.idempotency[key]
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


class ThreadingHTTPServer(StandardHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        try:
            self.runtime = JobRuntime()
        except BaseException:
            super().server_close()
            raise
        self.connections = set()
        self.request_threads = set()
        self.connection_lock = threading.Lock()
        self.http_slots = threading.BoundedSemaphore(MAX_HTTP_CONNECTIONS)

    def process_request(self, request, client_address):
        reason = "service_stopping" if not self.runtime.accepting else "capacity_exhausted"
        if not self.runtime.accepting or not self.http_slots.acquire(blocking=False):
            payload = _json_bytes({**_error_payload(reason, str(uuid.uuid4()), ""), "error": reason})
            _log_event("http_admission_rejected", error_code=reason,
                       max_http_connections=MAX_HTTP_CONNECTIONS)
            try:
                request.settimeout(0.1)
                request.sendall(("HTTP/1.0 503 Service Unavailable\r\n"
                                 "Content-Type: application/json\r\n"
                                 f"Content-Length: {len(payload)}\r\n"
                                 f"Retry-After: {RETRY_AFTER_SECONDS}\r\n"
                                 "Connection: close\r\n\r\n").encode() + payload)
                request.shutdown(socket.SHUT_WR)
                # Drain a bounded amount after the response so unread request
                # bytes do not turn the structured refusal into a TCP reset.
                deadline = time.monotonic() + 0.1
                remaining = MAX_DOCUMENT_BYTES + 65536
                while remaining and time.monotonic() < deadline:
                    request.settimeout(max(0.001, deadline - time.monotonic()))
                    chunk = request.recv(min(remaining, 65536))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        with self.connection_lock:
            self.connections.add(request)
        request.settimeout(UPLOAD_TIMEOUT_SECONDS)
        try:
            super().process_request(request, client_address)
        except BaseException:
            with self.connection_lock:
                self.connections.discard(request)
            self.http_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        current = threading.current_thread()
        with self.connection_lock:
            self.request_threads.add(current)
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.connection_lock:
                self.connections.discard(request)
                self.request_threads.discard(current)
            self.http_slots.release()

    def handle_error(self, request, client_address):
        _log_event("http_connection_failed", level=logging.WARNING)

    def stop_admission(self):
        with LOCK:
            self.runtime.accepting = False
        with self.connection_lock:
            for connection in self.connections:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def server_close(self):
        self.stop_admission()
        super().server_close()
        self.runtime.close()
        with self.connection_lock:
            threads = list(self.request_threads)
        deadline = time.monotonic() + 2
        for thread in threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))


class MultipartUpload:
    """Stream binary multipart bodies with a fixed-size boundary buffer."""

    def __init__(self, handler, length, deadline):
        self.handler = handler
        self.remaining = length
        self.deadline = deadline
        self.buffer = bytearray()

    def fill(self):
        remaining_time = self.deadline - engine.time.monotonic()
        if remaining_time <= 0:
            raise ValueError("input_invalid")
        if self.remaining <= 0:
            raise ValueError("document_and_options_required")
        self.handler.connection.settimeout(remaining_time)
        chunk = self.handler.rfile.read1(min(self.remaining, 65536))
        if not chunk:
            raise ValueError("input_invalid")
        self.remaining -= len(chunk)
        self.buffer.extend(chunk)

    def line(self):
        while True:
            index = self.buffer.find(b"\r\n")
            if index >= 0:
                if index > 8192:
                    raise ValueError("input_invalid")
                value = bytes(self.buffer[:index])
                del self.buffer[:index + 2]
                return value
            if len(self.buffer) > 8192:
                raise ValueError("input_invalid")
            self.fill()

    def part(self, boundary, stream, maximum, digest=None):
        marker = b"\r\n--" + boundary
        size = 0

        def write(value):
            nonlocal size
            size += len(value)
            if size > maximum:
                raise ValueError("document_too_large" if digest else "input_invalid")
            stream.write(value)
            if digest is not None:
                digest.update(value)

        while True:
            index = self.buffer.find(marker)
            if index >= 0:
                while len(self.buffer) < index + len(marker) + 2:
                    self.fill()
                suffix = bytes(self.buffer[index + len(marker):index + len(marker) + 2])
                if suffix in (b"--", b"\r\n"):
                    write(self.buffer[:index])
                    del self.buffer[:index + len(marker) + 2]
                    return suffix == b"--"
                # A boundary prefix inside binary content is just document data.
                write(self.buffer[:index + 2])
                del self.buffer[:index + 2]
            else:
                count = max(0, len(self.buffer) - len(marker) - 2)
                if count:
                    write(self.buffer[:count])
                    del self.buffer[:count]
                self.fill()


class RequestReader(io.RawIOBase):
    """Interrupt idle header/body reads without depending on OS shutdown semantics."""

    def __init__(self, handler):
        self.handler = handler
        self.deadline = engine.time.monotonic() + UPLOAD_TIMEOUT_SECONDS

    def readable(self):
        return True

    def readinto(self, buffer):
        connection = self.handler.connection
        deadline = min(self.deadline, engine.time.monotonic() +
                       (connection.gettimeout() or UPLOAD_TIMEOUT_SECONDS))
        while True:
            if not self.handler.server.runtime.accepting:
                raise OSError("service_stopping")
            remaining = deadline - engine.time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            ready, _, _ = select.select([connection], [], [], min(0.1, remaining))
            if ready:
                return connection.recv_into(buffer)


class OCRMockHandler(BaseHTTPRequestHandler):
    server_version = "OCRMock/1.0"
    sys_version = ""

    def setup(self):
        super().setup()
        self.rfile.close()
        self.rfile = io.BufferedReader(RequestReader(self))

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
            path if path in {"/health", "/live", "/ready", "/metrics", "/openapi.json", "/v1/ocr-jobs"} else "unknown"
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
        self._trace = Trace()
        trace_token = CURRENT_TRACE.set(self._trace)
        try:
            super().handle_one_request()
        except (OSError, sqlite3.Error):
            if self._http_status is None and hasattr(self, "headers"):
                self.close_connection = True
                try:
                    self._send_error("storage_error")
                except OSError:
                    pass
        finally:
            if self._http_status is not None:
                self._log_http_access()
                log_span("ocr.http", self._trace, self._request_started,
                         "error" if self._http_status >= 400 else "ok")
            CURRENT_TRACE.reset(trace_token)

    def parse_request(self):
        if not super().parse_request():
            return False
        # Python's HTTP parser already bounds total header lines and line size.
        # Trace/correlation values have stricter limits before use or logging.
        parents = self.headers.get_all("traceparent", [])
        parent = parents[0] if len(parents) == 1 and len(parents[0]) == 55 else None
        if parent and any(secret and secret in parent for secret in (TOKEN, MONITORING_TOKEN)):
            parent = None
        self._trace = Trace(parent)
        CURRENT_TRACE.set(self._trace)
        correlations = self.headers.get_all("X-Correlation-ID", [])
        correlation = identifier(correlations[0], (TOKEN, MONITORING_TOKEN)) if len(correlations) == 1 else None
        self._log_context = {"correlation_id": correlation} if correlation else {}
        _log_event("http_received", **self._log_context)
        return True

    def end_headers(self):
        self.send_header("traceparent", self._trace.traceparent)
        super().end_headers()

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        error = payload.get("error_code") or payload.get("error")
        if isinstance(error, str):
            self._error_code = error
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if status in {429, 503}:
            self.send_header("Retry-After", str(RETRY_AFTER_SECONDS))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, reason: str) -> None:
        status, _, _ = ERROR_CATALOG.get(reason, DEFAULT_ERROR)
        self._send_json(
            status,
            {
                **_error_payload(reason, str(uuid.uuid4()), self._log_context.get("correlation_id", "")),
                "error": reason,
            },
        )

    def _reject_upload(self, reason):
        self.close_connection = True
        try:
            self._send_error(reason)
            self._discard_rejected_upload()
        except OSError:
            pass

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
        if self.path == "/metrics":
            presented = self.headers.get("Authorization", "")
            if not MONITORING_TOKEN or not hmac.compare_digest(
                    presented.encode(), f"Bearer {MONITORING_TOKEN}".encode()):
                self._send_error("unauthorized")
                return
            body = METRICS.render(self.server.runtime.snapshot())
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/live":
            self._send_json(200, {"status": "ok"})
            return
        if self.path in {"/health", "/ready"}:
            with engine.execution(time.monotonic() + 2 * engine.PROBE_TIMEOUT_SECONDS,
                                  self.server.runtime.cancel, self.server.runtime.supervisor):
                health = engine.verificar_prontidao()
            payload = health.payload()
            if not self.server.runtime.ready():
                payload.update(ready=False, status="unavailable", error_code="storage_error")
            self._send_json(200 if payload["ready"] else 503, payload)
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
                expired = _cleanup_expired_locked(self.server.runtime)
                job = self.server.runtime.jobs.get(parts[2])
                if job is not None:
                    result = dict(job["result"])
                    self.server.runtime.readers[parts[2]] = self.server.runtime.readers.get(parts[2], 0) + 1
                    self._log_context = dict(job["log_context"])
            _log_expired(expired)
            if job is None:
                self._send_error("not_found")
            else:
                try:
                    self._send_json(200, result)
                finally:
                    with LOCK:
                        self.server.runtime.readers[parts[2]] -= 1
            return
        if (
            len(parts) == 5
            and parts[:2] == ["v1", "ocr-jobs"]
            and parts[3] == "artifacts"
        ):
            with LOCK:
                expired = _cleanup_expired_locked(self.server.runtime)
                job = self.server.runtime.jobs.get(parts[2])
                if (job is not None and (parts[4] != "archive-pdf"
                        or not job["produce_archive"] or job["result"]["status"] != "completed")):
                    job = None
                if job is not None:
                    self.server.runtime.readers[parts[2]] = self.server.runtime.readers.get(parts[2], 0) + 1
                    self._log_context = dict(job["log_context"])
            _log_expired(expired)
            if job is None:
                self._send_error("not_found")
                return
            try:
                try:
                    pdf = self.server.runtime.store.verify(parts[2], job["archive"]).read_bytes()
                except OSError:
                    _invalidate_completed(self.server.runtime, parts[2])
                    self._send_error("storage_error")
                    return
                artefato = job["result"]["artifacts"][0]
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(pdf)))
                self.send_header("Digest", f"sha-256={artefato['sha256']}")
                self.end_headers()
                self.wfile.write(pdf)
            finally:
                with LOCK:
                    self.server.runtime.readers[parts[2]] -= 1
            return
        self._send_error("not_found")

    def do_DELETE(self) -> None:  # noqa: N802
        """Idempotent cancellation, authenticated with the service bearer token."""
        if not self._authorized():
            self._send_error("unauthorized")
            return
        parts = [unquote(part) for part in self.path.split("?")[0].strip("/").split("/")]
        if len(parts) != 3 or parts[:2] != ["v1", "ocr-jobs"]:
            self._send_error("not_found")
            return
        runtime = self.server.runtime
        try:
            with LOCK:
                expired = _cleanup_expired_locked(runtime)
                job = runtime.jobs.get(parts[2])
                if job is not None:
                    self._log_context = dict(job["log_context"])
                    if job["result"]["status"] in {"accepted", "running"}:
                        _terminal_locked(runtime, job, "cancelled", "cancelled")
                        if parts[2] in runtime.cancellations:
                            runtime.cancellations[parts[2]].set()
                        _log_event("ocr_job_cancelled", **_job_fields(job))
                    result = copy.deepcopy(job["result"])
            _log_expired(expired)
        except (OSError, sqlite3.Error):
            self._send_error("storage_error")
            return
        if job is None:
            self._send_error("not_found")
        else:
            self._send_json(200, result)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/ocr-jobs":
            self._reject_upload("not_found")
            return
        if not self._authorized():
            self._reject_upload("unauthorized")
            return
        try:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("invalid_content_length")
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1:
                raise ValueError("invalid_content_length")
            try:
                content_length = int(lengths[0])
            except ValueError:
                raise ValueError("invalid_content_length") from None
            if content_length <= 0:
                raise ValueError("empty_request")
            if content_length > MAX_DOCUMENT_BYTES + 64 * 1024:
                raise ValueError("request_too_large")
            key = self.headers.get("Idempotency-Key", "")
            if not key or len(key) > 200:
                raise ValueError("invalid_idempotency_key")
        except ValueError as exc:
            self._reject_upload(str(exc))
            return

        runtime = self.server.runtime
        reason, replay = runtime.reserve(key)
        if reason is not None:
            _log_event("ocr_admission_rejected", **runtime.snapshot(), **self._log_context, error_code=reason)
            self._reject_upload(reason)
            return
        scratch = None
        ready = threading.Event()
        transferred = False
        rejection = None
        try:
            deadline = engine.time.monotonic() + engine.OCR_TIMEOUT_SECONDS
            scratch = tempfile.TemporaryDirectory(prefix="ocr-upload-")
            document, mime, options, document_hash = self._parse_multipart(
                content_length, Path(scratch.name), min(deadline, engine.time.monotonic() + UPLOAD_TIMEOUT_SECONDS))
            self._validate_request(document, mime, options)
            input_bytes = document.stat().st_size
            correlation = options["correlation_id"]
            if not all(identifier(value, (TOKEN, MONITORING_TOKEN)) for value in (correlation, options["task_id"])):
                raise ValueError("invalid_correlation_id")
            if self.headers.get("X-Correlation-ID", correlation) != correlation:
                raise ValueError("correlation_mismatch")
            self._log_context = {"correlation_id": correlation, "task_id": options["task_id"]}
            fingerprint = hashlib.sha256(document_hash.encode() + b"\0" + _json_bytes(options)).hexdigest()
            # Replays do not depend on engine readiness or a fresh work slot.
            with LOCK:
                previous = runtime.idempotency.get(key)
                if previous and previous[0] != fingerprint:
                    raise ValueError("idempotency_conflict")
            if not previous:
                with engine.execution(deadline, runtime.cancel, runtime.supervisor):
                    engine_name = engine.nome_do_motor()
                    engine_version = engine.versao_do_motor()
                    engine._remaining()
            is_new = False
            with LOCK:
                if not runtime.accepting:
                    raise ValueError("service_stopping")
                previous = runtime.idempotency.get(key)
                if previous and previous[0] != fingerprint:
                    raise ValueError("idempotency_conflict")
                if previous:
                    operation_id = previous[1]
                else:
                    operation_id = str(uuid.uuid4())
                    expiry = datetime.now(timezone.utc) + timedelta(
                        seconds=engine.OCR_TIMEOUT_SECONDS + RETENTION_SECONDS)
                    expiry_text = expiry.isoformat().replace("+00:00", "Z")
                    job = {
                        "result": {"contract_version": "1", "operation_id": operation_id,
                                   "status": "accepted", "expires_at": expiry_text,
                                   "engine": engine_name, "warnings": [], "artifacts": []},
                        "produce_archive": options["produce_archive"],
                        "traceparent": self._trace.traceparent, "queued_at": time.time(),
                        "mime_type": mime, "language": options["language"],
                        "deadline_at": time.time() + max(0, deadline - time.monotonic()),
                        "request_id": correlation or operation_id, "correlation_id": correlation,
                        "expires_at": expiry_text, "expires_at_epoch": expiry.timestamp(),
                        "capacity_bytes": runtime.reservation_bytes,
                        "log_context": {"operation_id": operation_id, "task_id": options["task_id"],
                                        "correlation_id": correlation, "engine": engine_name,
                                        "mime_type": mime, "input_bytes": input_bytes},
                    }
                    if engine_version is not None:
                        job["result"]["engine_version"] = engine_version
                        job["log_context"]["engine_version"] = engine_version
                    try:
                        with document.open("rb") as source:
                            job["input"] = runtime.store.write(
                                operation_id, "input", iter(lambda: source.read(65536), b""))
                        if job["input"]["sha256"] != document_hash:
                            raise OSError("Input changed during admission")
                        # FULL SQLite commit publishes key + fingerprint + job
                        # together, only after the input's atomic finalization.
                        runtime.store.insert(job, key, fingerprint)
                    except (OSError, sqlite3.Error):
                        runtime.store.remove_files(operation_id)
                        raise ValueError("storage_error") from None
                    runtime.jobs[operation_id] = job
                    METRICS.job("accepted")
                    runtime.idempotency[key] = (fingerprint, operation_id)
                    try:
                        runtime.submit_locked(operation_id, ready)
                    except RuntimeError:
                        # Durable acceptance survives executor submission failure;
                        # the dispatcher retries without creating another job.
                        _log_event("ocr_dispatch_deferred", operation_id=operation_id)
                    else:
                        runtime.pending -= 1
                        transferred = True
                    is_new = True
                job = runtime.jobs[operation_id]
                fields = _job_fields(job)
                self._log_context = dict(job["log_context"])
                accepted = {"contract_version": "1", "operation_id": operation_id,
                            "status": "accepted", "request_id": job["request_id"],
                            "expires_at": job["expires_at"]}
            scratch.cleanup()
            scratch = None
            _log_event("ocr_job_accepted" if is_new else "ocr_job_reused", **fields)
            if is_new:
                _log_event("ocr_job_queued", **fields)
            _log_event("ocr_capacity", **runtime.snapshot())
            ready.set()
            self._send_json(202, accepted)
        except (ValueError, engine.EngineError) as exc:
            rejection = exc.code if isinstance(exc, engine.EngineError) else str(exc)
        except OSError:
            rejection = "input_invalid"
        finally:
            ready.set()
            try:
                if scratch is not None:
                    scratch.cleanup()
            finally:
                if not transferred:
                    runtime.release(replay)
        if rejection is not None:
            self._reject_upload(rejection)

    def _parse_multipart(self, length, directory, deadline):
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("multipart/form-data;"):
            raise ValueError("multipart_required")
        message = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode())
        boundary = message.get_boundary()
        if not boundary or len(boundary) > 200:
            raise ValueError("document_and_options_required")
        try:
            boundary = boundary.encode("ascii")
        except UnicodeEncodeError:
            raise ValueError("input_invalid") from None
        upload = MultipartUpload(self, length, deadline)
        if upload.line() != b"--" + boundary:
            raise ValueError("document_and_options_required")
        document = directory / "document"
        options = None
        mime = None
        digest = hashlib.sha256()
        seen = set()
        while True:
            headers = bytearray()
            while True:
                line = upload.line()
                if not line:
                    break
                headers.extend(line + b"\r\n")
                if len(headers) > 8192:
                    raise ValueError("input_invalid")
            part = BytesParser(policy=policy.default).parsebytes(bytes(headers) + b"\r\n")
            name = part.get_param("name", header="content-disposition")
            if name not in {"document", "options"} or name in seen or part.defects:
                raise ValueError("document_and_options_required")
            if part.get("Content-Transfer-Encoding", "binary").lower() not in {"binary", "8bit"}:
                raise ValueError("input_invalid")
            seen.add(name)
            if name == "document":
                mime = part.get_content_type()
                with document.open("wb") as stream:
                    final = upload.part(boundary, stream, MAX_DOCUMENT_BYTES, digest)
            else:
                stream = io.BytesIO()
                final = upload.part(boundary, stream, 8192)
                try:
                    options = json.loads(stream.getvalue())
                except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                    raise ValueError("invalid_options_json") from None
            if final:
                while upload.remaining:
                    if len(upload.buffer) > 2:
                        raise ValueError("input_invalid")
                    upload.fill()
                if upload.buffer not in (b"", b"\r\n"):
                    raise ValueError("input_invalid")
                break
        if seen != {"document", "options"} or not isinstance(options, dict):
            raise ValueError("document_and_options_required")
        return document, mime, options, digest.hexdigest()

    def _validate_request(
        self,
        document: Path,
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
        if not document.stat().st_size:
            raise ValueError("empty_document")
        if document.stat().st_size > MAX_DOCUMENT_BYTES:
            raise ValueError("document_too_large")
        if options.get("contract_version") != "1":
            raise ValueError("unsupported_contract_version")
        if not isinstance(options.get("mime_type"), str) or options["mime_type"] not in ALLOWED_MIME_TYPES:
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
    limits = (MAX_DOCUMENT_BYTES, RETENTION_SECONDS, MAX_WORKERS, MAX_HTTP_CONNECTIONS,
              MAX_RETAINED_JOBS, MAX_RETAINED_BYTES, CLEANUP_INTERVAL_SECONDS,
              UPLOAD_TIMEOUT_SECONDS, SHUTDOWN_SECONDS, RETRY_AFTER_SECONDS,
              engine.OCR_TIMEOUT_SECONDS, engine.MAX_ARTIFACT_BYTES,
              engine.MAX_TEXT_BYTES, engine.MAX_IMAGE_PIXELS)
    if any(value <= 0 or not math.isfinite(value) for value in limits) or MAX_QUEUE < 0:
        raise SystemExit("OCR limits must be positive; the admission queue may be zero")
    if MAX_RETAINED_BYTES < MAX_DOCUMENT_BYTES + engine.MAX_ARTIFACT_BYTES + 6 * engine.MAX_TEXT_BYTES + 2 * JOB_METADATA_BYTES:
        raise SystemExit("OCR retained byte limit must cover one worst-case result")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    server = ThreadingHTTPServer(
        ("0.0.0.0", int(os.getenv("OCR_MOCK_PORT", "8080"))), OCRMockHandler
    )
    stopping = threading.Event()
    startup_done = threading.Event()
    previous_handlers = {}

    def request_stop(signum, frame):
        stopping.set()

    def shutdown_http():
        stopping.wait()
        server.stop_admission()
        if not startup_done.is_set():
            server.runtime.supervisor.stop()
        startup_done.wait()
        server.shutdown()

    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_stop)
    shutdown_thread = threading.Thread(target=shutdown_http, name="ocr-shutdown", daemon=True)
    shutdown_thread.start()
    try:
        try:
            with engine.execution(time.monotonic() + 2 * engine.PROBE_TIMEOUT_SECONDS,
                                  server.runtime.cancel, server.runtime.supervisor):
                health = engine.verificar_prontidao()
        except engine.EngineError:
            health = engine.EngineHealth(False, engine.nome_do_motor(), error_code="engine_unavailable")
        finally:
            startup_done.set()
        _log_event("server_started", port=server.server_port, **health.payload())
        _log_event("ocr_capacity", **server.runtime.snapshot(), max_http_connections=MAX_HTTP_CONNECTIONS,
                   max_document_bytes=MAX_DOCUMENT_BYTES, max_artifact_bytes=engine.MAX_ARTIFACT_BYTES,
                   max_text_bytes=engine.MAX_TEXT_BYTES, job_timeout_seconds=engine.OCR_TIMEOUT_SECONDS)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        server.server_close()
        shutdown_thread.join(timeout=2)
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        _log_event("server_stopped")


if __name__ == "__main__":
    main()
