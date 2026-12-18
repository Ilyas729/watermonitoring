"""XLSX-экспорт по станции за период — листы BASELINE §11 (ревизия 3).

«Часовые агрегаты» — 1h-бакеты (месяц по станции ≈ 720 строк на параметр);
если телеметрия отдала ряд укрупнённо (окна > 83 сут, лестница §5/J-18),
строки идут с фактическим шагом в колонке «Шаг, с». «Превышения» — события
по НОРМАТИВАМ (пороговые правила станции, §8/§9): превышение внутри
физического диапазона — валидное значение и обязано давать событие; значения
вне физического диапазона датчика (out_of_range) в превышения НЕ попадают —
они учитываются в QC-счётчиках (колонка «Вне диапазона (QC)» листа
«Полнота», §8/§22 п. 28). «Полнота» — получено/ожидалось за активное окно
станции (§16). Время — МСК (UTC+3), как в шапках PDF (§11).
"""
from __future__ import annotations

import io
from datetime import datetime, timezone

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from common.plans import MSK_OFFSET

MSK = timezone(MSK_OFFSET)
HOUR_S = 3600
_TS_FORMAT = "DD.MM.YYYY HH:MM"

_HEADER_FILL = PatternFill("solid", fgColor="0B6FA4")
_HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)
_TITLE_FONT = Font(bold=True, size=11)
_NOTE_FONT = Font(size=9, color="595959")


def _parse_ts(value) -> datetime:
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


def _msk_naive(ts: datetime) -> datetime:
    """Excel не принимает datetime с tzinfo — переводим в МСК без зоны."""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(MSK).replace(tzinfo=None)


def _fmt_msk(ts: datetime) -> str:
    return _msk_naive(ts).strftime("%d.%m.%Y %H:%M")


def _range_label(lo, hi) -> str:
    if lo is not None and hi is not None:
        return f"{lo:g}–{hi:g}"
    if hi is not None:
        return f"≤ {hi:g}"
    return f"≥ {lo:g}"


# ---------- Часовые агрегаты ----------


def _hourly_rows(series: list[dict]) -> list[dict]:
    """Часовые агрегаты: сырьё и мелкие бакеты доукрупняются до 1h;
    шаг крупнее часа (окна > 83 сут, §5) берётся как есть."""
    rows = []
    for item in series:
        points = [
            {
                "ts": _parse_ts(p["ts"]),
                "v": float(p["v"]),
                "min": p.get("min"),
                "max": p.get("max"),
                "n": p.get("n"),
            }
            for p in item.get("points", [])
        ]
        if not points:
            continue
        src_step = int(item.get("bucket_s") or 0)
        step = HOUR_S if src_step <= HOUR_S else src_step
        buckets: dict[int, dict] = {}
        for point in points:
            epoch = int(point["ts"].timestamp())
            key = epoch // HOUR_S * HOUR_S if step == HOUR_S else epoch
            bucket = buckets.setdefault(key, {"sum": 0.0, "w": 0, "min": None, "max": None})
            weight = point["n"] or 1
            bucket["sum"] += point["v"] * weight
            bucket["w"] += weight
            lo = point["min"] if point["min"] is not None else point["v"]
            hi = point["max"] if point["max"] is not None else point["v"]
            bucket["min"] = lo if bucket["min"] is None else min(bucket["min"], lo)
            bucket["max"] = hi if bucket["max"] is None else max(bucket["max"], hi)
        for key in sorted(buckets):
            bucket = buckets[key]
            rows.append(
                {
                    "ts": datetime.fromtimestamp(key, tz=timezone.utc),
                    "code": item["code"],
                    "unit": item.get("unit", ""),
                    "avg": bucket["sum"] / bucket["w"] if bucket["w"] else 0.0,
                    "min": bucket["min"],
                    "max": bucket["max"],
                    "n": bucket["w"],
                    "step": step,
                }
            )
    return rows


# ---------- Превышения (события по нормативам, §8/§22 п. 28) ----------


def _side_label(side: str) -> str:
    return "выше норматива" if side == "above" else "ниже норматива"


