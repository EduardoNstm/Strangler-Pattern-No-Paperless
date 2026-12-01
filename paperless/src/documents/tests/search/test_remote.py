from __future__ import annotations

import datetime as dt
import json
import logging
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

import httpx
import pytest
from pydantic import ValidationError

from documents.search.remote import DocumentPayload
from documents.search.remote import SearchAuthorizationScope
from documents.search.remote import SearchClient
from documents.search.remote import SearchPagination
from documents.search.remote import SearchQuery
from documents.search.remote import SearchResponse
from documents.search.remote import SearchServiceConfig
from documents.search.remote import SearchSort
from documents.search.remote.client import _retry_after
from documents.search.remote.exceptions import ExternalIndexingDisabledError
from documents.search.remote.exceptions import SearchAuthenticationError
from documents.search.remote.exceptions import SearchAuthorizationError
from documents.search.remote.exceptions import SearchConfigurationError
from documents.search.remote.exceptions import SearchConnectionError
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchNotFoundError
from documents.search.remote.exceptions import SearchRateLimitError
from documents.search.remote.exceptions import SearchRemoteError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.exceptions import SearchScopeContractError
from documents.search.remote.exceptions import SearchTimeoutError
from documents.search.remote.exceptions import SearchUnavailableError
from documents.search.remote.exceptions import SearchVersionConflictError
from documents.search.remote.schemas import SearchFilters
from paperless.network import PinnedHostHTTPTransport
from paperless.network import create_pinned_httpx_client
from paperless_testing.search_contract import completed_receipt

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pytest_django.fixtures import Settings
    from pytest_httpx import HTTPXMock

REQUEST_ID = "60c64715-0c0e-410c-b195-a32e662979a8"


@pytest.fixture
def config() -> SearchServiceConfig:
    return SearchServiceConfig(
        url="https://search.internal:8080/prefix/",
        token="test-service-token",
        external_indexing_enabled=True,
    )


@pytest.fixture
def client(
    config: SearchServiceConfig,
    httpx_mock: HTTPXMock,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[SearchClient]:
    # pytest-httpx patches HTTPTransport. Bypass the DNS-pinning override so
    # contract tests inspect the original request without resolving a real host.
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )
    with SearchClient(config) as instance:
        yield instance


@pytest.fixture
def document() -> DocumentPayload:
    return DocumentPayload(
        source_version=3,
        title="Relatório",
        content="sensitive OCR text",
        created_at=dt.datetime(2026, 6, 7, tzinfo=dt.UTC),
        modified_at=dt.datetime(2026, 11, 17, 9, 30, tzinfo=dt.UTC),
        correspondent_id=None,
        document_type_id=None,
        owner_id=42,
        tag_ids=[2, 9],
    )


@pytest.fixture
def query() -> SearchQuery:
    return SearchQuery(query="banco de dados")


def search_scope(*ids: int) -> SearchAuthorizationScope:
    return SearchAuthorizationScope(user_id=1, allowed_document_ids=ids)


def search_page() -> dict:
    return {
        "pagination": {"page": 1, "page_size": 20, "total": 2},
        "results": [
            {
                "document_id": document_id,
                "score": score,
                "snippet": "banco de dados",
                "highlights": [
                    {
                        "field": "content",
                        "fragment": "banco de dados",
                        "spans": [{"start": 0, "end": 14}],
                    },
                ],
            }
            for document_id, score in [(52, 0.9), (51, 0.5)]
        ],
    }


