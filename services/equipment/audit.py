"""Записи журнала действий оборудования (equipment.audit_log, RLS, append-only)."""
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
    session.execute(
        text(
            "INSERT INTO equipment.audit_log (org_id, user_id, action, entity, entity_id, payload) "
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
