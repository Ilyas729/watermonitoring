"""Метрики Prometheus: счётчики запросов и гистограммы латентности per-service."""
from __future__ import annotations

import re
import time

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.responses import Response

REQUESTS = Counter(
    "platform_http_requests_total",
    "HTTP-запросы к сервису",
    ["service", "method", "path", "status"],
)
LATENCY = Histogram(
    "platform_http_request_seconds",
    "Латентность HTTP-запросов",
    ["service", "method"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_LONG_NUM_RE = re.compile(r"/\d{3,}")


def normalize_path(path: str) -> str:
    """Сводит UUID и длинные числа к {id}, чтобы не плодить кардинальность меток."""
    path = _UUID_RE.sub("/{id}", path)
    path = _LONG_NUM_RE.sub("/{n}", path)
    return path[:120]


def metrics_response() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


class MetricsMiddleware:
    """Чистый ASGI-мидлварь (без BaseHTTPMiddleware) для перехвата запросов."""

    def __init__(self, app, service: str):
        self.app = app
        self.service = service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = normalize_path(scope.get("path", ""))
        method = scope.get("method", "")
        holder = {"status": 500}
        start = time.perf_counter()

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                holder["status"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            LATENCY.labels(self.service, method).observe(time.perf_counter() - start)
            REQUESTS.labels(self.service, method, path, str(holder["status"])).inc()
