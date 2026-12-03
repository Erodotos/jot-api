"""The contract's error shape and the Origin/JSON guard on state-changing requests.

Every error body is `{"error": {"code", "message", "fields"?}}` (openapi.yaml `Error`).
CSRF defence per ADR 0005: POST/PUT/PATCH/DELETE must send `Content-Type: application/json`
and an `Origin` listed in `APP_ORIGINS`, else `403 forbidden_origin`.
"""

from collections.abc import Awaitable, Callable, Sequence
from http import HTTPStatus
from typing import Any, Literal, cast

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# The `Error.code` enum in openapi.yaml. Routes raise only these.
ErrorCode = Literal[
    "validation_failed",
    "email_taken",
    "invalid_credentials",
    "unauthenticated",
    "not_found",
    "forbidden_origin",
    "internal_error",
]

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Statuses the contract names a code for. Statuses the contract never returns (405, ...)
# fall back to their snake_cased HTTP reason phrase, or `http_error` for non-standard ones.
_CODE_FOR_STATUS: dict[int, str] = {
    HTTPStatus.UNAUTHORIZED: "unauthenticated",
    HTTPStatus.NOT_FOUND: "not_found",
}
_LOCATION_PREFIXES = frozenset({"body", "query", "path", "header", "cookie"})


class ApiError(Exception):
    """Raise from a route to answer with a contract error."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        fields: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields


def error_response(
    status_code: int, code: str, message: str, fields: dict[str, str] | None = None
) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if fields is not None:
        error["fields"] = fields
    return JSONResponse({"error": error}, status_code=status_code)


def _code_and_phrase(status_code: int) -> tuple[str, str]:
    try:
        status = HTTPStatus(status_code)
    except ValueError:
        return "http_error", "HTTP error."
    fallback = status.phrase.lower().replace(" ", "_").replace("-", "_")
    return _CODE_FOR_STATUS.get(status_code, fallback), status.phrase


def _field_name(error: dict[str, Any]) -> str:
    loc: Sequence[Any] = error.get("loc", ())
    if error.get("type") == "json_invalid":
        return "body"  # loc carries the parse position, not a field
    parts = [str(part) for part in loc]
    if len(parts) > 1 and parts[0] in _LOCATION_PREFIXES:
        parts = parts[1:]
    return ".".join(parts) or "body"


# Each handler below is registered only for its own exception class, hence the casts.


async def _api_error(_: Request, raised: Exception) -> Response:
    exc = cast(ApiError, raised)
    return error_response(exc.status_code, exc.code, exc.message, exc.fields)


async def _validation_error(_: Request, raised: Exception) -> Response:
    exc = cast(RequestValidationError, raised)
    fields: dict[str, str] = {}
    for error in exc.errors():
        fields.setdefault(_field_name(error), str(error.get("msg", "Invalid value.")))
    return error_response(422, "validation_failed", "Request validation failed.", fields)


async def _http_error(_: Request, raised: Exception) -> Response:
    exc = cast(StarletteHTTPException, raised)
    code, phrase = _code_and_phrase(exc.status_code)
    message = exc.detail if isinstance(exc.detail, str) and exc.detail else phrase
    response = error_response(exc.status_code, code, message)
    if exc.headers:
        response.headers.update(exc.headers)
    return response


async def _unhandled_error(_: Request, __: Exception) -> Response:
    code: ErrorCode = "internal_error"
    return error_response(500, code, "Internal server error.")


def _is_json(content_type: str | None) -> bool:
    if content_type is None:
        return False
    return content_type.split(";", 1)[0].strip().lower() == "application/json"


def install(app: FastAPI, allowed_origins: Callable[[], Sequence[str]]) -> None:
    """Register the contract error handlers and the request guard on `app`.

    `allowed_origins` is called per request so settings are read lazily.
    """
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _unhandled_error)

    @app.middleware("http")
    async def guard_state_changing_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method in _STATE_CHANGING_METHODS:
            if request.headers.get("origin") not in allowed_origins():
                return error_response(403, "forbidden_origin", "Origin not allowed.")
            if not _is_json(request.headers.get("content-type")):
                return error_response(
                    403, "forbidden_origin", "Content-Type must be application/json."
                )
        return await call_next(request)
