import logging
import re
from time import perf_counter
from uuid import uuid4

from opentelemetry.trace import SpanKind
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from search_service.http.exception_handlers import unexpected_error_handler
from search_service.logging import request_id_context, service_context
from search_service.telemetry import Telemetry, current_telemetry, mark_error, propagator

logger = logging.getLogger(__name__)
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", re.ASCII)


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp, telemetry: Telemetry) -> None:
        self.app = app
        self.telemetry = telemetry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        supplied_ids = Headers(scope=scope).getlist("x-request-id")
        request_id = (
            supplied_ids[0]
            if len(supplied_ids) == 1 and REQUEST_ID_PATTERN.fullmatch(supplied_ids[0])
            else str(uuid4())
        )
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_context.set(request_id)
        telemetry = self.telemetry
        telemetry_token = current_telemetry.set(telemetry)
        service_token = service_context.set(
            (
                telemetry.settings.service_name,
                telemetry.settings.environment,
            )
        )
        started = perf_counter()
        method = (
            scope["method"]
            if scope["method"]
            in {
                "GET",
                "POST",
                "PUT",
                "DELETE",
                "PATCH",
                "HEAD",
                "OPTIONS",
                "TRACE",
                "CONNECT",
            }
            else "OTHER"
        )
        route_name = "unmatched"
        # Resolve templates before authentication too: rejected requests must not introduce IDs.
        for route in scope["app"].routes:
            match, _ = route.matches(scope)
            if match != Match.NONE:
                route_name = route.path
                if match == Match.FULL:
                    break
        parent = None
        with telemetry.protect("propagation"):
            # Repeated trace headers are invalid; never import baggage or caller identity.
            carrier = {
                name: values[0]
                for name in ("traceparent", "tracestate")
                if len(values := Headers(scope=scope).getlist(name)) == 1
            }
            parent = propagator.extract(carrier)
        status_code = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
                status_code = message["status"]
                response_started = True
            await send(message)

        with telemetry.protect("metrics"):
            if telemetry.metrics is not None:
                telemetry.metrics.http_in_progress.inc()
        try:
            with telemetry.span(
                f"{method} {route_name}",
                kind=SpanKind.SERVER,
                context=parent,
                attributes={"http.request.method": method, "http.route": route_name},
            ) as span:
                try:
                    await self.app(scope, receive, send_with_request_id)
                except Exception as exc:
                    if response_started:
                        with telemetry.protect("tracing"):
                            mark_error(span, "INTERNAL_ERROR")
                        raise
                    response = await unexpected_error_handler(Request(scope), exc)
                    await response(scope, receive, send_with_request_id)
                finally:
                    duration = perf_counter() - started
                    error_code = scope["state"].get("telemetry_error_code")
                    with telemetry.protect("tracing"):
                        span.set_attribute("http.response.status_code", status_code)
                        if status_code >= 500:
                            mark_error(span, error_code or "INTERNAL_ERROR")
                        elif error_code:
                            span.set_attribute("error.type", error_code)
                    with telemetry.protect("metrics"):
                        if telemetry.metrics is not None:
                            labels = (method, route_name, f"{status_code // 100}xx")
                            telemetry.metrics.http_requests.labels(*labels).inc()
                            telemetry.metrics.http_duration.labels(*labels).observe(duration)
                    # Healthy probes/scrapes stay quiet at INFO.
                    level = (
                        logging.WARNING
                        if status_code >= 400
                        else logging.DEBUG
                        if route_name in {"/health/live", "/health/ready", "/metrics"}
                        else logging.INFO
                    )
                    logger.log(
                        level,
                        "HTTP request completed",
                        extra={
                            "operation": "http.request",
                            "http_method": method,
                            "http_route": route_name,
                            "http_status": status_code,
                            "status": "failure" if status_code >= 400 else "success",
                            "duration_ms": round(duration * 1000, 3),
                            "error_code": error_code,
                        },
                    )
        finally:
            with telemetry.protect("metrics"):
                if telemetry.metrics is not None:
                    telemetry.metrics.http_in_progress.dec()
            service_context.reset(service_token)
            current_telemetry.reset(telemetry_token)
            request_id_context.reset(token)
