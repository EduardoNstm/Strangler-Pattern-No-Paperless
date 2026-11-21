from typing import cast

from fastapi import APIRouter, Depends, Request

from search_service.contracts import (
    CHECKSUM_ALGORITHM,
    CONTRACT_VERSION,
    CapabilitiesResponse,
    ImplementedCapabilities,
    SearchFeatures,
)
from search_service.embeddings import MODEL_ID
from search_service.errors import OperationNotSupported
from search_service.http.documents import ERROR_RESPONSES
from search_service.http.security import AuthenticatedServiceRoute, RequireAuthenticatedService
from search_service.infrastructure.opensearch.schema import SCHEMA_VERSION
from search_service.infrastructure.opensearch.store import OpenSearchStore
from search_service.infrastructure.opensearch.vector import VectorSearch

router = APIRouter(
    prefix="/internal/v1",
    tags=["internal"],
    responses=ERROR_RESPONSES,
    route_class=AuthenticatedServiceRoute,
)


@router.get(
    "/capabilities",
    operation_id="get_capabilities",
    response_model=CapabilitiesResponse,
    summary="Inspect the active synchronous contract and physical index generation",
    dependencies=[Depends(RequireAuthenticatedService())],
    response_model_exclude_none=True,
    description=(
        "Requires an authenticated service credential. Reports only implemented capabilities; "
        "does not grant permissions to use them. index_generation is the active physical index "
        "UUID used in completed PUT receipts. Backend failures return 503 instead of an invented "
        "generation. No asynchronous operations or polling API are available."
        " include_search_features=true opts into bounded internal search-mode capabilities; "
        "the default response retains the original producer contract. No claim of public API "
        "equivalence or permission to enable external mode is made."
    ),
)
async def get_capabilities(
    request: Request, include_search_features: bool = False
) -> CapabilitiesResponse:
    store = cast(OpenSearchStore | None, request.app.state.document_store)
    if store is None:
        raise OperationNotSupported("No index generation provider is configured.")
    return CapabilitiesResponse(
        contract_version=CONTRACT_VERSION,
        schema_version=SCHEMA_VERSION,
        index_generation=await store.get_generation(),
        checksum_algorithm=CHECKSUM_ALGORITHM,
        capabilities=cast(ImplementedCapabilities, request.app.state.implemented_capabilities),
        search_features=(
            SearchFeatures(
                public_query_contract_version=1,
                substring_filters=True,
                search_language=store.settings.public_search_language,
                modes=["lexical", "simple", "title", "advanced"],
                ast_versions=[1],
                typed_custom_field_filters=True,
                relative_dates=True,
                public_highlights=True,
                advanced_cjk=True,
                stemming=store.settings.public_search_language != "none",
                suggest=True,
                similar=True,
                inventory=True,
                rebuild=True,
                strategies=["lexical", "semantic", "hybrid"]
                if (await VectorSearch(store).ready())
                else ["lexical"],
                embedding_model=MODEL_ID if store.embeddings.ready else None,
            )
            if include_search_features
            and request.app.state.implemented_capabilities.authorization_before_pagination
            else None
        ),
    )
