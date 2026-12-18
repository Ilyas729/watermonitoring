"""Фабрика приложения сервиса организаций (orgs) — идентичность и доступ.

Контекст auth слит в orgs (A1): логин, refresh, JWKS, билеты SSE, почтовые
токены. Подключение — роль orgs_app (гранты на схемы orgs и auth, A2).
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from common.auth import make_db_key_provider
from common.database import make_engine, make_session_factory
from common.errors import install_error_handlers
from common.internal import EmailSender
from common.metrics import MetricsMiddleware, metrics_response
from common.request_id import RequestIdMiddleware, configure_logging
from common.settings import load_env


def build_app() -> FastAPI:
    load_env()
    from services.orgs import tokens
    from services.orgs.config import OrgsSettings
    from services.orgs.routers import (
        account,
        api_keys,
        auth,
        internal,
        invites,
        jwks,
        members,
        orgs,
        users,
    )

    configure_logging()
    settings = OrgsSettings()
    engine = make_engine(settings.orgs_database_url, budget_name="orgs")
    session_factory = make_session_factory(engine)
    key_provider = make_db_key_provider(session_factory)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # Гарантия наличия ключа подписи (обычно создаётся в migrate)
        tokens.get_active_key(session_factory)
        yield
        engine.dispose()

    app = FastAPI(title="ГидроМонитор · Организации и идентичность", version="1.0.0", lifespan=lifespan)
    install_error_handlers(app)
    app.add_middleware(MetricsMiddleware, service="orgs")
    app.add_middleware(RequestIdMiddleware)

    @app.get("/health", tags=["Служебные"])
    def health() -> dict:
        """Liveness-проба: процесс жив. БД не проверяется сознательно —
        просадка БД не должна переводить контейнер в unhealthy (BASELINE §11)."""
        return {"service": "orgs", "status": "ok"}

    @app.get("/ready", tags=["Служебные"])
    def ready() -> dict:
        """Readiness-проба: проверяет доступность БД и ключ подписи."""
        with session_factory() as session:
            session.execute(text("SELECT 1"))
            active_key = session.execute(
                text("SELECT count(*) FROM auth.keys WHERE active")
            ).scalar_one()
        if active_key == 0:
            return {"service": "orgs", "status": "degraded", "detail": "нет ключа подписи"}
        return {"service": "orgs", "status": "ready"}

    @app.get("/metrics", tags=["Служебные"])
    def metrics():
        return metrics_response()

    app.include_router(auth.router)
    app.include_router(jwks.router)
    app.include_router(account.router)
    app.include_router(orgs.router)
    app.include_router(members.router)
    app.include_router(invites.router)
    app.include_router(api_keys.router)
    app.include_router(users.router)
    app.include_router(internal.router, include_in_schema=False)  # внутренние — наружу не публикуются (§10)

    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.key_provider = key_provider
    app.state.signing_key = lambda: tokens.get_active_key(session_factory)
    app.state.email = EmailSender(
        transport=settings.email_transport,
        sender=settings.email_from,
        smtp_host=settings.smtp_host,
        smtp_port=settings.smtp_port,
        smtp_user=settings.smtp_user,
        smtp_password=settings.smtp_password,
        smtp_tls=settings.smtp_tls,
    )
    return app


app = build_app()
