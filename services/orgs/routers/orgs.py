"""Регистрация, профиль, план/потребление и сводный журнал аудита организации."""
from __future__ import annotations

import csv
import io
import secrets
import uuid as uuid_mod
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from common.errors import ApiError
from common.internal import InternalClient
from common.plans import limits_for
from common.times import parse_iso_ts
from services.orgs import audit
from services.orgs.deps import get_session, org_context, require_member, require_operator, require_owner
from services.orgs.models import Organization
from services.orgs.schemas import (
    AuditEntry,
    OrgOut,
    OrgUpdateIn,
    PlanChangeIn,
    RegisterIn,
    RegisterOut,
    UsageOut,
)
from services.orgs.security import hash_password, password_policy_ok, slugify

router = APIRouter(prefix="/api/v1/orgs", tags=["Организации"])


def _definer_error(exc: DBAPIError) -> ApiError:
    """Переводит ошибки функции orgs.register_org в доменные коды."""
    message = str(exc.orig)
    if "email_taken" in message:
        return ApiError(409, "email_taken", "Пользователь с таким e-mail уже зарегистрирован")
    if "slug_taken" in message:
        return ApiError(409, "slug_taken", "Адрес организации занят")
    return ApiError(500, "internal", "Внутренняя ошибка регистрации")


@router.post("/register", response_model=RegisterOut, status_code=201)
def register(payload: RegisterIn, session: Session = Depends(get_session)) -> RegisterOut:
    """Создание организации и владельца (SECURITY DEFINER, до появления RLS-контекста).

    Ожидающие приглашения на этот e-mail применяются автоматически.
    """
    if not password_policy_ok(payload.password):
        raise ApiError(422, "weak_password", "Пароль: минимум 8 символов, буквы и цифры")
    slug = slugify(payload.org_name)
    row = None
    for attempt in range(3):
        try:
            row = session.execute(
                text("SELECT * FROM orgs.register_org(:n, :s, :e, :h, :u)"),
                {
                    "n": payload.org_name,
                    "s": slug,
                    "e": payload.email,
                    "h": hash_password(payload.password),
                    "u": payload.user_name,
                },
            ).mappings().first()
            session.commit()
            break
        except DBAPIError as exc:
            session.rollback()
            if "slug_taken" in str(exc.orig) and attempt < 2:
                slug = f"{slugify(payload.org_name)}-{secrets.token_hex(3)}"
                continue
            raise _definer_error(exc) from exc
    assert row is not None
    return RegisterOut(org_id=row.v_org_id, user_id=row.v_user_id, slug=slug)


@router.get("", response_model=OrgOut)
def get_org(
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> OrgOut:
    org_context(session, principal)
    org = session.get(Organization, uuid_mod.UUID(principal.org_id))
    if org is None or org.deleted_at is not None:
        raise ApiError(404, "org_not_found", "Организация не найдена")
    return OrgOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        tariff=org.tariff,
        settings=org.settings or {},
        created_at=org.created_at,
    )


@router.patch("", response_model=OrgOut)
def update_org(
    payload: OrgUpdateIn,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> OrgOut:
    org_context(session, principal)
    org = session.get(Organization, uuid_mod.UUID(principal.org_id))
    if org is None:
        raise ApiError(404, "org_not_found", "Организация не найдена")
    if payload.name is not None:
        org.name = payload.name
    if payload.settings is not None:
        org.settings = {**(org.settings or {}), **payload.settings}
    audit.record(
        session,
        principal.org_id,
        principal.user_id,
        "org.update",
        "organization",
        str(org.id),
        {"name": payload.name},
    )
    session.commit()
    return OrgOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        tariff=org.tariff,
        settings=org.settings or {},
        created_at=org.created_at,
    )


@router.post("/plan", response_model=OrgOut)
def change_plan(
    payload: PlanChangeIn,
    principal=Depends(require_owner),
    session: Session = Depends(get_session),
) -> OrgOut:
    """Смена плана (free <-> pro). Владелец организации (B4, BASELINE §6).

    При даунгрейде данные за пределами новой ретенции очищаются фоновым
    джобом телеметрии в течение суток — немедленного удаления нет.
    """
    org_context(session, principal)
    org = session.get(Organization, uuid_mod.UUID(principal.org_id))
    if org is None:
        raise ApiError(404, "org_not_found", "Организация не найдена")
    previous = org.tariff
    org.tariff = payload.plan
    audit.record(
        session,
        principal.org_id,
        principal.user_id,
        "org.plan_change",
        "organization",
        str(org.id),
        {"from": previous, "to": payload.plan},
    )
    session.commit()
    return OrgOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        tariff=org.tariff,
        settings=org.settings or {},
        created_at=org.created_at,
    )


# ---------- План и потребление (B4, BASELINE §6/§12) ----------


def _internal_usage(request: Request, base_url: str, org_id: str) -> dict:
    client = InternalClient(base_url, request.app.state.settings.internal_token, org_id)
    return client.get("/internal/usage")