def _exceedance_rows(events: list[dict]) -> list[dict]:
    """Эпизоды-события из telemetry.threshold_events за период отчёта.

    Событие хранит собственный снимок (сторона, пороги, экстремумы), поэтому
    строки не зависят от текущих правил. Длительность незакрытого эпизода —
    от открытия до последней точки (last_ts).
    """
    rows = []
    for event in events:
        opened = _parse_ts(event["opened_at"])
        closed = _parse_ts(event["closed_at"]) if event.get("closed_at") else None
        end = closed or _parse_ts(event["last_ts"]) if event.get("last_ts") else closed or opened
        if closed is None and event.get("last_ts"):
            end = _parse_ts(event["last_ts"])
        extremum = (
            event.get("extremum_max")
            if event.get("side") == "above"
            else event.get("extremum_min")
        )
        if event.get("side") == "above" and event.get("norm_high") is not None:
            deviation = (extremum or 0.0) - float(event["norm_high"])
        elif event.get("side") == "below" and event.get("norm_low") is not None:
            deviation = float(event["norm_low"]) - (extremum or 0.0)
        else:
            deviation = None
        rows.append(
            {
                "code": event["param_code"],
                "unit": event.get("unit", ""),
                "side": _side_label(event.get("side", "above")),
                "from": opened,
                "to": end,
                "duration_min": max(0.0, (end - opened).total_seconds() / 60),
                "extremum": extremum,
                "norm": _range_label(event.get("norm_low"), event.get("norm_high")),
                "deviation": deviation,
                "status": (
                    "открыто" if event.get("closed_at") is None else
                    f"закрыто ({event.get('close_reason') or 'возврат к норме'})"
                ),
                "ack": "—" if not event.get("ack_at") else "заквитировано",
            }
        )
    rows.sort(key=lambda r: (r["code"], r["from"]))
    return rows


# ---------- Полнота + QC ----------


def _completeness_rows(completeness: dict, qc: list[dict] | None = None) -> list[dict]:
    qc_by_code = {item["code"]: item for item in (qc or [])}
    rows = []
    for item in completeness.get("items", []):
        value = item.get("completeness")
        note = ""
        if item.get("degenerate_full"):
            note = "полное при отсутствии ожидаемых (вырожденный случай)"
        elif value is None:
            note = "нет данных за период"
        qc_item = qc_by_code.get(item["code"], {})
        out_of_range = int(qc_item.get("out_of_range", 0))
        if out_of_range:
            note = (note + "; " if note else "") + f"вне диапазона датчика: {out_of_range} (QC)"
        rows.append(
            {
                "code": item["code"],
                "unit": item.get("unit", ""),
                "expected": item.get("expected", 0),
                "received": item.get("received", 0),
                "percent": round(value * 100, 1) if value is not None else None,
                "out_of_range": out_of_range,
                "note": note,
            }
        )
    return rows


# ---------- Книга ----------


def _write_header(ws, row: int, headers: list[str]) -> None:
    for column, header in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=column, value=header)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center")


def _set_widths(ws, widths: list[int]) -> None:
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width


def _title_block(ws, title: str, subtitle: str) -> None:
    ws.cell(row=1, column=1, value=title).font = _TITLE_FONT
    ws.cell(row=2, column=1, value=subtitle).font = _NOTE_FONT


def _correction_status_rows(
    corrections: list[dict] | None, series: list[dict]
) -> dict[tuple[str, int], str]:
    """Индекс (код параметра, начало бакета) -> «исправлено» для строк
    «Часовых агрегатов» (B4, §11). Коррекция относится к бакету, в который
    попадает скорректированная точка; бакет без коррекций — «зафиксировано
    без правки»."""
    index: dict[tuple[str, int], str] = {}
    for correction in corrections or []:
        code = correction.get("param_code")
        ts = _parse_ts(correction["ts"])
        if code is None or ts is None:
            continue
        # Бакет — часовой (шаг листа), выравнивание по эпохе часа (МСК-сетка
        # совпадает с UTC: смещение МСК кратно часу).
        epoch = int(ts.timestamp()) // HOUR_S * HOUR_S
        index[(code, epoch)] = "исправлено"
    del series  # шаг крупнее часа не выделяется: месячные окна ≤ 31 дня дают 1h
    return index


def _sheet_hourly(
    workbook: Workbook,
    series: list[dict],
    station: dict,
    subtitle: str,
    corrections: list[dict] | None = None,
) -> None:
    ws = workbook.create_sheet("Часовые агрегаты")
    _title_block(ws, f"Часовые агрегаты — {station.get('name', '')} ({station.get('code', '')})", subtitle)
    _write_header(
        ws, 4,
        ["Время (МСК)", "Параметр", "Ед.", "Среднее", "Мин", "Макс",
         "Точек", "Шаг, с", "Статус"],
    )
    rows = _hourly_rows(series)
    corrected = _correction_status_rows(corrections, series)
    if not rows:
        ws.cell(row=5, column=1, value="нет данных за период").font = _NOTE_FONT
    for r, row in enumerate(rows, start=5):
        cell = ws.cell(row=r, column=1, value=_msk_naive(row["ts"]))
        cell.number_format = _TS_FORMAT
        ws.cell(row=r, column=2, value=row["code"])
        ws.cell(row=r, column=3, value=row["unit"])
        ws.cell(row=r, column=4, value=round(row["avg"], 4))
        ws.cell(row=r, column=5, value=round(row["min"], 4) if row["min"] is not None else None)
        ws.cell(row=r, column=6, value=round(row["max"], 4) if row["max"] is not None else None)
        ws.cell(row=r, column=7, value=row["n"])
        ws.cell(row=r, column=8, value=row["step"])
        epoch = int(row["ts"].timestamp()) // HOUR_S * HOUR_S
        status = corrected.get((row["code"], epoch), "зафиксировано без правки")
        ws.cell(row=r, column=9, value=status)
    _set_widths(ws, [18, 12, 10, 12, 12, 12, 9, 9, 24])
    ws.freeze_panes = "A5"


