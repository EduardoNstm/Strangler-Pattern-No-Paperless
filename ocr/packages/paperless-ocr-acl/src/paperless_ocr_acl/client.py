"""Reusable bounded remote OCR transport, independent of parser result storage."""
from __future__ import annotations
import asyncio
import datetime
import hashlib
import json
import math
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar
from urllib.parse import quote
import httpx
from .errors import OCRACLParseError
from .circuit import CircuitOpen, endpoint_circuit
if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from contextlib import AbstractAsyncContextManager
T = TypeVar("T")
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

class OCRACLConfig:
    """Configuration owned by the external ACL package, read from environment."""

    def __init__(self) -> None:
        self.cancel_on_failure = os.getenv("PAPERLESS_OCR_ERROR_POLICY", "error") == "legacy_fallback"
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
            self.max_artifact_bytes = int(
                os.getenv(
                    "PAPERLESS_OCR_ACL_MAX_ARTIFACT_BYTES", str(50 * 1024 * 1024)
                ),
            )
            self.max_response_bytes = int(
                os.getenv(
                    "PAPERLESS_OCR_ACL_MAX_RESPONSE_BYTES", str(10 * 1024 * 1024)
                ),
            )
            self.max_retries = int(os.getenv("PAPERLESS_OCR_ACL_MAX_RETRIES", "2"))
            self.circuit_failure_threshold = int(os.getenv(
                "PAPERLESS_OCR_ACL_CIRCUIT_FAILURE_THRESHOLD", "5"))
            self.circuit_cooldown_seconds = float(os.getenv(
                "PAPERLESS_OCR_ACL_CIRCUIT_COOLDOWN_SECONDS", "60"))
        except (ValueError, OverflowError) as exc:
            raise OCRACLParseError(
                "configuration_error", "Invalid ACL configuration"
            ) from exc
        _validate_acl_config(self)


def _validate_acl_config(config: OCRACLConfig) -> None:
    # Defaults also support configuration objects supplied by integrations.
    if not hasattr(config, "circuit_failure_threshold"):
        config.circuit_failure_threshold = 5
    if not hasattr(config, "circuit_cooldown_seconds"):
        config.circuit_cooldown_seconds = 60.0
    if (type(config.circuit_failure_threshold) is not int
            or config.circuit_failure_threshold <= 0
            or type(config.circuit_cooldown_seconds) not in (float, int)
            or not math.isfinite(config.circuit_cooldown_seconds)
            or config.circuit_cooldown_seconds <= 0):
        raise OCRACLParseError("configuration_error", "Invalid circuit configuration")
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
    for value in (
        config.max_document_bytes,
        config.max_artifact_bytes,
        config.max_response_bytes,
    ):
        if type(value) is not int or value <= 0:
            raise OCRACLParseError(
                "configuration_error", "ACL byte limits must be positive integers"
            )



