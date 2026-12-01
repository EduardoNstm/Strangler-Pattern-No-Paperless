import logging
from collections.abc import Mapping
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from search_service.contracts import ErrorDetail, ErrorResponse
from search_service.errors import ApplicationError
from search_service.telemetry import safe_error_code

logger = logging.getLogger(__name__)


def error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    request_id: str = request.state.request_id
    request.state.telemetry_error_code = safe_error_code(code)
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(
            error=ErrorDetail(code=code, message=message, request_id=request_id)
        ).model_dump(mode="json"),
        headers={**(headers or {}), "X-Request-ID": request_id},
    )


async def application_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApplicationError)
    return error_response(request, exc.status_code, exc.code, exc.message)


async def http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)
    try:
        status = HTTPStatus(exc.status_code)
        code, message = status.name, f"{status.phrase}."
    except ValueError:
        code, message = "HTTP_ERROR", "The request could not be completed."
    return error_response(request, exc.status_code, code, message, exc.headers)


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = exc.errors()
    if any(
        error["loc"] and error["loc"][0] in {"path", "query", "header", "cookie"}
        for error in errors
    ):
        return error_response(
            request, 422, "INVALID_PARAMETER", "Request parameter validation failed."
        )
    if any(
        error["type"] == "json_invalid"
        or (
            tuple(error["loc"]) == ("body",)
            and error["type"] in {"missing", "model_attributes_type", "model_type", "dict_type"}
        )
        for error in errors
    ):
        return error_response(
            request, 422, "INVALID_PAYLOAD", "A valid JSON object body is required."
        )
    return error_response(request, 422, "VALIDATION_ERROR", "Request validation failed.")


async def contract_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(
        "Response contract validation failed",
        extra={
            "request_id": request.state.request_id,
            "operation": "http.error",
            "status": "failure",
            "error_code": "CONTRACT_VALIDATION_ERROR",
        },
    )
    return error_response(
        request, 500, "CONTRACT_VALIDATION_ERROR", "Response contract validation failed."
    )


async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(
        "Unhandled exception type=%s",
        type(exc).__name__,
        extra={
            "request_id": request.state.request_id,
            "operation": "http.error",
            "status": "failure",
            "error_code": "INTERNAL_ERROR",
        },
    )
    return error_response(request, 500, "INTERNAL_ERROR", "An internal error occurred.")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApplicationError, application_error_handler)
    app.add_exception_handler(HTTPException, http_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(ResponseValidationError, contract_error_handler)
    app.add_exception_handler(Exception, unexpected_error_handler)
