import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from search_service.application.documents import (
    DeleteDocument,
    IndexDocument,
    SearchDocuments,
    delete_document_unavailable,
    index_document_unavailable,
    search_documents_unavailable,
)
from search_service.application.health import RuntimeHealth
from search_service.config import Settings
from search_service.http.documents import router as documents_router
from search_service.http.exception_handlers import register_exception_handlers
from search_service.http.middleware import RequestIdMiddleware
from search_service.http.routes import router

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

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting service=%s version=%s environment=%s",
            settings.service_name,
            settings.version,
            settings.environment,
        )
        health.started = True
        try:
            yield
        finally:
            health.started = False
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
    app.state.index_document = (
        index_document if index_document is not None else index_document_unavailable
    )
    app.state.delete_document = (
        delete_document if delete_document is not None else delete_document_unavailable
    )
    app.state.search_documents = (
        search_documents if search_documents is not None else search_documents_unavailable
    )
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)
    app.include_router(router)
    app.include_router(documents_router)
    return app
