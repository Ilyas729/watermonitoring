"""API-ключи организации (доступ для внешних систем-потребителей данных)."""
from __future__ import annotations

import uuid as uuid_mod

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.errors import ApiError
from services.orgs import audit
from services.orgs.deps import get_session, org_context, require_operator
from services.orgs.schemas import ApiKeyIn, ApiKeyOut, ApiKeySecretOut
from services.orgs.security import new_api_key

router = APIRouter(prefix="/api/v1/orgs/api-keys", tags=["API-ключи"])


@router.post("", response_model=ApiKeySecretOut, status_code=201)
def create_key(
    payload: ApiKeyIn,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> ApiKeySecretOut:
    org_context(session, principal)
    key, prefix, key_hash = new_api_key()
    row = session.execute(
        text(
            "INSERT INTO orgs.api_keys (org_id, name, key_prefix, key_hash) "
            "VALUES (:org_id, :name, :prefix, :key_hash) "
            "RETURNING id, name, key_prefix, created_at, last_used_at, revoked_at"
        ),
        {
            "org_id": principal.org_id,
            "name": payload.name,
            "prefix": prefix,
            "key_hash": key_hash,
        },
    ).mappings().one()
    audit.record(
        session, principal.org_id, principal.user_id, "api_key.create", "api_key", str(row.id),
        {"name": payload.name},
    )
    session.commit()
    return ApiKeySecretOut(
        id=row.id,
        name=row.name,
        key_prefix=row.key_prefix,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        revoked_at=row.revoked_at,
        key=key,
    )


@router.get("", response_model=list[ApiKeyOut])
def list_keys(
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> list[ApiKeyOut]:
    org_context(session, principal)
    rows = session.execute(
        text(
            "SELECT id, name, key_prefix, created_at, last_used_at, revoked_at "
            "FROM orgs.api_keys ORDER BY created_at DESC"
        )
    ).mappings().all()
    return [
        ApiKeyOut(
            id=r.id,
            name=r.name,
            key_prefix=r.key_prefix,
            created_at=r.created_at,
            last_used_at=r.last_used_at,
            revoked_at=r.revoked_at,
        )
        for r in rows
    ]


@router.delete("/{key_id}", status_code=204)
def revoke_key(
    key_id: uuid_mod.UUID,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> None:
    org_context(session, principal)
    result = session.execute(
        text("UPDATE orgs.api_keys SET revoked_at = now() "
             "WHERE id = :kid AND revoked_at IS NULL"),
        {"kid": key_id},
    )
    if result.rowcount == 0:
        raise ApiError(404, "key_not_found", "Ключ не найден или уже отозван")
    audit.record(
        session, principal.org_id, principal.user_id, "api_key.revoke", "api_key", str(key_id), {}
    )
    session.commit()
