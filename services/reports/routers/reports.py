"""Создание, мониторинг, идемпотентность, квоты и скачивание заданий отчётов."""
from __future__ import annotations

import hashlib
import json
import uuid as uuid_mod
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.errors import ApiError
from common.plans import limits_for, msk_month_start
from services.reports import audit
from services.reports.deps import get_session, org_context, require_member, require_operator
from services.reports.schemas import JobCreateIn, JobOut, validate_params

router = APIRouter(prefix="/api/v1/reports", tags=["Отчёты"])


def _row_to_out(row) -> JobOut:
    return JobOut(
        id=row.id,
        kind=row.kind,
        params=row.params or {},
        status=row.status,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        file_name=(row.file_path or "").split("/")[-1] or None,
        file_size=row.file_size,
        error=row.error,
        duration_ms=row.duration_ms,
    )


def _params_hash(kind: str, params: dict) -> str:
    """Канонический хэш параметров: сортировка ключей (идемпотентность)."""
    canonical = json.dumps({"kind": kind, "params": params}, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(canonical.encode()).hexdigest()


@router.post("", response_model=JobOut, status_code=202)
def create_job(
    payload: JobCreateIn,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> JobOut:
    """Постановка задания в очередь. Идемпотентность (BASELINE §4/§11): дубль
    активного задания с теми же параметрами не создаётся и квоту не расходует."""
    try:
        params = validate_params(payload.kind, payload.params)
    except ValueError as exc:
        raise ApiError(422, "bad_params", str(exc)) from exc
    org_context(session, principal)

    # Квота отчётов в календарный месяц (МСК): Free — 5 (BASELINE §6).
    settings = request.app.state.settings
    from common.internal import OrgsClient

    brief = OrgsClient(settings.orgs_internal_url, settings.internal_token).org_brief(
        principal.org_id
    )
    tariff = (brief or {}).get("tariff")
    limit = limits_for(tariff).reports_per_month
    if limit is not None:
        month_start = msk_month_start()
        used = session.execute(
            text(
                "SELECT count(*) FROM reports.jobs WHERE created_at >= :m"
            ),
            {"m": month_start},
        ).scalar_one()
        if used >= limit:
            raise ApiError(
                409, "quota_exceeded",
                f"Лимит отчётов плана на месяц ({limit}) исчерпан",
                details={"limit": limit, "used": int(used)},
            )

    params_hash = _params_hash(payload.kind, params)
    row = session.execute(
        text(
            "INSERT INTO reports.jobs (org_id, kind, params, params_hash, created_by) "
            "VALUES (:org_id, :kind, CAST(:params AS jsonb), :phash, :uid) "
            "ON CONFLICT (org_id, kind, params_hash) WHERE status IN ('queued', 'running') "
            "DO NOTHING "
            "RETURNING id, kind, params, status, created_at, started_at, finished_at, "
            "file_path, file_size, error, duration_ms"
        ),
        {
            "org_id": principal.org_id,
            "kind": payload.kind,
            "params": json.dumps(params, ensure_ascii=False),
            "phash": params_hash,
            "uid": principal.user_id,
        },
    ).mappings().first()
    if row is None:
        # Активное задание с теми же параметрами уже есть — вернуть его.
        row = session.execute(
            text(
                "SELECT id, kind, params, status, created_at, started_at, finished_at, "
                "file_path, file_size, error, duration_ms FROM reports.jobs "
                "WHERE org_id = :org_id AND kind = :kind AND params_hash = :phash "
                "AND status IN ('queued', 'running')"
            ),
            {
                "org_id": principal.org_id,
                "kind": payload.kind,
                "phash": params_hash,
            },
        ).mappings().first()
    else:
        audit.record(
            session, principal.org_id, principal.user_id,
            "report.create", "report", str(row.id),
            {"kind": payload.kind, "params": params},
        )
    session.commit()
    return _row_to_out(row)


@router.get("", response_model=list[JobOut])
def list_jobs(
    status: str = "",
    limit: int = 50,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> list[JobOut]:
    org_context(session, principal)
    sql = (
        "SELECT id, kind, params, status, created_at, started_at, finished_at, "
        "file_path, file_size, error, duration_ms FROM reports.jobs"
    )
    filters = {}
    if status in {"queued", "running", "done", "failed"}:
        sql += " WHERE status = :status"
        filters["status"] = status
    sql += " ORDER BY created_at DESC LIMIT :n"
    filters["n"] = min(limit, 200)
    rows = session.execute(text(sql), filters).mappings().all()
    return [_row_to_out(r) for r in rows]


@router.get("/{job_id}", response_model=JobOut)
def get_job(
    job_id: uuid_mod.UUID,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> JobOut:
    org_context(session, principal)
    row = session.execute(
        text(
            "SELECT id, kind, params, status, created_at, started_at, finished_at, "
            "file_path, file_size, error, duration_ms FROM reports.jobs WHERE id = :jid"
        ),
        {"jid": str(job_id)},
    ).mappings().first()
    if row is None:
        raise ApiError(404, "job_not_found", "Задание не найдено")
    return _row_to_out(row)


@router.get("/{job_id}/download")
def download(
    job_id: uuid_mod.UUID,
    request: Request,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> FileResponse:
    """Скачивание файла: org_id проверяется в БД до открытия файла (RLS);
    чужой id выглядит как 404 (BASELINE §11)."""
    org_context(session, principal)
    row = session.execute(
        text("SELECT file_path FROM reports.jobs WHERE id = :jid"),
        {"jid": str(job_id)},
    ).mappings().first()
    if row is None or not row.file_path:
        raise ApiError(404, "job_not_found", "Задание не найдено или ещё не готово")
    storage = request.app.state.storage
    path = Path(storage) / row.file_path
    if not path.is_file():
        raise ApiError(410, "file_gone", "Файл отчёта отсутствует на диске")
    audit.record(
        session, principal.org_id, principal.user_id,
        "report.download", "report", str(job_id),
        {"file": row.file_path},
    )
    session.commit()
    media = {
        ".pdf": "application/pdf",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".html": "text/html; charset=utf-8",
    }
    return FileResponse(
        path,
        media_type=media.get(path.suffix, "application/octet-stream"),
        filename=path.name,
    )
