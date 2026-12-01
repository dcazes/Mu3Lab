"""API error type and the JSON envelope every failed request uses."""

from __future__ import annotations

import logging

from fastapi import Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import JSONResponse
from pydantic import JsonValue, ValidationError

from ctl.tasks.jobs import JobConflict


class ApiError(Exception):
    """Raised by handlers and dependencies; rendered as `{"ok": false, "error": ...}`."""

    def __init__(
        self,
        status_code: int,
        error: str | dict[str, JsonValue],
        *,
        headers: dict[str, str] | None = None,
        **extra: JsonValue,
    ) -> None:
        super().__init__(error if isinstance(error, str) else str(error.get("message", "")))
        self.status_code = status_code
        self.error = error
        self.headers = headers
        self.extra = extra


def api_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    detail = exc.error if isinstance(exc.error, dict) else {"message": exc.error}
    return JSONResponse(
        {
            "ok": False,
            "error": exc.error,
            "code": detail.get("code", exc.extra.get("code", "request_failed")),
            "message": detail.get("message", str(exc.error)),
            "recommended_action": detail.get("recommended_action", "Review the message and try again."),
            **exc.extra,
        },
        status_code=exc.status_code,
        headers={"Cache-Control": "no-store", **(exc.headers or {})},
    )


def validation_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # Only field names and validation descriptions are returned. Never inputs:
    # the rejected request may contain a master password or a provider key.
    first = exc.errors()[0]
    field = ".".join(str(part) for part in first["loc"] if part not in {"body", "query"})
    message = f"Check {field or 'the request'}: {first['msg']}"
    return JSONResponse(
        {
            "ok": False,
            "error": message,
            "code": "invalid_request",
            "message": message,
            "recommended_action": "Correct the highlighted field and try again.",
        },
        status_code=422,
        headers={"Cache-Control": "no-store"},
    )


def response_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, (ResponseValidationError, ValidationError))
    # Field locations and error kinds only: values may be private.
    fields = sorted(
        {".".join(str(part) for part in error.get("loc", ())) + f" ({error.get('type', '')})" for error in exc.errors()}
    )
    logging.getLogger(__name__).error(
        "API response failed its contract: %s: %s", _request.url.path, "; ".join(fields[:10])
    )
    # Pydantic diagnostics include payloads; expose neither those values nor a traceback.
    message = "Mu3Lab returned incomplete information. Refresh and check the worker logs."
    return JSONResponse(
        {
            "ok": False,
            "error": message,
            "code": "invalid_response",
            "message": message,
            "recommended_action": "Refresh and check the worker logs.",
        },
        status_code=500,
        headers={"Cache-Control": "no-store"},
    )


def job_conflict_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, JobConflict)
    message = (
        "This request key was already used for a different request."
        if exc.code == "idempotency_conflict"
        else "Another operation is active for this resource."
    )
    recommendation = (
        "Use a new key only for a new operation; retry the original request unchanged."
        if exc.code == "idempotency_conflict"
        else "Wait for the blocking job to finish or cancel it before requesting another operation."
    )
    return api_error_handler(
        request,
        ApiError(
            409,
            {"message": message, "code": exc.code, "recommended_action": recommendation},
            blocking_job_id=exc.job_id,
        ),
    )
