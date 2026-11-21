from __future__ import annotations

import logging
import math
import os
from datetime import UTC
from datetime import datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import TYPE_CHECKING
from typing import Self
from typing import TypeVar
from uuid import UUID

import httpx
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError

from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.exceptions import ExternalIndexingDisabledError
from documents.search.remote.exceptions import SearchAuthenticationError
from documents.search.remote.exceptions import SearchAuthorizationError
from documents.search.remote.exceptions import SearchConnectionError
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchNotFoundError
from documents.search.remote.exceptions import SearchRateLimitError
from documents.search.remote.exceptions import SearchRemoteError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.exceptions import SearchScopeContractError
from documents.search.remote.exceptions import SearchScopeTooLargeError
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchServiceError
from documents.search.remote.exceptions import SearchTimeoutError
from documents.search.remote.exceptions import SearchUnavailableError
from documents.search.remote.exceptions import SearchVersionConflictError
from documents.search.remote.schemas import MAX_SEARCH_REQUEST_BYTES
from documents.search.remote.schemas import CapabilitiesResponse
from documents.search.remote.schemas import ContractModel
from documents.search.remote.schemas import DocumentPayload
from documents.search.remote.schemas import DocumentReceipt
from documents.search.remote.schemas import DocumentRevision
from documents.search.remote.schemas import IndexResult
from documents.search.remote.schemas import SearchAuthorizationScope
from documents.search.remote.schemas import SearchQuery
from documents.search.remote.schemas import SearchRequest
from documents.search.remote.schemas import SearchResponse
from paperless.network import create_pinned_httpx_client

if TYPE_CHECKING:
    from types import TracebackType

logger = logging.getLogger("paperless.search.remote")
ResponseModel = TypeVar("ResponseModel", bound=ContractModel)

_HTTP_ERRORS: dict[int, type[SearchServiceError]] = {
    400: SearchContractError,
    401: SearchAuthenticationError,
    403: SearchAuthorizationError,
    404: SearchNotFoundError,
    409: SearchVersionConflictError,
    422: SearchContractError,
    429: SearchRateLimitError,
    500: SearchUnavailableError,
    502: SearchUnavailableError,
    503: SearchUnavailableError,
    504: SearchUnavailableError,
}


