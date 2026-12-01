from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from search_service.application.health import RuntimeHealth
from search_service.config import Settings
from search_service.contracts import ErrorResponse
from search_service.errors import ApplicationError

router = APIRouter(prefix="/health", tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["UP", "READY"]
    service: str


def get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def get_runtime_health(request: Request) -> RuntimeHealth:
    return cast(RuntimeHealth, request.app.state.health)


@router.get("/live")
async def live(settings: Annotated[Settings, Depends(get_settings)]) -> HealthResponse:
    return HealthResponse(status="UP", service=settings.service_name)


@router.get(
    "/ready", responses={503: {"model": ErrorResponse, "description": "Application is not ready"}}
)
async def ready(
    settings: Annotated[Settings, Depends(get_settings)],
    health: Annotated[RuntimeHealth, Depends(get_runtime_health)],
) -> HealthResponse:
    if not await health.is_ready():
        raise ApplicationError("SERVICE_NOT_READY", "The service is not ready.", 503)
    return HealthResponse(status="READY", service=settings.service_name)
