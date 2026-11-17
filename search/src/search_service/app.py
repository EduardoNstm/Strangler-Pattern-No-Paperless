import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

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
from search_service.errors import ApplicationError
from search_service.http.documents import router as documents_router
from search_service.http.exception_handlers import register_exception_handlers
from search_service.http.middleware import RequestIdMiddleware
from search_service.http.routes import router
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.search import OpenSearchTextSearch
from search_service.infrastructure.opensearch.store import OpenSearchStore

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    index_document: IndexDocument | None = None,
    delete_document: DeleteDocument | None = None,
    search_documents: SearchDocuments | None = None,
) -> FastAPI:
    settings = settings if settings is not None else Settings()
    health = RuntimeHealth()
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
        health.checks.append(store.is_ready)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting service=%s version=%s environment=%s",
            settings.service_name,
            settings.version,
            settings.environment,
        )
        try:
            if store is not None:
                try:
                    await store.initialize()
                except ApplicationError as exc:
                    logger.error("Document index initialization failed code=%s", exc.code)
            health.started = True
            yield
        finally:
            health.started = False
            if store is not None:
                await store.close()
            logger.info("Stopped service=%s", settings.service_name)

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
    app.state.index_document = (
        index_document
        if index_document is not None
        else (writer.index if writer is not None else index_document_unavailable)
    )
    app.state.delete_document = (
        delete_document
        if delete_document is not None
        else (writer.delete if writer is not None else delete_document_unavailable)
    )
    app.state.search_documents = search_documents
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)
    app.include_router(router)
    app.include_router(documents_router)
    return app