def _sheet_exceedances(workbook: Workbook, events: list[dict], subtitle: str) -> None:
    ws = workbook.create_sheet("Превышения")
    _title_block(
        ws,
        "Превышения — события по нормативам (пороговые правила станции)",
        subtitle,
    )
    _write_header(
        ws, 4,
        ["Параметр", "Ед.", "Сторона", "Начало (МСК)", "Окончание (МСК)",
         "Длительность, мин", "Экстремум", "Норматив", "Отклонение",
         "Состояние", "Квитирование"],
    )
    rows = _exceedance_rows(events)
    if not rows:
        ws.cell(row=5, column=1, value="Превышений не зафиксировано").font = _NOTE_FONT
    for r, row in enumerate(rows, start=5):
        ws.cell(row=r, column=1, value=row["code"])
        ws.cell(row=r, column=2, value=row["unit"])
        ws.cell(row=r, column=3, value=row["side"])
        cell = ws.cell(row=r, column=4, value=_msk_naive(row["from"]))
        cell.number_format = _TS_FORMAT
        cell = ws.cell(row=r, column=5, value=_msk_naive(row["to"]))
        cell.number_format = _TS_FORMAT
        ws.cell(row=r, column=6, value=round(row["duration_min"], 1))
        ws.cell(row=r, column=7, value=round(row["extremum"], 4) if row["extremum"] is not None else None)
        ws.cell(row=r, column=8, value=row["norm"])
        ws.cell(row=r, column=9, value=round(row["deviation"], 4) if row["deviation"] is not None else None)
        ws.cell(row=r, column=10, value=row["status"])
        ws.cell(row=r, column=11, value=row["ack"])
    _set_widths(ws, [12, 10, 16, 18, 18, 15, 12, 12, 12, 30, 14])
    ws.freeze_panes = "A5"


def _sheet_completeness(
    workbook: Workbook, completeness: dict, qc: list[dict] | None, subtitle: str
) -> None:
    ws = workbook.create_sheet("Полнота")
    _title_block(ws, "Полнота приёма — активное окно станции", subtitle)
    active = completeness.get("active_window") or {}
    if active.get("from"):
        ws.cell(
            row=3, column=1,
            value=(
                f"Активное окно: {_fmt_msk(_parse_ts(active['from']))} — "
                f"{_fmt_msk(_parse_ts(active['to']))} (МСК)"
            ),
        ).font = _NOTE_FONT
    _write_header(
        ws, 4,
        ["Параметр", "Ед.", "Ожидалось", "Получено", "Полнота, %",
         "Вне диапазона (QC)", "Примечание"],
    )
    rows = _completeness_rows(completeness, qc)
    if not rows:
        ws.cell(row=5, column=1, value="нет данных за период").font = _NOTE_FONT
    for r, row in enumerate(rows, start=5):
        ws.cell(row=r, column=1, value=row["code"])
        ws.cell(row=r, column=2, value=row["unit"])
        ws.cell(row=r, column=3, value=row["expected"])
        ws.cell(row=r, column=4, value=row["received"])
        ws.cell(row=r, column=5, value=row["percent"])
        ws.cell(row=r, column=6, value=row["out_of_range"])
        ws.cell(row=r, column=7, value=row["note"])
    _set_widths(ws, [12, 10, 12, 12, 12, 18, 44])
    ws.freeze_panes = "A5"


def build_xlsx(
    series: list[dict],
    station: dict,
    meta: dict,
    completeness: dict,
    events: list[dict] | None = None,
    qc: list[dict] | None = None,
    corrections: list[dict] | None = None,
) -> bytes:
    """Книга из трёх листов BASELINE §11: «Часовые агрегаты» (со столбцом
    «Статус»: исправлено / зафиксировано без правки — по журналу коррекций
    §8, B4), «Превышения» (события по нормативам), «Полнота» (+ QC-счётчик
    вне диапазона). meta: t_from/t_to (строки), org_name, generated_at,
    include_sandbox — флаг включения точек песочницы (§6)."""
    workbook = Workbook()
    workbook.remove(workbook.active)
    subtitle = (
        f"Организация: {meta.get('org_name', '')} · Период: "
        f"{meta.get('t_from', '')} — {meta.get('t_to', '')} (МСК) · "
        f"Сформировано: {meta.get('generated_at') or datetime.now().strftime('%d.%m.%Y %H:%M')}"
    )
    if meta.get("include_sandbox"):
        subtitle += " · включает данные песочницы (источник sandbox, §6)"
    _sheet_hourly(workbook, series, station, subtitle, corrections=corrections)
    _sheet_exceedances(workbook, events or [], subtitle)
    _sheet_completeness(workbook, completeness, qc, subtitle)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
