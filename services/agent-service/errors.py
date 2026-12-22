"""RFC 9457 problem responses with the same stable codes as the registry."""

import sqlite3
from http import HTTPStatus

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from graph import FarmNotFound, UpstreamUnavailable
from model import ModelUnavailable

ERROR_CODES = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 409: "CONFLICT",
               422: "VALIDATION", 503: "UNAVAILABLE"}


def problem(request: Request, status: int, detail: str, headers: dict | None = None) -> JSONResponse:
    headers = dict(headers or {})
    if status == 503:
        headers.setdefault("Retry-After", "5")
    return JSONResponse(
        status_code=status, media_type="application/problem+json", headers=headers,
        content={"type": "about:blank", "title": HTTPStatus(status).phrase, "status": status,
                 "detail": detail, "instance": request.url.path,
                 "code": ERROR_CODES.get(status, "HTTP_ERROR")})


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        return problem(request, error.status_code, str(error.detail), error.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        detail = "; ".join(f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                           for item in error.errors())
        return problem(request, 422, detail)

    @app.exception_handler(FarmNotFound)
    async def farm_not_found(request: Request, error: FarmNotFound):
        return problem(request, 404, "Farm not found.")

    @app.exception_handler(UpstreamUnavailable)
    async def upstream_unavailable(request: Request, error: UpstreamUnavailable):
        return problem(request, 503, f"{error.service} is unavailable or returned invalid data.")

    @app.exception_handler(ModelUnavailable)
    async def model_unavailable(request: Request, error: ModelUnavailable):
        return problem(request, 503, "The language model is unavailable.")

    @app.exception_handler(SQLAlchemyError)
    @app.exception_handler(sqlite3.Error)
    @app.exception_handler(psycopg.Error)
    async def database_error(request: Request, error: Exception):
        return problem(request, 503, "The agent database is unavailable.")
