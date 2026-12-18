"""Сквозной request_id: генерация, контекст запроса, проброс во внутренние вызовы.

nginx при наличии ставит X-Request-Id сам; middleware гарантирует наличие
идентификатора даже без шлюза (нативная разработка, тесты). Идентификатор:
- возвращается клиенту в заголовке X-Request-Id;
- пробрасывается во все внутренние вызовы сервисов (common.internal);
- доступен логам через get_request_id() (BASELINE §10/A4).
"""
from __future__ import annotations

import contextvars
import logging
import uuid
from typing import Any

REQUEST_ID_HEADER = "X-Request-Id"

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def get_request_id() -> str:
    return request_id_var.get()


class RequestIdMiddleware:
    """Чистый ASGI-мидлварь: гарантирует request_id на каждый HTTP-запрос."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        rid = ""
        for key, value in scope.get("headers", []):
            if key.decode("latin-1").lower() == REQUEST_ID_HEADER.lower():
                rid = value.decode("latin-1").strip()
                break
        if not rid:
            rid = new_request_id()
        token = request_id_var.set(rid)
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = rid

        async def send_wrapper(message: Any) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append(
                    (REQUEST_ID_HEADER.encode("latin-1"), rid.encode("latin-1"))
                )
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            request_id_var.reset(token)


class RequestIdLogFilter(logging.Filter):
    """logging.Filter: подставляет текущий request_id в записи лога."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        record.request_id = get_request_id()
        return True


def configure_logging(level: str = "INFO") -> None:
    """Единый формат логов платформы с request_id (вызывается фабриками сервисов)."""
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.addFilter(RequestIdLogFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())


def with_request_id(headers: dict[str, str] | None = None) -> dict[str, str]:
    """Заголовки внутреннего вызова: request_id + всё переданное."""
    merged = dict(headers or {})
    merged.setdefault(REQUEST_ID_HEADER, get_request_id())
    return merged
