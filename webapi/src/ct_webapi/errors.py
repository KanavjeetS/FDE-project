"""Error answers of the BFF: one JSON shape, `{"reason_code": CODE}` (plus `field` for a bad input).

Only fixed codes and field names are sent. Never an exception text, SQL, a header or a token.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class ApiError(Exception):
    """A refusal with its HTTP status and fixed reason code."""

    def __init__(self, status_code: int, reason_code: str, field: str | None = None) -> None:
        super().__init__(reason_code)
        self.status_code = status_code
        self.reason_code = reason_code
        self.field = field

    def body(self) -> dict[str, Any]:
        if self.field is None:
            return {"reason_code": self.reason_code}
        return {"reason_code": self.reason_code, "field": self.field}


async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.body())


async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 INVALID_REQUEST naming the first bad field (never its value)."""
    field = "body"
    errors = exc.errors()
    if errors:
        loc = errors[0].get("loc", ())
        if len(loc) > 1 and isinstance(loc[1], str):
            field = loc[1]
    return JSONResponse(
        status_code=422,
        content={"reason_code": "INVALID_REQUEST", "field": field},
    )