@router.get("/usage", response_model=UsageOut)
def org_usage(
    request: Request,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> UsageOut:
    """Потребление против лимитов плана: станции, пользователи, сообщения
    за сутки (МСК), отчёты за месяц, оценка объёма хранения."""
    org_context(session, principal)
    org = session.get(Organization, uuid_mod.UUID(principal.org_id))
    if org is None:
        raise ApiError(404, "org_not_found", "Организация не найдена")
    limits = limits_for(org.tariff)
    settings = request.app.state.settings

    users = session.execute(text("SELECT count(*) FROM orgs.memberships")).scalar_one()

    usage: dict = {"users": users, "stations": None, "points_today": None,
                   "reports_month": None, "storage_estimate_bytes": None}
    # Числители живут в схемах своих сервисов — собираются внутренними
    # вызовами с контекстом организации (гранты только на свою схему, A2).
    for key, url in (
        ("stations", settings.equipment_internal_url),
        ("points", settings.telemetry_internal_url),
        ("reports", settings.reports_internal_url),
    ):
        try:
            data = _internal_usage(request, url, principal.org_id)
        except ApiError:
            continue  # сервис недоступен — Usage отдаёт известную часть
        if key == "stations":
            usage["stations"] = data.get("stations")
        if key == "points":
            usage["points_today"] = data.get("points_today")
            usage["storage_estimate_bytes"] = data.get("storage_estimate_bytes")
        if key == "reports":
            usage["reports_month"] = data.get("reports_month")

    return UsageOut(
        plan=org.tariff,
        limits={
            "stations": limits.stations,
            "users": limits.users,
            "reports_per_month": limits.reports_per_month,
            "messages_per_day": limits.messages_per_day,
            "retention_days": limits.retention_days,
        },
        usage=usage,
    )


# ---------- Сводный журнал аудита (B5, BASELINE §3/§12) ----------


def _fetch_audit(request: Request, principal, session: Session, *, service: str) -> list[AuditEntry]:
    """Собирает записи одного сервиса: orgs — из своей схемы, остальные —
    внутренними вызовами (журнал в каждой схеме, общей таблицы нет)."""
    if service == "orgs":
        sql = (
            "SELECT id, user_id, action, entity, entity_id, payload, created_at "
            "FROM orgs.audit_log"
        )
        rows = session.execute(text(sql)).mappings().all()
        entries = [
            AuditEntry(
                id=r.id, service="orgs", user_id=r.user_id, action=r.action,
                entity=r.entity, entity_id=r.entity_id, payload=r.payload or {},
                created_at=r.created_at,
            )
            for r in rows
        ]
    else:
        settings = request.app.state.settings
        url = {
            "equipment": settings.equipment_internal_url,
            "telemetry": settings.telemetry_internal_url,
            "reports": settings.reports_internal_url,
        }[service]
        client = InternalClient(url, settings.internal_token, principal.org_id)
        data = client.get("/internal/audit", {"limit": 500})
        entries = [
            AuditEntry(
                id=item["id"], service=service, user_id=item.get("user_id"),
                action=item["action"], entity=item["entity"],
                entity_id=item.get("entity_id"), payload=item.get("payload") or {},
                created_at=datetime.fromisoformat(item["created_at"]),
            )
            for item in data.get("items", [])
        ]
    return entries


def _aggregated_audit(request: Request, principal, session: Session) -> list[AuditEntry]:
    entries: list[AuditEntry] = []
    for service in ("orgs", "equipment", "telemetry", "reports"):
        try:
            entries.extend(_fetch_audit(request, principal, session, service=service))
        except ApiError:
            continue  # недоступный сервис не ломает экран аудита
    entries.sort(key=lambda e: e.created_at, reverse=True)
    return entries


def _filter_audit(
    entries: list[AuditEntry],
    action: str,
    entity: str,
    t_from: datetime | None,
    t_to: datetime | None,
) -> list[AuditEntry]:
    result = entries
    if action:
        result = [e for e in result if action.lower() in e.action.lower()]
    if entity:
        result = [e for e in result if entity.lower() in e.entity.lower()]
    if t_from is not None:
        result = [e for e in result if e.created_at >= t_from]
    if t_to is not None:
        result = [e for e in result if e.created_at <= t_to]
    return result


def _parse_ts(value: str) -> datetime | None:
    """Фильтр периода аудита: Z, %2B и сырой '+' (доходит пробелом) —
    общий парсер платформы; некорректное значение просто игнорируется."""
    if not value:
        return None
    try:
        return parse_iso_ts(value)
    except ValueError:
        return None


@router.get("/audit")
def list_audit(
    request: Request,
    action: str = "",
    entity: str = "",
    t_from: str = "",
    t_to: str = "",
    limit: int = 100,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
):
    """Сводный журнал всех сервисов с фильтрами (owner/operator, B7)."""
    org_context(session, principal)
    entries = _aggregated_audit(request, principal, session)
    entries = _filter_audit(
        entries, action, entity, _parse_ts(t_from), _parse_ts(t_to)
    )
    limit = max(1, min(limit, 500))
    return {
        "items": [e.model_dump(mode="json") for e in entries[:limit]],
        "total": len(entries),
    }


@router.get("/audit/export")
def export_audit(
    request: Request,
    action: str = "",
    entity: str = "",
    t_from: str = "",
    t_to: str = "",
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> StreamingResponse:
    """Экспорт журнала аудита в CSV (B5)."""
    org_context(session, principal)
    entries = _aggregated_audit(request, principal, session)
    entries = _filter_audit(
        entries, action, entity, _parse_ts(t_from), _parse_ts(t_to)
    )[:5000]

    def generate():
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter=";")
        writer.writerow(["Время (МСК)", "Сервис", "Действие", "Объект", "ID объекта", "Пользователь", "Детали"])
        yield buffer.getvalue()
        for entry in entries:
            buffer = io.StringIO()
            writer = csv.writer(buffer, delimiter=";")
            writer.writerow(
                [
                    entry.created_at.strftime("%d.%m.%Y %H:%M:%S"),
                    entry.service,
                    entry.action,
                    entry.entity,
                    entry.entity_id or "",
                    str(entry.user_id) if entry.user_id else "",
                    "; ".join(f"{k}={v}" for k, v in entry.payload.items()),
                ]
            )
            yield buffer.getvalue()

    return StreamingResponse(
        generate(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit.csv"'},
    )