def _request_id(value: str | None, *, token: str = "") -> str | None:
    if value is not None and value.casefold() == token.casefold():
        return None
    try:
        return str(UUID(value))
    except (ValueError, TypeError):
        return None


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            deadline = parsedate_to_datetime(value)
            seconds = (deadline - datetime.now(UTC)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    if not math.isfinite(seconds):
        return None
    return max(0.0, seconds)


class SearchClient:
    """One HTTP attempt per operation. Task callers own bounded retries.

    Construct inside a worker task and close with a context manager. Connections
    are opened lazily and rebuilt if the process changes after a fork.
    """

    def __init__(self, config: SearchServiceConfig | None = None) -> None:
        self.config = (
            config if config is not None else SearchServiceConfig.from_settings()
        )
        self._session: httpx.Client | None = None
        self._pid = os.getpid()
        self._capabilities: CapabilitiesResponse | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    def _get_session(self) -> httpx.Client:
        self.config.require_connection()
        pid = os.getpid()
        if self._pid != pid:
            self.close()
            self._pid = pid
        if self._session is None:
            self._session = create_pinned_httpx_client(
                self.config.url,
                allow_internal=True,
                base_url=self.config.url.rstrip("/") + "/",
                headers={
                    "Authorization": f"Bearer {self.config.token}",
                    "Accept": "application/json",
                },
                timeout=httpx.Timeout(
                    self.config.read_timeout,
                    connect=self.config.connect_timeout,
                ),
                follow_redirects=False,
                trust_env=False,
            )
        return self._session

    def _require_indexing(self) -> None:
        if not self.config.external_indexing_enabled:
            raise ExternalIndexingDisabledError("External search indexing is disabled.")
        if self._capabilities is not None:
            features = self._capabilities.capabilities
            if not all(
                (
                    features.synchronous_indexing,
                    features.persistent_tombstones,
                    features.monotonic_source_versions,
                    features.idempotent_replay,
                    features.payload_checksum,
                ),
            ):
                raise SearchContractError(
                    "Search Service indexing capabilities are incompatible.",
                )

    @staticmethod
    def _serialize(payload: ContractModel, model: type[ContractModel]) -> bytes:
        if not isinstance(payload, model):
            raise SearchContractError("Invalid Search Service request DTO.")
        try:
            validated = model.model_validate(payload)
            return validated.model_dump_json().encode("utf-8")
        except (ValidationError, PydanticSerializationError, TypeError, ValueError):
            raise SearchContractError(
                "Invalid Search Service request payload.",
            ) from None

    def _response_error(
        self,
        response: httpx.Response,
        message: str,
    ) -> SearchResponseError:
        request_id = _request_id(
            response.headers.get("X-Request-ID"),
            token=self.config.token,
        )
        logger.warning(
            "Search Service category=SearchResponseError status=%s request_id=%s",
            response.status_code,
            request_id,
        )
        return SearchResponseError(
            message,
            status_code=response.status_code,
            request_id=request_id,
        )

    def _parse(
        self,
        response: httpx.Response,
        model: type[ResponseModel],
    ) -> ResponseModel:
        try:
            return model.model_validate_json(response.content)
        except (ValidationError, ValueError):
            raise self._response_error(
                response,
                "Incompatible Search Service response.",
            ) from None

    def _request(
        self,
        operation: str,
        method: str,
        path: str,
        *,
        content: bytes | None = None,
        params: dict[str, int] | None = None,
        request_id: str | None = None,
    ) -> httpx.Response:
        headers = {}
        if content is not None:
            headers["Content-Type"] = "application/json"
        if request_id is not None:
            normalized = _request_id(request_id, token=self.config.token)
            if normalized is None:
                raise SearchContractError("Request ID must be a UUID.")
            headers["X-Request-ID"] = normalized
        from paperless.telemetry import traceparent

        if traceparent():
            headers["traceparent"] = traceparent()
        start = monotonic()
        status_code = None
        category = "response"
        response_id = headers.get("X-Request-ID")
        try:
            try:
                if self.config.operation_timeout is None:
                    response = self._get_session().request(
                        method,
                        path,
                        content=content,
                        params=params,
                        headers=headers,
                    )
                else:
                    # A stream trickling bytes must also finish within the
                    # shadow budget. Each blocking read retains its own timeout.
                    # The final read can overrun this deadline by one read timeout.
                    with self._get_session().stream(
                        method,
                        path,
                        content=content,
                        params=params,
                        headers=headers,
                    ) as streamed:
                        chunks = []
                        size = 0
                        for chunk in streamed.iter_bytes():
                            if monotonic() - start > self.config.operation_timeout:
                                raise SearchTimeoutError(
                                    "Search operation budget exceeded.",
                                )
                            size += len(chunk)
                            if size > 2 * 1024 * 1024:
                                raise SearchResponseError(
                                    "Search comparison response exceeds its transport budget.",
                                )
                            chunks.append(chunk)
                        if monotonic() - start > self.config.operation_timeout:
                            raise SearchTimeoutError(
                                "Search operation budget exceeded.",
                            )
                        response = httpx.Response(
                            streamed.status_code,
                            headers=streamed.headers,
                            content=b"".join(chunks),
                            request=streamed.request,
                        )
            except httpx.TimeoutException:
                raise SearchTimeoutError("Search Service request timed out.") from None
            except (httpx.NetworkError, httpx.RemoteProtocolError):
                raise SearchConnectionError(
                    "Search Service connection failed.",
                ) from None
            except httpx.HTTPError:
                raise SearchRemoteError("Search Service transport failed.") from None
            status_code = response.status_code
            response_id = (
                _request_id(
                    response.headers.get("X-Request-ID"),
                    token=self.config.token,
                )
                or response_id
            )
            if not 200 <= status_code < 300:
                error_type = _HTTP_ERRORS.get(status_code, SearchRemoteError)
                raise error_type(
                    f"Search Service returned HTTP {status_code}.",
                    status_code=status_code,
                    request_id=response_id,
                    retry_after=_retry_after(response.headers.get("Retry-After")),
                )
            return response
        except SearchServiceError as error:
            category = type(error).__name__
            raise
        finally:
            logger.info(
                "Search Service operation=%s status=%s category=%s duration_ms=%.2f request_id=%s",
                operation,
                status_code,
                category,
                (monotonic() - start) * 1000,
                response_id,
            )

    def _index_result(
        self,
        response: httpx.Response,
        document_id: int,
        source_version: int,
        payload: DocumentPayload | None = None,
    ) -> IndexResult:
        if response.status_code != (200 if payload is not None else 204):
            raise self._response_error(
                response,
                "Unexpected Search Service indexing status.",
            )
        receipt = None
        if response.status_code == 204:
            if response.content:
                raise self._response_error(
                    response,
                    "Expected an empty Search Service response.",
                )
        else:
            assert payload is not None
            receipt = self._parse(response, DocumentReceipt)
            expected_generation = self.config.index_generation
            if self._capabilities is not None:
                expected_generation = self._capabilities.index_generation
            if (
                receipt.document_id != document_id
                or receipt.source_version != source_version
                or receipt.payload_checksum != search_payload_hash(document_id, payload)
                or (
                    expected_generation is not None
                    and receipt.index_generation != expected_generation
                )
            ):
                raise self._response_error(
                    response,
                    "Search Service receipt does not match request.",
                )
        return IndexResult(
            document_id=document_id,
            source_version=source_version,
            status="completed",
            payload_checksum=receipt.payload_checksum if receipt is not None else None,
            index_generation=receipt.index_generation if receipt is not None else None,
            status_code=response.status_code,
            request_id=_request_id(
                response.headers.get("X-Request-ID"),
                token=self.config.token,
            ),
        )

    def upsert_document(
        self,
        document_id: int,
        payload: DocumentPayload,
        *,
        request_id: str | None = None,
    ) -> IndexResult:
        self._require_indexing()
        content = self._serialize(payload, DocumentPayload)
        # Snapshot nested mutable fields before sending HTTP or validating a receipt.
        payload = DocumentPayload.model_validate_json(content)
        try:
            revision = DocumentRevision(
                document_id=document_id,
                source_version=payload.source_version,
            )
        except ValidationError:
            raise SearchContractError(
                "Invalid document ID or source version.",
            ) from None
        response = self._request(
            "upsert",
            "PUT",
            f"internal/v1/index/documents/{revision.document_id}",
            content=content,
            request_id=request_id,
        )
        return self._index_result(
            response,
            document_id,
            payload.source_version,
            payload,
        )

    def delete_document(
        self,
        document_id: int,
        *,
        source_version: int,
        request_id: str | None = None,
    ) -> IndexResult:
        self._require_indexing()
        try:
            revision = DocumentRevision(
                document_id=document_id,
                source_version=source_version,
            )
        except ValidationError:
            raise SearchContractError(
                "Invalid document ID or source version.",
            ) from None
        response = self._request(
            "delete",
            "DELETE",
            f"internal/v1/index/documents/{revision.document_id}",
            params={"source_version": source_version},
            request_id=request_id,
        )
        return self._index_result(response, document_id, source_version)

    def get_capabilities(
        self,
        *,
        include_search_features: bool = False,
        request_id: str | None = None,
    ) -> CapabilitiesResponse:
        # An explicit read also binds subsequent PUT receipts to this generation.
        response = self._request(
            "capabilities",
            "GET",
            "internal/v1/capabilities",
            params={"include_search_features": "true"}
            if include_search_features
            else None,
            request_id=request_id,
        )
        if response.status_code != 200:
            raise self._response_error(
                response,
                "Unexpected Search Service capabilities status.",
            )
        capabilities = self._parse(response, CapabilitiesResponse)
        if (
            self.config.index_generation is not None
            and capabilities.index_generation != self.config.index_generation
        ):
            raise self._response_error(
                response,
                "Search Service index generation changed.",
            )
        self._capabilities = capabilities
        return capabilities

    def search_documents(
        self,
        query: SearchQuery,
        *,
        scope: SearchAuthorizationScope,
        request_id: str | None = None,
    ) -> SearchResponse:
        if not isinstance(scope, SearchAuthorizationScope):
            raise SearchScopeContractError(
                "An explicit search authorization scope is required.",
            )
        if not isinstance(query, SearchQuery):
            raise SearchContractError("Invalid Search Service query DTO.")
        try:
            scope = SearchAuthorizationScope.model_validate(scope)
        except ValidationError:
            raise SearchScopeContractError(
                "Invalid search authorization scope.",
            ) from None
        try:
            # Validate and snapshot nested mutable criteria before issuing HTTP.
            request = SearchRequest(
                **SearchQuery.model_validate(query).model_dump(),
                authorization_scope=scope,
            )
            if self.config.index_generation:
                request = request.model_copy(update={"include_metadata": True})
        except ValidationError:
            raise SearchContractError(
                "Invalid Search Service query.",
            ) from None
        content = self._serialize(request, SearchRequest)
        if len(content) > MAX_SEARCH_REQUEST_BYTES:
            logger.warning("Search authorization category=SearchScopeTooLargeError")
            raise SearchScopeTooLargeError(
                "Search request exceeds the supported transport budget.",
            )
        response = self._request(
            "search",
            "POST",
            "internal/v1/search",
            content=content,
            request_id=request_id,
        )
        if response.status_code != 200:
            raise self._response_error(
                response,
                "Unexpected Search Service query status.",
            )
        result = self._parse(response, SearchResponse)
        if (
            self.config.index_generation is not None
            and result.index_generation != self.config.index_generation
        ):
            raise self._response_error(
                response,
                "Search generation changed during the query.",
            )
        authorized = set(scope.allowed_document_ids)
        result_ids = [hit.document_id for hit in result.results]
        pagination = request.pagination
        remaining = max(
            0,
            result.pagination.total - (pagination.page - 1) * pagination.page_size,
        )
        if (
            (result.pagination.total_relation != "eq" and query.strategy != "hybrid")
            or result.pagination.page != pagination.page
            or result.pagination.page_size != pagination.page_size
            or len(result.results) != min(pagination.page_size, remaining)
            or result.pagination.total > len(authorized)
            or len(result_ids) != len(set(result_ids))
            or not set(result_ids).issubset(authorized)
        ):
            logger.warning("Search authorization category=SearchScopeViolationError")
            raise SearchScopeViolationError(
                "Search Service results do not match query scope or pagination.",
                status_code=response.status_code,
                request_id=_request_id(
                    response.headers.get("X-Request-ID"),
                    token=self.config.token,
                ),
            )
        return result

    def _operation(
        self,
        operation,
        method,
        path,
        *,
        payload=None,
        params=None,
        response_model=None,
        request_id=None,
    ):
        response = self._request(
            operation,
            method,
            path,
            content=payload.model_dump_json().encode("utf-8")
            if payload is not None
            else None,
            params=params,
            request_id=request_id,
        )
        if response.status_code != (200 if response_model else 204):
            raise self._response_error(response, "Unexpected SEARCH operation status.")
        if response_model is None:
            return None
        try:
            return response_model.model_validate_json(response.content)
        except ValidationError:
            raise self._response_error(
                response,
                "Incompatible SEARCH operation response.",
            ) from None

    def suggest(self, query, *, scope, limit=10, request_id=None):
        from documents.search.remote.wire import SuggestRequest
        from documents.search.remote.wire import SuggestResponse

        payload = SuggestRequest(
            query=query,
            limit=limit,
            authorization_scope=self._wire_scope(scope),
        )
        result = self._operation(
            "suggest",
            "POST",
            "internal/v1/suggest",
            payload=payload,
            response_model=SuggestResponse,
            request_id=request_id,
        )
        if (
            self.config.index_generation
            and result.index_generation != self.config.index_generation
        ):
            raise SearchResponseError("Suggestion generation changed.")
        return result

    @staticmethod
    def _wire_scope(scope):
        if not isinstance(scope, SearchAuthorizationScope):
            raise SearchScopeContractError(
                "An explicit search authorization scope is required.",
            )
        scope = SearchAuthorizationScope.model_validate(scope)
        return {"allowed_document_ids": list(scope.allowed_document_ids)}

    def similar_documents(
        self,
        document_id,
        *,
        scope,
        pagination=None,
        request_id=None,
        filters=None,
    ):
        from documents.search.remote.wire import SimilarRequest

        if document_id not in scope.allowed_document_ids:
            raise SearchScopeViolationError("Similarity origin is not authorized.")
        payload = SimilarRequest(
            document_id=document_id,
            authorization_scope=self._wire_scope(scope),
            **({"pagination": pagination.model_dump()} if pagination else {}),
            **({"filters": filters.model_dump()} if filters else {}),
        )
        result = self._operation(
            "similar",
            "POST",
            "internal/v1/similar",
            payload=payload,
            response_model=SearchResponse,
            request_id=request_id,
        )
        if (
            self.config.index_generation
            and result.index_generation != self.config.index_generation
        ):
            raise SearchResponseError("Similarity generation changed.")
        return result

    def inventory(self, *, cursor=None, page_size=100, index_generation=None):
        from documents.search.remote.wire import InventoryRequest
        from documents.search.remote.wire import InventoryResponse

        params = InventoryRequest(
            cursor=cursor,
            page_size=page_size,
            include_deleted=True,
            index_generation=index_generation,
        ).model_dump(exclude_none=True)
        params["include_deleted"] = "true"
        return self._operation(
            "inventory",
            "GET",
            "internal/v1/index/inventory",
            params=params,
            response_model=InventoryResponse,
        )

    def prepare_rebuild(self, active_generation):
        from documents.search.remote.wire import PrepareRebuildRequest
        from documents.search.remote.wire import RebuildResponse

        return self._operation(
            "rebuild_prepare",
            "POST",
            "internal/v1/index/rebuilds",
            payload=PrepareRebuildRequest(expected_active_generation=active_generation),
            response_model=RebuildResponse,
        )

    def backfill_rebuild(self, generation, document_id, source_version, document):
        from documents.search.remote.wire import BackfillRevision

        payload = BackfillRevision(
            document_id=document_id,
            source_version=source_version,
            document=document.model_dump() if document else None,
        )
        self._operation(
            "rebuild_backfill",
            "PUT",
            f"internal/v1/index/rebuilds/{self._generation(generation)}/documents",
            payload=payload,
        )

    @staticmethod
    def _generation(value):
        from pydantic import TypeAdapter

        from documents.search.remote.wire import IndexGeneration

        return TypeAdapter(IndexGeneration).validate_python(value)

    def verify_rebuild(self, generation):
        from documents.search.remote.wire import RebuildResponse

        return self._operation(
            "rebuild_verify",
            "POST",
            f"internal/v1/index/rebuilds/{self._generation(generation)}/verify",
            response_model=RebuildResponse,
        )

    def activate_rebuild(self, generation, *, active_generation, manifest_checksum):
        from documents.search.remote.wire import ActivateRebuildRequest
        from documents.search.remote.wire import RebuildResponse

        return self._operation(
            "rebuild_activate",
            "POST",
            f"internal/v1/index/rebuilds/{self._generation(generation)}/activate",
            payload=ActivateRebuildRequest(
                expected_active_generation=active_generation,
                manifest_checksum=manifest_checksum,
            ),
            response_model=RebuildResponse,
        )

    def rebuild_status(self):
        from documents.search.remote.wire import RebuildLockResponse

        return self._operation(
            "rebuild_status",
            "GET",
            "internal/v1/index/rebuilds/status",
            response_model=RebuildLockResponse,
        )

    def recover_rebuild(self, *, operation_id, active_generation):
        from documents.search.remote.wire import RebuildLockResponse
        from documents.search.remote.wire import RecoverRebuildRequest

        return self._operation(
            "rebuild_recover",
            "POST",
            "internal/v1/index/rebuilds/recover",
            payload=RecoverRebuildRequest(
                operation_id=operation_id,
                expected_active_generation=active_generation,
                failed_administrator_fenced=True,
            ),
            response_model=RebuildLockResponse,
        )
