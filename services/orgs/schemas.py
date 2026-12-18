"""Pydantic-схемы сервиса orgs (включая контекст auth, слитый в orgs — A1)."""
from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

# ---------- Организации ----------


class RegisterIn(BaseModel):
    org_name: str = Field(min_length=2, max_length=120, description="Название организации")
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    user_name: str = Field(min_length=2, max_length=120)


class RegisterOut(BaseModel):
    org_id: uuid.UUID
    user_id: uuid.UUID
    slug: str


class OrgOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    tariff: str
    settings: dict
    created_at: datetime


class OrgUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    settings: dict | None = None


class PlanChangeIn(BaseModel):
    plan: str = Field(pattern="^(free|pro)$")


class UsageOut(BaseModel):
    """Ответ GET /api/v1/org/usage — план и потребление (B4, BASELINE §6)."""

    plan: str
    limits: dict
    usage: dict
    storage_note: str = "оценка"


# ---------- Состав и приглашения ----------


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    name: str
    role: str
    created_at: datetime


class MemberRoleIn(BaseModel):
    role: str = Field(pattern="^(operator|viewer)$")


class InviteIn(BaseModel):
    email: EmailStr
    role: str = Field(default="viewer", pattern="^(operator|viewer)$")


class InviteOut(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    revoked: bool


class InviteCreatedOut(InviteOut):
    url: str = Field(description="Ссылка приглашения (также отправляется письмом)")


# ---------- API-ключи внешних потребителей ----------


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class ApiKeyOut(BaseModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeySecretOut(ApiKeyOut):
    key: str = Field(description="Секретный ключ — показывается только при создании")


# ---------- Аудит ----------


class AuditEntry(BaseModel):
    id: int
    service: str
    user_id: uuid.UUID | None = None
    action: str
    entity: str
    entity_id: str | None = None
    payload: dict = {}
    created_at: datetime


# ---------- Профиль ----------


class MembershipBrief(BaseModel):
    org_id: uuid.UUID
    org_name: str
    slug: str
    tariff: str
    role: str
    created_at: datetime


class MeOut(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    is_operator: bool
    email_verified: bool
    memberships: list[MembershipBrief]


class PasswordChangeIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=128)


class NameUpdateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)


# ---------- Аутентификация (бывший сервис auth) ----------


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class RefreshIn(BaseModel):
    refresh_token: str


class LoginOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int
    org: dict | None = Field(description="Текущая организация")
    memberships: list[dict] = []


class RefreshOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int


class OrgBriefOut(BaseModel):
    org_id: uuid.UUID
    org_name: str
    slug: str
    tariff: str
    role: str
    created_at: datetime


class SwitchOut(BaseModel):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int
    org: OrgBriefOut


class SessionOut(BaseModel):
    id: uuid.UUID
    user_agent: str | None
    ip: str | None
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    current: bool = False


class EmailOnlyIn(BaseModel):
    email: EmailStr


class VerifyConfirmIn(BaseModel):
    token: str


class ResetConfirmIn(BaseModel):
    token: str
    new_password: str = Field(min_length=8, max_length=128)
