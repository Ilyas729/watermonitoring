"""Идентичность: логин, refresh-ротация с семействами, выход, переключение организации.

Контекст auth слит в сервис orgs (A1): сессии, ключи подписи и токены писем
живут в схеме auth той же БД, доступ только у роли orgs_app. Вход и
переключение организации пишутся в журнал аудита (B2); вход платформенного
оператора — в orgs.platform_audit вне RLS.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.errors import ApiError
from common.internal import InternalClient
from services.orgs import audit, tokens
from services.orgs.deps import get_session, require_any_user
from services.orgs.schemas import (
    LoginIn,
    LoginOut,
    OrgBriefOut,
    RefreshIn,
    RefreshOut,
    SessionOut,
    SwitchOut,
)
from services.orgs.security import verify_password

router = APIRouter(prefix="/api/v1/auth", tags=["Аутентификация"])


def _memberships(session: Session, user_id: str) -> list[dict]:
    rows = session.execute(
        text("SELECT * FROM orgs.memberships_for_user(:u)"), {"u": user_id}
    ).mappings().all()
    return [
        {
            "org_id": str(r.org_id),
            "org_name": r.org_name,
            "slug": r.slug,
            "tariff": r.tariff,
            "role": r.role,
            "created_at": r.created_at,
        }
        for r in rows
    ]


def _create_session(
    session: Session,
    user_id: str,
    org_id: str | None,
    request: Request,
    rotated_from=None,
    family_id=None,
    ttl_days: int = 30,
) -> tuple[str, str]:
    refresh, refresh_hash = tokens.new_refresh_token()
    expires = datetime.now(UTC) + timedelta(days=ttl_days)
    session.execute(
        text(
            "INSERT INTO auth.sessions (user_id, org_id, refresh_hash, user_agent, ip, "
            "expires_at, rotated_from, family_id) "
            "VALUES (:u, :o, :h, :ua, :ip, :e, :rf, COALESCE(:fam, gen_random_uuid()))"
        ),
        {
            "u": user_id,
            "o": org_id,
            "h": refresh_hash,
            "ua": request.headers.get("user-agent", "")[:200],
            "ip": (request.client.host if request.client else "")[:60],
            "e": expires,
            "rf": rotated_from,
            "fam": family_id,
        },
    )
    return refresh, refresh_hash


@router.post("/login", response_model=LoginOut)
def login(
    payload: LoginIn,
    request: Request,
    session: Session = Depends(get_session),
) -> LoginOut:
    user = session.execute(
        text("SELECT * FROM orgs.user_by_email(:e)"), {"e": payload.email}
    ).mappings().first()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise ApiError(401, "invalid_credentials", "Неверный e-mail или пароль")

    memberships = _memberships(session, str(user.id))
    primary = memberships[0] if memberships else None
    settings = request.app.state.settings
    access = tokens.sign_access(
        request.app.state.signing_key,
        user_id=str(user.id),
        org_id=primary["org_id"] if primary else None,
        role=primary["role"] if primary else None,
        is_operator=user.is_operator,
        ttl_min=settings.access_token_ttl_min,
        email=user.email,
    )
    refresh, _ = _create_session(session, str(user.id), primary["org_id"] if primary else None, request)

    # Аудит входа (B2): pre-context действие пишется в контексте первичной
    # организации; у платформенного оператора организации нет — его вход
    # фиксируется в orgs.platform_audit вне RLS (BASELINE §3).
    if primary is not None:
        from common.database import set_rls

        set_rls(session, **{"app.org_id": primary["org_id"]})
        audit.record(
            session, primary["org_id"], str(user.id), "auth.login", "user", str(user.id),
            {"user_agent": request.headers.get("user-agent", "")[:80]},
        )
    elif user.is_operator:
        audit.platform_record(
            session, str(user.id), "operator.login", "user", str(user.id),
            ip=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent", "")[:200],
        )
    session.commit()
    return LoginOut(
        access_token=access,
        refresh_token=refresh,
        expires_in=settings.access_token_ttl_min * 60,
        org=primary,
        memberships=memberships,
    )


@router.post("/refresh", response_model=RefreshOut)
def refresh(
    payload: RefreshIn,
    request: Request,
    session: Session = Depends(get_session),
) -> RefreshOut:
    """Ротация refresh-токена. Повторное использование отозванного токена
    означает компрометацию — отзывается всё семейство (BASELINE §7)."""
    refresh_hash = tokens.sha256_hex(payload.refresh_token)
    row = session.execute(
        text("SELECT * FROM auth.sessions WHERE refresh_hash = :h FOR UPDATE"),
        {"h": refresh_hash},
    ).mappings().first()
    if row is None:
        raise ApiError(401, "invalid_refresh", "Refresh-токен недействителен")
    if row.revoked_at is not None:
        # Повторное использование: гасим семейство целиком и отказываем.
        session.execute(
            text(
                "UPDATE auth.sessions SET revoked_at = now() "
                "WHERE family_id = :fam AND revoked_at IS NULL"
            ),
            {"fam": row.family_id},
        )
        session.commit()
        raise ApiError(401, "invalid_refresh", "Refresh-токен недействителен")
    if row.expires_at <= datetime.now(UTC):
        raise ApiError(401, "invalid_refresh", "Refresh-токен недействителен")

    user = session.execute(
        text("SELECT * FROM orgs.user_by_id(:u)"), {"u": row.user_id}
    ).mappings().first()
    if user is None:
        raise ApiError(401, "invalid_refresh", "Refresh-токен недействителен")

    org = _memberships(session, str(row.user_id))
    org_id = str(row.org_id) if row.org_id else None
    role = next((m["role"] for m in org if m["org_id"] == org_id), None)

    session.execute(
        text("UPDATE auth.sessions SET revoked_at = now() WHERE id = :sid"),
        {"sid": row.id},
    )
    new_refresh, _ = _create_session(
        session, str(row.user_id), org_id, request,
        rotated_from=row.id, family_id=row.family_id,
    )
    settings = request.app.state.settings
    access = tokens.sign_access(
        request.app.state.signing_key,
        user_id=str(user.id),
        org_id=org_id,
        role=role,
        is_operator=user.is_operator,
        ttl_min=settings.access_token_ttl_min,
        email=user.email,
    )
    session.commit()
    return RefreshOut(
        access_token=access,
        refresh_token=new_refresh,
        expires_in=settings.access_token_ttl_min * 60,
    )


@router.post("/logout", status_code=204)
def logout(
    payload: RefreshIn,
    principal=Depends(require_any_user),
    session: Session = Depends(get_session),
) -> None:
    session.execute(
        text(
            "UPDATE auth.sessions SET revoked_at = now() "
            "WHERE refresh_hash = :h AND user_id = :u AND revoked_at IS NULL"
        ),
        {"h": tokens.sha256_hex(payload.refresh_token), "u": principal.user_id},
    )
    session.commit()


@router.get("/orgs")
def list_orgs(
    principal=Depends(require_any_user),
    session: Session = Depends(get_session),
):
    return {"items": _memberships(session, principal.user_id)}


@router.post("/orgs/{org_id}/switch", response_model=SwitchOut)
def switch_org(
    org_id: str,
    request: Request,
    principal=Depends(require_any_user),
    session: Session = Depends(get_session),
) -> SwitchOut:
    """Выпуск access-токена в контексте другой организации (с проверкой членства)."""
    memberships = _memberships(session, principal.user_id)
    target = next((m for m in memberships if m["org_id"] == org_id), None)
    if target is None:
        raise ApiError(403, "not_a_member", "Вы не состоите в этой организации")
    user = session.execute(
        text("SELECT * FROM orgs.user_by_id(:u)"), {"u": principal.user_id}
    ).mappings().first()
    settings = request.app.state.settings
    access = tokens.sign_access(
        request.app.state.signing_key,
        user_id=principal.user_id,
        org_id=org_id,
        role=target["role"],
        is_operator=user.is_operator if user else False,
        ttl_min=settings.access_token_ttl_min,
    )
    # Контекст организации обновляется и в текущей сессии, чтобы refresh его сохранял
    session.execute(
        text(
            "UPDATE auth.sessions SET org_id = :o "
            "WHERE user_id = :u AND revoked_at IS NULL AND expires_at > now()"
        ),
        {"o": org_id, "u": principal.user_id},
    )
    # Аудит переключения организации (B2): пишется в контекст целевой организации.
    from common.database import set_rls

    set_rls(session, **{"app.org_id": org_id})
    audit.record(
        session, org_id, principal.user_id, "auth.switch_org", "organization", org_id,
        {"from_org": principal.org_id},
    )
    session.commit()
    return SwitchOut(
        access_token=access,
        expires_in=settings.access_token_ttl_min * 60,
        org=OrgBriefOut(
            org_id=target["org_id"],
            org_name=target["org_name"],
            slug=target["slug"],
            tariff=target["tariff"],
            role=target["role"],
            created_at=target["created_at"],
        ),
    )


@router.post("/stream-ticket")
def stream_ticket(
    payload: dict,
    request: Request,
    principal=Depends(require_any_user),
    session: Session = Depends(get_session),
) -> dict:
    """Билет для SSE-потока станции (typ=stream, TTL 60 с; EventSource не
    умеет заголовки). Принадлежность станции организации проверяется в
    сервисе equipment по X-Org-Id (RLS, чужая организация -> 404)."""
    station_id = payload.get("station_id")
    codes = [c for c in (payload.get("codes") or []) if isinstance(c, str)][:10]
    if not station_id:
        raise ApiError(422, "station_id_required", "Не указана станция")
    org_id = principal.org_id
    if not org_id:
        raise ApiError(403, "no_org_context", "Токен не привязан к организации")

    settings = request.app.state.settings
    client = InternalClient(
        settings.equipment_internal_url, settings.internal_token, org_id
    )
    try:
        client.get(f"/internal/stations/{station_id}")
    except ApiError as exc:
        if exc.status_code == 404:
            raise ApiError(404, "station_not_found", "Станция не найдена") from exc
        if exc.code == "service_unavailable":
            raise ApiError(503, "equipment_unavailable", "Сервис оборудования недоступен") from exc
        raise

    ticket = tokens.sign_stream_ticket(
        request.app.state.signing_key,
        user_id=principal.user_id,
        org_id=org_id,
        station_id=str(station_id),
        codes=codes,
    )
    return {
        "ticket": ticket,
        "url": f"/api/v1/telemetry/stations/{station_id}/stream?ticket={ticket}",
    }


@router.get("/sessions", response_model=list[SessionOut])
def list_sessions(
    principal=Depends(require_any_user),
    session: Session = Depends(get_session),
) -> list[SessionOut]:
    rows = session.execute(
        text(
            "SELECT id, user_agent, ip, created_at, expires_at, revoked_at "
            "FROM auth.sessions WHERE user_id = :u AND revoked_at IS NULL "
            "ORDER BY created_at DESC LIMIT 50"
        ),
        {"u": principal.user_id},
    ).mappings().all()
    return [
        SessionOut(
            id=r.id,
            user_agent=r.user_agent,
            ip=r.ip,
            created_at=r.created_at,
            expires_at=r.expires_at,
            revoked_at=r.revoked_at,
        )
        for r in rows
    ]
