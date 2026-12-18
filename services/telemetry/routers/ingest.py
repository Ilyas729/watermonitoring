"""Публичный приём телеметрии: POST /api/v1/ingest (BASELINE §8, ревизия 5).

Канал определяется заголовками (§6 «источник пакета определяется каналом
аутентификации»):

- только X-Station-Token — источник device (станции, имитатор; их пакеты
  идут по каналу устройства по определению);
- X-Station-Token + Authorization: Bearer — источник sandbox (песочница
  портала, §12). Bearer обязан быть валидным access-JWT члена организации
  станции с ролью operator/owner; иначе 401/403 до записи.

Статусы (§6): 201 — приняты новые точки (расход квоты); 200 — идемпотентный
дубликат (квоту не расходует). Остальное: 401 (пустой/чужой ключ, битый
токен), 403 (не та организация / роль ниже operator), 409 (станция
отключена), 429 (квота сообщений, Retry-After).

Логика — общая с /internal/data (services/telemetry/intake.py); внутренний
эндпойнт остаётся каналом устройства для CI/smoke. Резолв кэшируется
(15 с), повторный вызов внутри run_intake — попадание в кэш.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.orm import Session

from common.auth import decode_token
from common.errors import ApiError
from services.orgs.security import sha256_hex
from services.telemetry.deps import get_session
from services.telemetry.intake import run_intake
from services.telemetry.schemas import IntakeIn, IntakeOut

router = APIRouter(tags=["Приём телеметрии"])

SANDBOX_ROLES = ("owner", "operator")


@router.post("/api/v1/ingest", response_model=IntakeOut)
def ingest(
    payload: IntakeIn,
    request: Request,
    response: Response,
    x_station_token: str = Header(default=""),
    authorization: str = Header(default=""),
    session: Session = Depends(get_session),
) -> IntakeOut:
    """Приём измерений станции через публичный шлюз (X-Station-Token — ключ
    устройства). Наличие валидного Bearer оператора переключает канал в
    песочницу (source='sandbox', §6/§12): точки исключены из агрегатов,
    порогов и отчётов по умолчанию (§19.7) и не перезаписывают устройство."""
    if not x_station_token:
        raise ApiError(401, "station_token_required", "Требуется заголовок X-Station-Token")

    source = "device"
    claims: dict | None = None
    if authorization.startswith("Bearer "):
        # Битый/просроченный токен — 401 до каких-либо записей: молчаливый
        # откат в канал устройства был бы дырой (пользователь думает, что
        # тестирует песочницу, а пишет в боевые данные).
        claims = decode_token(authorization[7:], request.app.state.key_provider)
        source = "sandbox"

    if source == "sandbox":
        # Организация берётся от СТАНЦИИ (резолв), а не из активной организации
        # токена: оператор должен быть оператором именно той организации,
        # которой принадлежит станция.
        station = request.app.state.equipment.resolve(sha256_hex(x_station_token))
        if claims.get("org") != str(station["org_id"]):
            raise ApiError(
                403, "sandbox_foreign_org",
                "Песочница доступна только для станций своей организации",
            )
        if claims.get("role") not in SANDBOX_ROLES:
            raise ApiError(
                403, "sandbox_role_required",
                "Песочница требует роль operator или owner в организации станции",
            )

    result, created = run_intake(request, session, payload, x_station_token, source=source)
    response.status_code = 201 if created else 200
    return result
