"""Единый формат ошибок API: {"error": {"code", "message", "details"}}."""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("platform.errors")


class ApiError(Exception):
    """Доменная ошибка с HTTP-кодом и машинным кодом.

    headers — дополнительные заголовки ответа (например, Retry-After при 429).
    """

    def __init__(self, status_code: int, code: str, message: str,
                 details: dict | None = None, headers: dict | None = None):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers
        super().__init__(message)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
            headers=exc.headers or None,
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        """Любая непредвиденная ошибка отвечает JSON — внутренние клиенты
        всегда могут разобрать тело (BASELINE §4). Трейсбек пишется в лог."""
        logger.exception("unhandled: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal", "message": "Внутренняя ошибка сервиса", "details": None}},
        )
