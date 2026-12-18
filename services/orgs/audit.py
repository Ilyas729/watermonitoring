"""Записи журналов действий: orgs.audit_log (RLS) и orgs.platform_audit (вне RLS)."""
from __future__ import annotations

import json
import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session


def record(
    session: Session,
    org_id: str | uuid.UUID,
    user_id: str | uuid.UUID | None,
    action: str,
    entity: str,
    entity_id: str | None = None,
    payload: dict | None = None,
) -> None:
    """Запись в журнал организации (в той же транзакции, что и изменение)."""
    session.execute(
        text(
            "INSERT INTO orgs.audit_log (org_id, user_id, action, entity, entity_id, payload) "
            "VALUES (:org_id, :user_id, :action, :entity, :entity_id, CAST(:payload AS jsonb))"
        ),
        {
            "org_id": str(org_id),
            "user_id": str(user_id) if user_id else None,
            "action": action,
            "entity": entity,
            "entity_id": str(entity_id) if entity_id else None,
            "payload": json.dumps(payload or {}, ensure_ascii=False),
        },
    )


def platform_record(
    session: Session,
    user_id: str | uuid.UUID | None,
    action: str,
    entity: str = "platform",
    entity_id: str | None = None,
    payload: dict | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    """Действия оператора платформы — отдельный журнал вне RLS (BASELINE §3).

    Доступ к orgs.platform_audit есть только у кода сервиса orgs; в
    организационные журналы эти записи не попадают.
    """
    session.execute(
        text(
            "INSERT INTO orgs.platform_audit (user_id, action, entity, entity_id, payload, ip, user_agent) "
            "VALUES (:user_id, :action, :entity, :entity_id, CAST(:payload AS jsonb), :ip, :ua)"
        ),
        {
            "user_id": str(user_id) if user_id else None,
            "action": action,
            "entity": entity,
            "entity_id": entity_id,
            "payload": json.dumps(payload or {}, ensure_ascii=False),
            "ip": (ip or "")[:60] or None,
            "ua": (user_agent or "")[:200] or None,
        },
    )
