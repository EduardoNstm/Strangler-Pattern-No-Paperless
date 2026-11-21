import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from search_service.application.documents import (
    DeleteDocument,
    DocumentWriter,
    IndexDocument,
    SearchDocuments,
    delete_document_unavailable,
    index_document_unavailable,
)
from search_service.application.health import RuntimeHealth
from search_service.application.search import DocumentSearcher
from search_service.config import Settings
from search_service.contracts import ImplementedCapabilities
from search_service.errors import ApplicationError
from search_service.http.capabilities import router as capabilities_router
from search_service.http.documents import router as documents_router
from search_service.http.exception_handlers import register_exception_handlers
from search_service.http.middleware import RequestIdMiddleware
from search_service.http.operations import router as operations_router
from search_service.http.routes import router
from search_service.http.security import ServiceAuthenticationMiddleware
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.discovery import Discovery
from search_service.infrastructure.opensearch.inventory import Inventory
from search_service.infrastructure.opensearch.rebuild import Rebuild
from search_service.infrastructure.opensearch.search import OpenSearchTextSearch
from search_service.infrastructure.opensearch.store import OpenSearchStore
from search_service.logging import service_context
from search_service.security import ServiceAuthenticator
from search_service.telemetry import Telemetry, current_telemetry

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    index_document: IndexDocument | None = None,
    delete_document: DeleteDocument | None = None,
    search_documents: SearchDocuments | None = None,
    telemetry: Telemetry | None = None,
) -> FastAPI:
    settings = settings if settings is not None else Settings()
    telemetry = telemetry if telemetry is not None else Telemetry(settings)
    health = RuntimeHealth()
    capabilities = ImplementedCapabilities(
        synchronous_indexing=index_document is None,
        persistent_tombstones=delete_document is None,
        monotonic_source_versions=index_document is None and delete_document is None,
        idempotent_replay=index_document is None and delete_document is None,
        payload_checksum=index_document is None,
        authorization_before_pagination=search_documents is None,
    )
    store = (
        OpenSearchStore(create_client(settings), settings)
        if index_document is None or delete_document is None or search_documents is None
        else None
    )
    writer = (
        DocumentWriter(store, conflict_retries=settings.opensearch_conflict_retries)
        if store is not None
        else None
    )
    if search_documents is None:
        assert store is not None
        search_documents = DocumentSearcher(OpenSearchTextSearch(store))
    if store is not None:

        async def backend_ready() -> bool:
            assert store is not None
            available = await store.is_ready()
            with telemetry.protect("metrics"):
                if telemetry.metrics is not None:
                    telemetry.metrics.backend_available.set(int(available))
            return available

        health.checks.append(backend_ready)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        telemetry_token = current_telemetry.set(telemetry)
        service_token = service_context.set((settings.service_name, settings.environment))
        telemetry.start()
        logger.info(
            "Starting service=%s version=%s environment=%s",
            settings.service_name,
            settings.version,
            settings.environment,
            extra={"operation": "service.start", "status": "success"},
        )
        logger.info(
            "Observability configured tracing=%s exporter=%s metrics=%s",
            not settings.otel_sdk_disabled,
            settings.otel_traces_exporter,
            settings.metrics_enabled,
            extra={
                "operation": "telemetry.start",
                "status": "success",
            },
        )
        try:
            if store is not None:
                if settings.embedding_model_path is not None:
                    try:
                        await asyncio.to_thread(store.embeddings.load)
                    except ImportError, OSError, ValueError, RuntimeError:
                        logger.error(
                            "Embedding model initialization failed",
                            extra={"operation": "embedding.load", "status": "failure"},
                        )
                try:
                    await store.initialize()
                except ApplicationError as exc:
                    logger.error(
                        "Document index initialization failed code=%s",
                        exc.code,
                        extra={
                            "operation": "service.start",
                            "status": "failure",
                            "error_code": exc.code,
                        },
                    )
            health.started = True
            yield
        finally:
            health.started = False
            try:
                if store is not None:
                    await store.close()
            finally:
                await telemetry.shutdown()
                logger.info(
                    "Stopped service=%s",
                    settings.service_name,
                    extra={"operation": "service.stop", "status": "success"},
                )
                service_context.reset(service_token)
                current_telemetry.reset(telemetry_token)

    app = FastAPI(
        title=settings.service_name,
        version=settings.version,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/internal/v1/openapi.json",
    )
    app.state.settings = settings
    app.state.health = health
    app.state.document_store = store
    if store is not None:
        app.state.discovery = Discovery(store)
        app.state.inventory = Inventory(store)
        app.state.rebuild = Rebuild(store, app.state.inventory)
    app.state.implemented_capabilities = capabilities
    app.state.telemetry = telemetry
    app.state.index_document = telemetry.instrument(
        "search.index.document",
        (
            index_document
            if index_document is not None
            else (writer.index if writer is not None else index_document_unavailable)
        ),
    )
    app.state.delete_document = telemetry.instrument(
        "search.delete.document",
        (
            delete_document
            if delete_document is not None
            else (writer.delete if writer is not None else delete_document_unavailable)
        ),
    )
    app.state.search_documents = telemetry.instrument("search.documents", search_documents)
    app.add_middleware(
        ServiceAuthenticationMiddleware,
        authenticator=ServiceAuthenticator(settings.service_credentials),
        protect_metrics=settings.metrics_enabled,
    )
    app.add_middleware(RequestIdMiddleware, telemetry=telemetry)
    register_exception_handlers(app)
    app.include_router(router)
    app.include_router(documents_router)
    app.include_router(capabilities_router)
    app.include_router(operations_router)
    if settings.metrics_enabled:

        async def metrics_endpoint(request: Request) -> Response:
            if telemetry.metrics is None:
                return Response(status_code=503)
            return Response(
                generate_latest(telemetry.metrics.registry),
                headers={"Content-Type": CONTENT_TYPE_LATEST},
            )

        # Operational endpoint: excluded from the business API schema, protected by SEARCH-07.
        app.router.routes.append(Route("/metrics", metrics_endpoint, methods=["GET"]))
    return app
