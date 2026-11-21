from typing import Annotated, cast

from fastapi import APIRouter, Depends, Query, Request, Response

from search_service.contracts import (
    ActivateRebuildRequest,
    BackfillRevision,
    IndexGeneration,
    InventoryRequest,
    InventoryResponse,
    PrepareRebuildRequest,
    RebuildLockResponse,
    RebuildResponse,
    RecoverRebuildRequest,
    SearchResponse,
    SimilarRequest,
    SuggestRequest,
    SuggestResponse,
)
from search_service.errors import InvalidSearchQuery, OperationNotSupported
from search_service.http.documents import ERROR_RESPONSES
from search_service.http.security import (
    AuthorizedServiceRoute,
    RequireServicePermission,
    get_authentication_context,
)
from search_service.infrastructure.opensearch.discovery import Discovery
from search_service.infrastructure.opensearch.inventory import Inventory
from search_service.infrastructure.opensearch.rebuild import Rebuild
from search_service.security import ServicePermission
from search_service.telemetry import Telemetry


async def require_backend(request: Request) -> None:
    if request.app.state.document_store is None:
        raise OperationNotSupported("No persistent backend is configured for this operation.")


async def validate_inventory_parameters(request: Request) -> None:
    names = [name for name, _ in request.query_params.multi_items()]
    if len(names) != len(set(names)) or set(names) - {
        "page_size",
        "cursor",
        "include_deleted",
        "index_generation",
    }:
        raise InvalidSearchQuery("Unexpected or repeated inventory parameter.")


router = APIRouter(
    prefix="/internal/v1",
    tags=["internal"],
    responses=ERROR_RESPONSES,
    route_class=AuthorizedServiceRoute,
    dependencies=[Depends(require_backend)],
)


@router.get(
    "/index/rebuilds/status",
    operation_id="rebuild_status",
    response_model=RebuildLockResponse,
    dependencies=[Depends(RequireServicePermission(ServicePermission.INSPECT))],
    description="Requires search:inspect. Inspect a retained administrative lock.",
)
async def rebuild_status(request: Request) -> RebuildLockResponse:
    with cast(Telemetry, request.app.state.telemetry).operation("search.inventory"):
        return await cast(Rebuild, request.app.state.rebuild).lock_status()


@router.post(
    "/index/rebuilds/recover",
    operation_id="recover_rebuild",
    response_model=RebuildLockResponse,
    dependencies=[Depends(RequireServicePermission(ServicePermission.REBUILD))],
    description=(
        "Requires search:rebuild. After fencing the failed administrator, "
        "recover its exact operation_id and expected active generation. "
        "Unblocks the active physical index; never deletes an index."
    ),
)
async def recover_rebuild(payload: RecoverRebuildRequest, request: Request) -> RebuildLockResponse:
    with cast(Telemetry, request.app.state.telemetry).operation("search.rebuild.recover"):
        return await cast(Rebuild, request.app.state.rebuild).recover(payload)


@router.post(
    "/suggest",
    operation_id="suggest",
    response_model=SuggestResponse,
    dependencies=[Depends(RequireServicePermission(ServicePermission.SUGGEST))],
    description="Requires search:suggest. Aggregates terms only in authorized documents.",
)
async def suggest(payload: SuggestRequest, request: Request) -> SuggestResponse:
    telemetry = cast(Telemetry, request.app.state.telemetry)
    with telemetry.operation("search.suggest"):
        return await cast(Discovery, request.app.state.discovery).suggest(payload)


@router.post(
    "/similar",
    operation_id="similar",
    response_model=SearchResponse,
    dependencies=[Depends(RequireServicePermission(ServicePermission.SIMILAR))],
    description="Requires search:similar. Origin and candidates must be authorized.",
)
async def similar(payload: SimilarRequest, request: Request) -> SearchResponse:
    telemetry = cast(Telemetry, request.app.state.telemetry)
    with telemetry.operation("search.similar"):
        return await cast(Discovery, request.app.state.discovery).similar(payload)


@router.get(
    "/index/inventory",
    operation_id="inventory",
    response_model=InventoryResponse,
    dependencies=[
        Depends(RequireServicePermission(ServicePermission.INSPECT)),
        Depends(validate_inventory_parameters),
    ],
    description="Requires search:inspect. Signed PIT cursors expire; parameters are bound.",
)
async def inventory(
    request: Request,
    page_size: Annotated[int, Query(ge=1, le=1000)] = 100,
    cursor: Annotated[str | None, Query(min_length=1, max_length=16384)] = None,
    include_deleted: bool = False,
    index_generation: IndexGeneration | None = None,
) -> InventoryResponse:
    telemetry = cast(Telemetry, request.app.state.telemetry)
    with telemetry.operation("search.inventory"):
        return await cast(Inventory, request.app.state.inventory)(
            InventoryRequest(
                page_size=page_size,
                cursor=cursor,
                include_deleted=include_deleted,
                index_generation=index_generation,
            ),
            get_authentication_context(request).service_id,
        )


@router.post(
    "/index/rebuilds",
    operation_id="prepare_rebuild",
    response_model=RebuildResponse,
    dependencies=[Depends(RequireServicePermission(ServicePermission.REBUILD))],
    description="Requires search:rebuild. Creates and seeds a physical candidate; no deletion.",
)
async def prepare_rebuild(payload: PrepareRebuildRequest, request: Request) -> RebuildResponse:
    with cast(Telemetry, request.app.state.telemetry).operation("search.rebuild.prepare"):
        return await cast(Rebuild, request.app.state.rebuild).prepare(payload)


@router.put(
    "/index/rebuilds/{generation}/documents",
    operation_id="backfill_rebuild",
    status_code=204,
    dependencies=[Depends(RequireServicePermission(ServicePermission.REBUILD))],
    description="Requires search:rebuild. Producer backfill, monotonic source revisions.",
)
async def backfill_rebuild(
    generation: IndexGeneration, payload: BackfillRevision, request: Request
) -> Response:
    with cast(Telemetry, request.app.state.telemetry).operation("search.rebuild.backfill"):
        await cast(Rebuild, request.app.state.rebuild).backfill(generation, payload)
    return Response(status_code=204)


@router.post(
    "/index/rebuilds/{generation}/verify",
    operation_id="verify_rebuild",
    response_model=RebuildResponse,
    dependencies=[Depends(RequireServicePermission(ServicePermission.REBUILD))],
    description="Requires search:rebuild. Reconciles and returns a logical manifest checksum.",
)
async def verify_rebuild(generation: IndexGeneration, request: Request) -> RebuildResponse:
    with cast(Telemetry, request.app.state.telemetry).operation("search.rebuild.verify"):
        return await cast(Rebuild, request.app.state.rebuild).verify(generation)


@router.post(
    "/index/rebuilds/{generation}/activate",
    operation_id="activate_rebuild",
    response_model=RebuildResponse,
    dependencies=[Depends(RequireServicePermission(ServicePermission.REBUILD))],
    description=(
        "Requires search:rebuild. Drains writes, reconciles, verifies manifest and "
        "atomically switches alias. Retains old index. Same path for rollback."
    ),
)
async def activate_rebuild(
    generation: IndexGeneration, payload: ActivateRebuildRequest, request: Request
) -> RebuildResponse:
    with cast(Telemetry, request.app.state.telemetry).operation("search.rebuild.activate"):
        return await cast(Rebuild, request.app.state.rebuild).activate(generation, payload)