class RemoteOCRClient:
    def __init__(self, tempdir):
        self.tempdir = Path(tempdir)

    async def _parse_remote(
        self, document_path, mime_type, options, headers, deadline, acl_config,
        *, produce_archive, log_context=None,
    ):
        _validate_acl_config(acl_config)
        if log_context is None:
            log_context = {}
        self._tempo_restante(deadline)
        circuit = endpoint_circuit(acl_config)
        try:
            ticket = circuit.acquire()
        except CircuitOpen:
            raise OCRACLParseError("CIRCUIT_OPEN", "OCR endpoint circuit is open") from None
        try:
            result = await self._execute_remote(
                document_path, mime_type, options, headers, deadline, acl_config,
                produce_archive=produce_archive, log_context=log_context)
        except BaseException as exc:
            unavailable = isinstance(exc, (httpx.TransportError, TimeoutError)) or (
                isinstance(exc, OCRACLParseError) and (
                    getattr(exc, "unavailable", False) or exc.code in {
                        "timeout", "transport_error", "engine_unavailable",
                        "storage_error", "deadline_exceeded", "interrupted",
                        "engine_failed", "internal", "service_error",
                    }))
            # Cancellation must release a HALF_OPEN probe too. Conservatively
            # reopen when its availability could not be determined.
            reachable_rejection = isinstance(exc, OCRACLParseError) and exc.code in {
                "input_invalid", "invalid_input", "invalid_options", "language_unavailable",
                "unsupported_media", "resource_limit", "unauthorized", "not_found",
                "idempotency_conflict", "cancelled",
            }
            circuit.finish(ticket, unavailable or isinstance(exc, asyncio.CancelledError),
                           probe_failed=not reachable_rejection)
            safe = log_context.get("remote_terminal") is True
            operation_id = log_context.get("operation_id")
            if not safe and operation_id and getattr(acl_config, "cancel_on_failure", False):
                safe = await self._cancel_for_fallback(operation_id, headers, acl_config)
            if isinstance(exc, OCRACLParseError):
                exc.fallback_safe = safe
            elif isinstance(exc, (TimeoutError, httpx.HTTPError)):
                code = "timeout" if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else "transport_error"
                error = OCRACLParseError(code, "OCR request could not complete")
                error.fallback_safe = safe
                raise error from exc
            raise
        else:
            circuit.finish(ticket, False)
            return result

    async def _cancel_for_fallback(self, operation_id, headers, config):
        """A separate two-second cleanup budget; never resubmit an uncertain POST."""
        if not isinstance(operation_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}", operation_id):
            return False
        deadline = time.monotonic() + 2
        try:
            async with asyncio.timeout(2):
                async with httpx.AsyncClient(headers={"Accept-Encoding": "identity"}, trust_env=False) as client:
                    async with client.stream(
                        "DELETE", config.endpoint + "/v1/ocr-jobs/" + quote(operation_id, safe=""),
                        headers=headers, timeout=2,
                    ) as response:
                        if response.status_code != 200:
                            return False
                        result = await self._json_object(response, "invalid_response", deadline, min(config.max_response_bytes, 65536))
                        return (result.get("contract_version") == CONTRACT_VERSION
                                and result.get("operation_id") == operation_id
                                and result.get("status") in {"cancelled", "completed", "failed"})
        except (TimeoutError, httpx.HTTPError, OCRACLParseError, ValueError, OSError):
            return False

    async def _execute_remote(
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
            headers={"Accept-Encoding": "identity"},
            event_hooks={"request": [check_request_budget]},
            trust_env=False,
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
                        max_response_bytes=acl_config.max_response_bytes,
                    )
                    return await self._json_object(
                        response,
                        "invalid_response",
                        deadline,
                        acl_config.max_response_bytes,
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
                            max_response_bytes=acl_config.max_response_bytes,
                        )
                        return await self._json_object(
                            response,
                            "invalid_response",
                            deadline,
                            acl_config.max_response_bytes,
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
                    if status in {"cancelled", "completed", "failed"}:
                        log_context["remote_terminal"] = True
                    if status == "cancelled":
                        raise OCRACLParseError(
                            "cancelled", "OCR service reported a cancelled operation"
                        )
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
        if expected_size > acl_config.max_artifact_bytes:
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
                    max_response_bytes=acl_config.max_response_bytes,
                )
                announced_size = self._response_size(
                    response,
                    acl_config.max_artifact_bytes,
                    invalid_code="invalid_artifact",
                    too_large_code="artifact_too_large",
                )
                if (
                    response.headers.get("content-type", "").split(";", 1)[0]
                    != "application/pdf"
                    # Contract v1 intentionally uses a hexadecimal Digest value.
                    or response.headers.get("Digest") != f"sha-256={expected_sha256}"
                    or (announced_size is not None and announced_size != expected_size)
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
                        if size > acl_config.max_artifact_bytes:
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
            RemoteOCRClient._tempo_restante(deadline),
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
            timeout = RemoteOCRClient._prazo_da_requisicao(acl_config, deadline)
            retry_after = None
            terminal_error: BaseException | None = None
            try:
                async with chamada(timeout) as resposta:
                    RemoteOCRClient._tempo_restante(deadline)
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
                RemoteOCRClient._tempo_restante(deadline)
                if tentativa == acl_config.max_retries:
                    raise
            # Response/file contexts have closed before backoff or another try.
            delay = RemoteOCRClient._retry_after(
                retry_after, espera, RETENTATIVA_MAXIMA_SEGUNDOS
            )
            await RemoteOCRClient._esperar(delay, deadline)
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
        await asyncio.sleep(min(delay, RemoteOCRClient._tempo_restante(deadline)))
        RemoteOCRClient._tempo_restante(deadline)

    @staticmethod
    async def _esperar_antes_do_proximo_polling(
        headers: httpx.Headers,
        espera_atual: float,
        deadline: float,
    ) -> float:
        espera = RemoteOCRClient._retry_after(
            headers.get("Retry-After"), espera_atual, POLL_MAXIMO_SEGUNDOS
        )
        await RemoteOCRClient._esperar(espera, deadline)
        return min(espera_atual * 2, POLL_MAXIMO_SEGUNDOS)

    @staticmethod
    async def _response_chunks(
        response: httpx.Response, deadline: float
    ) -> AsyncIterator[bytes]:
        # Pull without HTTPX's chunk_size aggregation: even short trickle chunks
        # get checked individually. Split large decoded chunks before disk/hash work.
        chunks = response.aiter_bytes().__aiter__()
        while True:
            RemoteOCRClient._tempo_restante(deadline)
            try:
                chunk = await anext(chunks)
            except StopAsyncIteration:
                break
            RemoteOCRClient._tempo_restante(deadline)
            for offset in range(0, len(chunk), RESPONSE_CHUNK_BYTES):
                RemoteOCRClient._tempo_restante(deadline)
                yield chunk[offset : offset + RESPONSE_CHUNK_BYTES]
        RemoteOCRClient._tempo_restante(deadline)

    @staticmethod
    async def _raise_for_response(
        response: httpx.Response,
        code: str,
        *,
        expected_status: int,
        deadline: float,
        max_response_bytes: int,
    ) -> None:
        RemoteOCRClient._tempo_restante(deadline)
        if response.status_code == 401 or response.status_code == 403:
            raise OCRACLParseError(
                "unauthorized", "OCR service rejected service credentials"
            )
        if response.status_code >= 400:
            error_code = await RemoteOCRClient._codigo_do_corpo(
                response, code, deadline, max_response_bytes)
            error = OCRACLParseError(error_code, "OCR service rejected the request")
            error.unavailable = (response.status_code >= 500 or response.status_code == 429) and error_code not in {
                "input_invalid", "invalid_options", "language_unavailable",
                "invalid_input", "unsupported_media", "resource_limit",
            }
            raise error
        if response.status_code != expected_status:
            raise OCRACLParseError(
                "invalid_response", "OCR service returned an unexpected status"
            )

    @staticmethod
    async def _codigo_do_corpo(
        response: httpx.Response,
        padrao: str,
        deadline: float,
        max_response_bytes: int,
    ) -> str:
        try:
            corpo = await RemoteOCRClient._json_object(
                response, "invalid_response", deadline, max_response_bytes
            )
        except httpx.TransportError:
            # Once a permanent HTTP refusal is known, an unreadable error body
            # must not turn it into a transport retry (especially a new POST).
            RemoteOCRClient._tempo_restante(deadline)
            return padrao
        except OCRACLParseError as exc:
            if exc.code in {"timeout", "response_too_large"}:
                raise
            return padrao
        return RemoteOCRClient._structured_error_code(corpo, padrao)

    @staticmethod
    def _structured_error_code(error: object, default: str) -> str:
        if not isinstance(error, dict):
            return default
        codigo = error.get("code")
        if isinstance(codigo, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", codigo):
            return codigo.lower()
        return default

    @staticmethod
    def _response_size(
        response: httpx.Response,
        max_bytes: int,
        *,
        invalid_code: str,
        too_large_code: str,
    ) -> int | None:
        # Reject compression before aiter_bytes can expand an untrusted body.
        # Requests advertise identity; the v1 contract needs no HTTP compression.
        if (
            response.headers.get("Content-Encoding", "identity").strip().lower()
            != "identity"
        ):
            raise OCRACLParseError(invalid_code, "Unsupported response encoding")
        value = response.headers.get("Content-Length")
        if value is None:
            return None
        if not re.fullmatch(r"[0-9]+", value):
            raise OCRACLParseError(invalid_code, "Invalid response size")
        # Compare as decimal strings first, including arbitrarily long headers.
        value = value.lstrip("0") or "0"
        limit = str(max_bytes)
        if len(value) > len(limit) or (len(value) == len(limit) and value > limit):
            raise OCRACLParseError(too_large_code, "Response exceeds ACL limit")
        return int(value)

    @staticmethod
    async def _json_object(
        response: httpx.Response, code: str, deadline: float, max_response_bytes: int
    ) -> dict[str, object]:
        announced_size = RemoteOCRClient._response_size(
            response,
            max_response_bytes,
            invalid_code=code,
            too_large_code="response_too_large",
        )
        payload = bytearray()
        async for chunk in RemoteOCRClient._response_chunks(response, deadline):
            if len(payload) + len(chunk) > max_response_bytes:
                raise OCRACLParseError(
                    "response_too_large", "Response exceeds ACL limit"
                )
            payload.extend(chunk)
        RemoteOCRClient._tempo_restante(deadline)
        if announced_size is not None and len(payload) != announced_size:
            raise OCRACLParseError(code, "Response size differs from Content-Length")
        try:
            body = json.loads(payload)
        except ValueError as exc:
            RemoteOCRClient._tempo_restante(deadline)
            raise OCRACLParseError(code, "OCR service returned invalid JSON") from exc
        RemoteOCRClient._tempo_restante(deadline)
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