class TestConfiguration:
    @pytest.mark.parametrize("enabled", ["false", "true"])
    def test_django_starts_without_http_requests(self, enabled: str) -> None:
        environment = {
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[3]),
            "PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED": enabled,
            "PAPERLESS_SEARCH_SERVICE_URL": "https://search.invalid"
            if enabled == "true"
            else "",
            "PAPERLESS_SEARCH_SERVICE_TOKEN": "test-startup-token"
            if enabled == "true"
            else "",
            "PAPERLESS_SEARCH_SERVICE_TIMEOUT": "12.5",
            "PAPERLESS_SEARCH_SERVICE_CONNECT_TIMEOUT": "2.5",
            "DJANGO_SETTINGS_MODULE": "paperless.settings",
        }
        script = """
from unittest.mock import patch
with patch('socket.getaddrinfo', side_effect=AssertionError('DNS during startup')):
    with patch('httpx.Client', side_effect=AssertionError('HTTP during startup')):
        import django
        django.setup()
        from documents.search.remote import SearchClient
        with SearchClient() as client:
            assert client.config.read_timeout == 12.5
            assert client.config.connect_timeout == 2.5
            assert client._session is None
print('initialized')
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            env=environment,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        assert result.stdout.strip() == "initialized"

    @pytest.mark.parametrize(
        "url",
        ["https://search.internal", "http://search:8080/", "http://[::1]:8080/api"],
    )
    def test_valid_urls(self, url: str) -> None:
        with mock.patch("socket.getaddrinfo", side_effect=AssertionError("network")):
            assert SearchServiceConfig(url=url).url == url

    @pytest.mark.parametrize(
        "url",
        [
            "search:8080",
            "ftp://search",
            "https://",
            "https://search:bad",
            "https://search:0",
            "https://user:secret@search",
            "https://search/?token=secret",
            "https://search/#secret",
            "https://sea rch",
            "https://search\n",
            "https://search\\other",
        ],
    )
    def test_invalid_urls(self, url: str) -> None:
        with pytest.raises(SearchConfigurationError):
            SearchServiceConfig(url=url)

    @pytest.mark.parametrize(
        "timeout",
        [
            -1,
            0,
            float("inf"),
            float("nan"),
            True,
            "bad",
        ],
    )
    @pytest.mark.parametrize("name", ["connect_timeout", "read_timeout"])
    def test_invalid_timeout(self, name: str, timeout: object) -> None:
        with pytest.raises(SearchConfigurationError):
            SearchServiceConfig(**{name: timeout})

    @pytest.mark.parametrize("token", ["", "bad token", "secret\r\nHeader: value"])
    def test_missing_or_invalid_credential(self, token: str) -> None:
        with pytest.raises(SearchConfigurationError):
            SearchServiceConfig(
                url="https://search",
                token=token,
                external_indexing_enabled=True,
            )

    def test_missing_url_when_indexing_is_enabled(self) -> None:
        with pytest.raises(SearchConfigurationError):
            SearchServiceConfig(token="test-token", external_indexing_enabled=True)

    def test_disabled_writes_need_no_connection(
        self,
        document: DocumentPayload,
    ) -> None:
        with (
            mock.patch("socket.getaddrinfo", side_effect=AssertionError("network")),
            mock.patch("httpx.Client") as session,
            SearchClient(SearchServiceConfig()) as instance,
        ):
            with pytest.raises(ExternalIndexingDisabledError):
                instance.upsert_document(51, document)
            with pytest.raises(ExternalIndexingDisabledError):
                instance.delete_document(51, source_version=3)
            session.assert_not_called()

    def test_query_requires_credential_even_with_writes_disabled(
        self,
        query: SearchQuery,
    ) -> None:
        with SearchClient(SearchServiceConfig()) as instance:
            with pytest.raises(SearchConfigurationError):
                instance.search_documents(query, scope=search_scope(52, 51))

    def test_settings_are_used_lazily(self, settings: Settings) -> None:
        settings.SEARCH_SERVICE_URL = "https://search"
        settings.SEARCH_SERVICE_TOKEN = "settings-token"
        settings.SEARCH_SERVICE_CONNECT_TIMEOUT = 2.5
        settings.SEARCH_SERVICE_TIMEOUT = 12.0
        settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
        with mock.patch("httpx.Client") as session:
            instance = SearchClient()
        assert instance.config.url == "https://search"
        assert instance.config.connect_timeout == 2.5
        assert instance.config.read_timeout == 12.0
        assert not instance.config.external_indexing_enabled
        assert "settings-token" not in repr(instance.config)
        session.assert_not_called()


class TestUpsert:
    @pytest.mark.parametrize("payload", [None, {}])
    def test_requires_a_document_dto(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
        payload: object,
    ) -> None:
        with pytest.raises(SearchContractError):
            client.upsert_document(51, payload)
        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("status", [201, 202, 204, 205])
    def test_unexpected_success_status(
        self,
        client: SearchClient,
        document: DocumentPayload,
        httpx_mock: HTTPXMock,
        status: int,
    ) -> None:
        httpx_mock.add_response(status_code=status)
        with pytest.raises(SearchResponseError) as failure:
            client.upsert_document(51, document)
        assert failure.value.status_code == status

    def test_contract(
        self,
        client: SearchClient,
        document: DocumentPayload,
        httpx_mock: HTTPXMock,
    ) -> None:
        status = 200
        body = json.dumps(completed_receipt(51, document)).encode()
        httpx_mock.add_response(
            status_code=status,
            content=body,
            headers={"X-Request-ID": REQUEST_ID},
        )
        result = client.upsert_document(51, document, request_id=REQUEST_ID)
        request = httpx_mock.get_request()
        assert request.method == "PUT"
        assert (
            str(request.url)
            == "https://search.internal:8080/prefix/internal/v1/index/documents/51"
        )
        assert request.headers["Authorization"] == "Bearer test-service-token"
        assert request.headers["X-Request-ID"] == REQUEST_ID
        assert request.headers["Content-Type"] == "application/json"
        assert "Cookie" not in request.headers
        assert json.loads(request.content) == {
            "source_version": 3,
            "title": "Relatório",
            "content": "sensitive OCR text",
            "created_at": "2026-06-07T00:00:00Z",
            "modified_at": "2026-11-17T09:30:00Z",
            "correspondent_id": None,
            "document_type_id": None,
            "tag_ids": [2, 9],
            "owner_id": 42,
        }
        assert result.document_id == 51
        assert result.source_version == 3
        assert result.status == "completed"
        assert result.status_code == status
        assert result.request_id == REQUEST_ID

    @pytest.mark.parametrize(
        "body",
        [
            b"",
            b"not-json",
            b"[]",
            b"{}",
            b'{"document_id":52,"version":3}',
            b'{"document_id":51,"version":2}',
        ],
    )
    def test_invalid_receipt(
        self,
        client: SearchClient,
        document: DocumentPayload,
        httpx_mock: HTTPXMock,
        body: bytes,
    ) -> None:
        httpx_mock.add_response(content=body)
        with pytest.raises(SearchResponseError):
            client.upsert_document(51, document)

    def test_serialization_failure_sends_nothing(
        self,
        client: SearchClient,
        document: DocumentPayload,
        httpx_mock: HTTPXMock,
    ) -> None:
        invalid = document.model_copy(update={"content": object()})
        with pytest.raises(SearchContractError):
            client.upsert_document(51, invalid)
        assert httpx_mock.get_requests() == []

    def test_naive_datetime_is_rejected(self, document: DocumentPayload) -> None:
        with pytest.raises(ValidationError):
            DocumentPayload(
                **{**document.model_dump(), "modified_at": dt.datetime(2026, 1, 1)},
            )


class TestDelete:
    def test_contract(self, client: SearchClient, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(status_code=204)
        result = client.delete_document(51, source_version=3)
        request = httpx_mock.get_request()
        assert request.method == "DELETE"
        assert request.url.path == "/prefix/internal/v1/index/documents/51"
        assert request.headers["Authorization"] == "Bearer test-service-token"
        assert request.content == b""
        assert dict(request.url.params) == {"source_version": "3"}
        assert result.source_version == 3
        assert result.status == "completed"

    def test_repeated_delete_uses_remote_result(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
    ) -> None:
        httpx_mock.add_response(status_code=204)
        httpx_mock.add_response(status_code=404)
        assert client.delete_document(51, source_version=3).status == "completed"
        with pytest.raises(SearchNotFoundError) as failure:
            client.delete_document(51, source_version=3)
        assert failure.value.status_code == 404
        assert not failure.value.retryable

    @pytest.mark.parametrize("document_id", [0, -1, True, "../51"])
    def test_invalid_id(self, client: SearchClient, document_id: object) -> None:
        with pytest.raises(SearchContractError):
            client.delete_document(document_id, source_version=3)

    @pytest.mark.parametrize("version", [None, 0, -1, True, "3", 2**63])
    def test_invalid_version(self, client: SearchClient, version: object) -> None:
        with pytest.raises(SearchContractError):
            client.delete_document(51, source_version=version)

    def test_no_content_response_with_body_is_rejected(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
    ) -> None:
        httpx_mock.add_response(status_code=204, content=b"unexpected")
        with pytest.raises(SearchResponseError):
            client.delete_document(51, source_version=3)


class TestSearch:
    def test_unexpected_success_status(
        self,
        client: SearchClient,
        query: SearchQuery,
        httpx_mock: HTTPXMock,
    ) -> None:
        httpx_mock.add_response(status_code=202)
        with pytest.raises(SearchResponseError) as failure:
            client.search_documents(query, scope=search_scope(52, 51))
        assert failure.value.status_code == 202

    def test_invalid_filter_date_range(self) -> None:
        with pytest.raises(ValidationError):
            SearchFilters(
                created_at_from=dt.datetime(2026, 12, 31, tzinfo=dt.UTC),
                created_at_to=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            )

    def test_contract(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
    ) -> None:
        page = search_page()
        page.update(pagination={"page": 2, "page_size": 2, "total": 4})
        httpx_mock.add_response(json=page)
        query = SearchQuery(
            query="banco de dados",
            filters=SearchFilters(
                document_type_ids=[4],
                correspondent_ids=[5],
                tag_ids=[6, 7],
                created_at_from=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
                created_at_to=dt.datetime(2026, 12, 31, tzinfo=dt.UTC),
            ),
            sort=SearchSort(field="relevance", direction="desc"),
            pagination=SearchPagination(page=2, page_size=2),
        )
        result = client.search_documents(query, scope=search_scope(52, 51, 50, 49))
        request = httpx_mock.get_request()
        assert request.method == "POST"
        assert request.url.path == "/prefix/internal/v1/search"
        assert json.loads(request.content) == {
            "query": "banco de dados",
            "authorization_scope": {"allowed_document_ids": [52, 51, 50, 49]},
            "filters": {
                "document_type_ids": [4],
                "correspondent_ids": [5],
                "tag_ids": [6, 7],
                "created_at_from": "2026-01-01T00:00:00Z",
                "created_at_to": "2026-12-31T00:00:00Z",
            },
            "sort": {"field": "relevance", "direction": "desc"},
            "pagination": {"page": 2, "page_size": 2},
        }
        assert [hit.document_id for hit in result.results] == [52, 51]
        assert [hit.score for hit in result.results] == [0.9, 0.5]
        assert result.results[0].snippet == "banco de dados"
        assert result.results[0].highlights[0].fragment == "banco de dados"
        assert result.pagination.total == 4
        assert result.pagination.page == 2

    def test_empty_scope_is_preserved(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
    ) -> None:
        page = search_page()
        page.update(results=[], pagination={"page": 1, "page_size": 20, "total": 0})
        httpx_mock.add_response(json=page)
        result = client.search_documents(
            SearchQuery(query="banco de dados"),
            scope=search_scope(),
        )
        assert (
            json.loads(httpx_mock.get_request().content)["authorization_scope"][
                "allowed_document_ids"
            ]
            == []
        )
        assert result.results == []
        assert result.pagination.total == 0

    def test_missing_scope_is_rejected(self, client: SearchClient) -> None:
        with pytest.raises(TypeError):
            client.search_documents(SearchQuery(query="anything"))

    @pytest.mark.parametrize("scope", [None, (True,), ("51",), (-1,), (0,), (2**63,)])
    def test_invalid_scope(self, scope: object) -> None:
        with pytest.raises(ValidationError):
            SearchAuthorizationScope(user_id=1, allowed_document_ids=scope)

    def test_untyped_scope_is_rejected(self, client: SearchClient) -> None:
        with pytest.raises(SearchScopeContractError):
            client.search_documents(SearchQuery(query="anything"), scope=None)

    @pytest.mark.parametrize(
        "changes",
        [
            {"results": None},
            {"pagination": {"page": 1, "page_size": 20, "total": "2"}},
            {"pagination": {"page": 1, "page_size": 20, "total": -1}},
            {"pagination": {"page": 1, "page_size": 20, "total": 3}},
            {"pagination": {"page": 2, "page_size": 20, "total": 2}},
            {"pagination": {"page": 1, "page_size": 1, "total": 2}},
            {"pagination": {"page": 1, "page_size": 20}},
            {"unexpected": "field"},
        ],
    )
    def test_incompatible_responses(
        self,
        client: SearchClient,
        query: SearchQuery,
        httpx_mock: HTTPXMock,
        changes: dict,
    ) -> None:
        httpx_mock.add_response(json={**search_page(), **changes})
        with pytest.raises(SearchResponseError):
            client.search_documents(query, scope=search_scope(52, 51))

    def test_out_of_scope_result_is_rejected(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
    ) -> None:
        httpx_mock.add_response(json=search_page())
        with pytest.raises(SearchResponseError):
            client.search_documents(
                SearchQuery(query="banco de dados"),
                scope=search_scope(),
            )

    def test_read_does_not_enable_indexing(
        self,
        client: SearchClient,
        query: SearchQuery,
        httpx_mock: HTTPXMock,
    ) -> None:
        client.config = replace(client.config, external_indexing_enabled=False)
        httpx_mock.add_response(json=search_page())
        assert (
            client.search_documents(query, scope=search_scope(52, 51)).pagination.total
            == 2
        )
        with pytest.raises(ExternalIndexingDisabledError):
            client.delete_document(51, source_version=3)


class TestResilience:
    @pytest.mark.parametrize("status", [200, 204, 401])
    def test_echoed_credential_is_not_used_as_request_id(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
        caplog: pytest.LogCaptureFixture,
        status: int,
    ) -> None:
        caplog.set_level(logging.INFO, logger="paperless.search.remote")
        client.config = replace(client.config, token=REQUEST_ID)
        httpx_mock.add_response(
            status_code=status,
            content=b"",
            headers={"X-Request-ID": REQUEST_ID},
        )
        if status == 204:
            assert client.delete_document(51, source_version=3).request_id is None
        else:
            with pytest.raises(
                (SearchAuthenticationError, SearchResponseError),
            ) as failure:
                client.delete_document(51, source_version=3)
            assert failure.value.request_id is None
        assert REQUEST_ID not in caplog.text

    @pytest.mark.parametrize(
        ("status", "error_type", "retryable"),
        [
            (400, SearchContractError, False),
            (401, SearchAuthenticationError, False),
            (403, SearchAuthorizationError, False),
            (404, SearchNotFoundError, False),
            (409, SearchVersionConflictError, False),
            (422, SearchContractError, False),
            (429, SearchRateLimitError, True),
            (500, SearchUnavailableError, True),
            (502, SearchUnavailableError, True),
            (503, SearchUnavailableError, True),
            (504, SearchUnavailableError, True),
            (501, SearchRemoteError, False),
            (302, SearchRemoteError, False),
        ],
    )
    @pytest.mark.parametrize("operation", ["upsert", "delete", "search"])
    def test_http_errors_make_one_attempt(
        self,
        client: SearchClient,
        document: DocumentPayload,
        query: SearchQuery,
        httpx_mock: HTTPXMock,
        status: int,
        error_type: type[Exception],
        *,
        retryable: bool,
        operation: str,
    ) -> None:
        httpx_mock.add_response(
            status_code=status,
            headers={
                "Retry-After": "15",
                "Location": "https://other-service/",
                "X-Request-ID": REQUEST_ID,
            },
        )
        calls = {
            "upsert": lambda: client.upsert_document(51, document),
            "delete": lambda: client.delete_document(51, source_version=3),
            "search": lambda: client.search_documents(
                query,
                scope=search_scope(52, 51),
            ),
        }
        with pytest.raises(error_type) as failure:
            calls[operation]()
        assert failure.value.status_code == status
        assert failure.value.retryable is retryable
        assert failure.value.retry_after == 15
        assert failure.value.request_id == REQUEST_ID
        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.parametrize(
        ("transport_error", "error_type", "retryable"),
        [
            (httpx.ConnectError, SearchConnectionError, True),
            (httpx.ReadError, SearchConnectionError, True),
            (httpx.ConnectTimeout, SearchTimeoutError, True),
            (httpx.ReadTimeout, SearchTimeoutError, True),
            (httpx.PoolTimeout, SearchTimeoutError, True),
            (httpx.RemoteProtocolError, SearchConnectionError, True),
        ],
    )
    def test_transport_errors(
        self,
        client: SearchClient,
        document: DocumentPayload,
        httpx_mock: HTTPXMock,
        transport_error: type[httpx.HTTPError],
        error_type: type[Exception],
        *,
        retryable: bool,
    ) -> None:
        httpx_mock.add_exception(transport_error("sensitive provider detail"))
        with pytest.raises(error_type) as failure:
            client.upsert_document(51, document)
        assert failure.value.retryable is retryable
        assert "sensitive" not in str(failure.value)
        assert failure.value.__suppress_context__
        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.parametrize("value", [None, "invalid", "nan", "inf", "1e999"])
    def test_invalid_retry_after(self, value: str | None) -> None:
        assert _retry_after(value) is None

    def test_retry_after_http_date(self) -> None:
        now = dt.datetime.now(dt.UTC)
        deadline = now + dt.timedelta(seconds=30)
        value = deadline.strftime("%a, %d %b %Y %H:%M:%S GMT")
        assert 28 <= _retry_after(value) <= 30
        assert _retry_after("-1") == 0
        assert _retry_after("Wed, 01 Jan 2020 00:00:00 GMT") == 0

    def test_logs_and_exceptions_do_not_expose_payloads(
        self,
        client: SearchClient,
        document: DocumentPayload,
        httpx_mock: HTTPXMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO, logger="paperless.search.remote")
        httpx_mock.add_response(
            status_code=401,
            text="test-service-token sensitive OCR text private-snippet",
            headers={"X-Request-ID": "test-service-token"},
        )
        with pytest.raises(SearchAuthenticationError) as failure:
            client.upsert_document(51, document)
        output = caplog.text + str(failure.value) + repr(document) + str(document)
        assert "test-service-token" not in output
        assert "sensitive OCR text" not in output
        assert "private-snippet" not in output
        assert "Authorization" not in output
        assert "SearchAuthenticationError" in caplog.text

    def test_invalid_request_id_sends_nothing(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
    ) -> None:
        with pytest.raises(SearchContractError):
            client.delete_document(
                51,
                source_version=3,
                request_id="invalid\r\nHeader: value",
            )
        assert httpx_mock.get_requests() == []


class TestLifecycle:
    def test_reuses_connections_and_closes(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
    ) -> None:
        httpx_mock.add_response(status_code=204)
        httpx_mock.add_response(status_code=204)
        with mock.patch(
            "documents.search.remote.client.create_pinned_httpx_client",
            wraps=create_pinned_httpx_client,
        ) as factory:
            client.delete_document(51, source_version=3)
            session = client._session
            client.delete_document(52, source_version=3)
        factory.assert_called_once()
        assert session is client._session
        assert session.timeout.connect == 5.0
        assert session.timeout.read == 30.0
        assert not session.follow_redirects
        assert factory.call_args.kwargs["trust_env"] is False
        assert "verify" not in factory.call_args.kwargs
        client.close()
        assert session.is_closed

    def test_rebuilds_session_after_fork(
        self,
        client: SearchClient,
        httpx_mock: HTTPXMock,
    ) -> None:
        httpx_mock.add_response(status_code=204)
        httpx_mock.add_response(status_code=204)
        client.delete_document(51, source_version=3)
        parent_session = client._session
        with mock.patch("documents.search.remote.client.os.getpid", return_value=-1):
            client.delete_document(52, source_version=3)
        assert parent_session.is_closed
        assert client._session is not parent_session


def test_search_response_uses_search02_contract() -> None:
    result = SearchResponse.model_validate_json(json.dumps(search_page()))
    assert json.loads(result.model_dump_json()) == search_page()
    assert set(type(result).model_fields) == {
        "results",
        "pagination",
        "index_generation",
    }
