"""Authenticate the internal namespace and authorize routes before reading their bodies."""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.openapi.models import HTTPBearer as HTTPBearerModel
from fastapi.routing import APIRoute
from fastapi.security.base import SecurityBase
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from search_service.http.exception_handlers import error_response
from search_service.security import (
    TOKEN_PATTERN,
    AuthenticationContext,
    AuthenticationRequired,
    PermissionDenied,
    ServiceAuthenticator,
    ServicePermission,
)


def get_authentication_context(request: Request) -> AuthenticationContext:
    context = getattr(request.state, "authentication", None)
    if not isinstance(context, AuthenticationContext):
        raise AuthenticationRequired()
    return context


class ServiceAuthenticationMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        authenticator: ServiceAuthenticator,
        protect_metrics: bool = False,
    ) -> None:
        self.app = app
        self.authenticator = authenticator
        self.protect_metrics = protect_metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (
            scope["path"] == "/internal"
            or scope["path"].startswith("/internal/")
            or (self.protect_metrics and scope["path"] == "/metrics")
        ):
            request = Request(scope)
            try:
                values = Headers(scope=scope).getlist("authorization")
                if len(values) != 1:
                    raise AuthenticationRequired()
                scheme, separator, token = values[0].partition(" ")
                if (
                    scheme.lower() != "bearer"
                    or not separator
                    or not 32 <= len(token) <= 512
                    or TOKEN_PATTERN.fullmatch(token) is None
                ):
                    raise AuthenticationRequired()
                request.state.authentication = self.authenticator.authenticate(
                    token, request.state.request_id
                )
            except AuthenticationRequired as exc:
                response = error_response(
                    request, 401, exc.code, exc.message, {"WWW-Authenticate": "Bearer"}
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class RequireAuthenticatedService(SecurityBase):
    def __init__(self) -> None:
        self.scheme_name = "ServiceBearer"
        self.model = HTTPBearerModel(
            description=(
                "Opaque service credential in Authorization: Bearer <token>, over HTTPS. "
                "Identity and permissions come exclusively from SEARCH_SERVICE_CREDENTIALS. "
                "search:read grants authority to supply Paperless document allowlists; grant it "
                "only to the trusted monolith component. Tokens do not authenticate end users."
            )
        )

    async def __call__(self, request: Request) -> AuthenticationContext:
        return get_authentication_context(request)


class RequireServicePermission(RequireAuthenticatedService):
    def __init__(self, permission: ServicePermission) -> None:
        super().__init__()
        self.permission = permission

    async def __call__(self, request: Request) -> AuthenticationContext:
        context = await super().__call__(request)
        if self.permission not in context.permissions:
            raise PermissionDenied()
        return context


class AuthenticatedServiceRoute(APIRoute):
    guard_type: type[RequireAuthenticatedService] = RequireAuthenticatedService
    guard_error = "Internal operations must declare a service authentication guard."

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        guards = [
            dependency.dependency
            for dependency in self.dependencies
            if isinstance(dependency.dependency, self.guard_type)
        ]
        if not guards:
            raise ValueError(self.guard_error)

        async def authorized_handler(request: Request) -> Response:
            # FastAPI ordinarily parses JSON before resolving dependencies. Perform the same
            # native security guards first so even malformed bodies cannot precede a 403.
            for guard in guards:
                await guard(request)
            return await handler(request)

        return authorized_handler


class AuthorizedServiceRoute(AuthenticatedServiceRoute):
    guard_type = RequireServicePermission
    guard_error = "Internal operations must declare a service permission."
