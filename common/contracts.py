"""Контракты внутренних вызовов сервисов (BASELINE §10).

Общие pydantic-модели: вызывающий строит запрос и разбирает ответ по той же
схеме, которой сериализует вызываемый. Тест соответствия (test_contracts)
прогоняет реальные ответы внутренних эндпоинтов через эти модели.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class ParamInfo(BaseModel):
    code: str
    unit: str
    min_value: float | None = None
    max_value: float | None = None


class StationInfo(BaseModel):
    id: str
    org_id: str | None = None
    code: str
    name: str
    status: str
    expected_interval_s: int
    created_at: str | None = None
    disabled_at: str | None = None
    params: list[ParamInfo] = Field(default_factory=list)


class ResolveOut(BaseModel):
    """Ответ POST /internal/keys/resolve (equipment ← telemetry)."""

    station_id: str
    org_id: str
    code: str
    name: str
    status: str
    expected_interval_s: int
    key_status: str = Field(description="active | grace | revoked")
    grace_until: str | None = None
    params: list[ParamInfo] = Field(default_factory=list)


class StationsOut(BaseModel):
    items: list[StationInfo]


class UsageOut(BaseModel):
    """Ответ GET /internal/usage каждого сервиса (числитель квоты)."""

    stations: int | None = None
    points_today: int | None = None
    reports_month: int | None = None
    storage_estimate_bytes: int | None = None


class AuditEntryOut(BaseModel):
    """Запись журнала аудита любого сервиса (единая форма).

    service заполняет агрегатор orgs; внутренние ответы сервиса его не
    содержат (сервис не знает, как его назовут).
    """

    id: int
    service: str = ""
    user_id: str | None = None
    action: str
    entity: str
    entity_id: str | None = None
    payload: dict = Field(default_factory=dict)
    created_at: str


class AuditOut(BaseModel):
    items: list[AuditEntryOut]


class OrgBriefOut(BaseModel):
    found: bool = False
    org_id: str | None = None
    name: str | None = None
    slug: str | None = None
    tariff: str | None = None


class MembershipItem(BaseModel):
    org_id: str
    org_name: str
    slug: str
    tariff: str
    role: str
    created_at: str | None = None


class RuleInfo(BaseModel):
    """Правило станции — ответ GET /internal/rules (telemetry, §10/§11)."""

    id: str
    param_code: str
    op: str = Field(description="between | lte | gte")
    value_low: float | None = None
    value_high: float | None = None
    duration_sec: int = 180
    enabled: bool = True


class RulesOut(BaseModel):
    items: list[RuleInfo]


class EventInfo(BaseModel):
    """Событие-эпизод — ответ GET /internal/events (telemetry, §11)."""

    id: str
    station_id: str
    rule_id: str | None = None
    param_code: str
    unit: str = ""
    op: str
    side: str = Field(description="above | below")
    norm_low: float | None = None
    norm_high: float | None = None
    opened_at: str
    closed_at: str | None = None
    close_reason: str | None = None
    extremum_min: float | None = None
    extremum_max: float | None = None
    exceed_seconds: float = 0
    last_ts: str | None = None
    last_value: float | None = None
    ack_at: str | None = None


class EventsOut(BaseModel):
    items: list[EventInfo]


class QcCounterItem(BaseModel):
    """QC-счётчик параметра — ответ GET /internal/qc-counters (§8)."""

    code: str
    unit: str
    ok: int
    out_of_range: int


class QcCountersOut(BaseModel):
    items: list[QcCounterItem]
