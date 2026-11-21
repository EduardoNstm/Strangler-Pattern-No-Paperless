"""Bounded, read-only health probe for the external index actually serving reads."""

from dataclasses import replace

from documents.models import SearchRuntimeState
from documents.search.cutover import public_contract_ready
from documents.search.remote.client import SearchClient
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.schemas import SearchAuthorizationScope
from documents.search.remote.schemas import SearchQuery


def check_external_search_index():
    config = SearchServiceConfig.from_settings()
    config = replace(
        config,
        connect_timeout=min(config.connect_timeout, 1.0),
        read_timeout=min(config.read_timeout, 2.0),
        operation_timeout=2.0,
    )
    with SearchClient(config) as client:
        capabilities = client.get_capabilities(include_search_features=True)
        if not (
            config.external_indexing_enabled
            and public_contract_ready(capabilities.search_features)
            and all(capabilities.capabilities.model_dump().values())
        ):
            raise SearchResponseError("External search has an incompatible contract.")
        runtime = SearchRuntimeState.objects.filter(pk=1).first()
        if runtime and runtime.generation and (
            runtime.generation != capabilities.index_generation
        ):
            raise SearchResponseError("External search index generation changed.")
        response = client.search_documents(
            SearchQuery(query="readiness"),
            scope=SearchAuthorizationScope(user_id=1, allowed_document_ids=()),
        )
        if response.results or response.pagination.total:
            raise SearchResponseError("External search readiness violated its scope.")
