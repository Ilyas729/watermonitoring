"""Воркер заданий: claim (SKIP LOCKED) -> сбор данных -> рендер -> finish."""
from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from prometheus_client import Counter
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from common.settings import BASE_DIR
from services.reports import data_client
from services.reports.config import ReportsSettings
from services.reports.renderers import pdf as pdf_renderer
from services.reports.renderers import xlsx as xlsx_renderer

JOBS_DONE = Counter("reports_jobs_total", "Задания отчётов", ["kind", "status"])

_FMT = "%d.%m.%Y %H:%M"


def _fmt_ts(value) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.strftime(_FMT)


def _daily_aggregate(series: list[dict]) -> list[dict]:
    """Суточные агрегаты из (бакетированных) точек с весом n."""
    result = []
    for item in series:
        by_day: dict[str, dict] = {}
        for point in item.get("points", []):
            ts = point["ts"]
            if isinstance(ts, str):
                ts = datetime.fromisoformat(ts)
            key = ts.date().isoformat()
            weight = point.get("n") or 1
            bucket = by_day.setdefault(key, {"sum": 0.0, "w": 0, "min": None, "max": None})
            bucket["sum"] += point["v"] * weight
            bucket["w"] += weight
            lo = point.get("min")
            hi = point.get("max")
            if lo is not None:
                bucket["min"] = lo if bucket["min"] is None else min(bucket["min"], lo)
                bucket["max"] = hi if bucket["max"] is None else max(bucket["max"], hi)
            else:
                bucket["min"] = point["v"] if bucket["min"] is None else min(bucket["min"], point["v"])
                bucket["max"] = point["v"] if bucket["max"] is None else max(bucket["max"], point["v"])
        days = [
            {
                "date": key,
                "min": bucket["min"],
                "avg": bucket["sum"] / bucket["w"] if bucket["w"] else 0.0,
                "max": bucket["max"],
                "n": bucket["w"],
            }
            for key, bucket in sorted(by_day.items())
        ]
        result.append({"code": item["code"], "unit": item["unit"], "days": days})
    return result


def _stats(series: list[dict]) -> list[dict]:
    rows = []
    for item in series:
        points = pdf_renderer.parse_points(item.get("points", []))
        if not points:
            continue
        values = [p["v"] for p in points]
        rows.append(
            {
                "code": item["code"],
                "unit": item["unit"],
                "min": min(values),
                "avg": sum(values) / len(values),
                "max": max(values),
                "n": len(values),
            }
        )
    return rows


def _gaps_table(gaps: dict, limit: int = 20) -> list[dict]:
    rows = []
    for item in gaps.get("items", []):
        for gap in item.get("gaps", [])[:limit]:
            rows.append(
                {
                    "code": item["code"],
                    "from": _fmt_ts(gap["from"]),
                    "to": _fmt_ts(gap["to"]),
                    "duration": f"{gap['duration_s'] / 60:.0f} мин",
                    "missing_est": gap["missing_est"],
                    "severe": gap["duration_s"] > 3600,
                }
            )
    rows.sort(key=lambda r: -float(r["duration"].split()[0]))
    return rows[:limit]


def _org_brief(settings, org_id: str) -> dict:
    """Тариф организации через internal API orgs (гранты reports — только своя схема)."""
    return data_client.org_brief(settings.orgs_internal_url, settings.internal_token, org_id)


class Worker:
    """Воркер очереди отчётов.

    Работает на собственном движке с ролью reports_worker (пермиссивная
    политика только на reports.jobs, таймаут операторов 60 с — A2/BASELINE §3).
    """

    def __init__(self, settings: ReportsSettings, session_factory: sessionmaker,
                 worker_session_factory: sessionmaker | None = None):
        self.settings = settings
        self.session_factory = session_factory
        self.worker_session_factory = worker_session_factory or session_factory
        self.storage = (
            Path(settings.storage_dir)
            if Path(settings.storage_dir).is_absolute()
            else BASE_DIR / settings.storage_dir
        )
        self.worker_id = f"worker-{uuid.uuid4().hex[:8]}"

    # ---------- жизненный цикл ----------

    def step(self) -> bool:
        """Забирает одно задание из очереди. True — было задание."""
        with self.worker_session_factory() as session:
            row = session.execute(
                text("SELECT * FROM reports.claim_job(:w)"), {"w": self.worker_id}
            ).mappings().first()
            session.commit()
        if row is None:
            return False

        try:
            rel_path, size, duration_ms, error = self._process(dict(row))
            is_note = bool(error) and str(error).startswith("NOTE:")
            status = "failed" if (error and not is_note) else "done"
        except Exception as exc:  # noqa: BLE001 - фиксируем любую ошибку задания
            rel_path, size, duration_ms, error = None, 0, 0, f"{type(exc).__name__}: {exc}"
            status = "failed"

        with self.worker_session_factory() as session:
            session.execute(
                text(
                    "SELECT reports.finish_job(:id, :status, :file, :error, :size, :dur)"
                ),
                {
                    "id": str(row.id),
                    "status": status,
                    "file": rel_path,
                    "error": error,
                    "size": size,
                    "dur": duration_ms,
                },
            )
            session.commit()
        JOBS_DONE.labels(kind=row.kind, status=status).inc()
        return True

    # ---------- обработка по типам ----------

    def _process(self, job: dict) -> tuple[str | None, int, int, str | None]:
        started = time.perf_counter()
        org_id = str(job["org_id"])
        kind = job["kind"]
        params = job["params"] if isinstance(job["params"], dict) else json.loads(job["params"])
        client = data_client.TelemetryClient(
            self.settings.telemetry_internal_url, self.settings.internal_token, org_id
        )
        equipment = data_client.EquipmentDataClient(
            self.settings.equipment_internal_url, self.settings.internal_token, org_id
        )
        org = _org_brief(self.settings, org_id)
        context_base = {
            "org_name": org["name"],
            "org_tariff": org["tariff"],
            "generated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
        }

        if kind == "pdf_station_daily":
            day = date.fromisoformat(params["date"])
            t_from = datetime(day.year, day.month, day.day, tzinfo=UTC)
            t_to = t_from + timedelta(days=1)
            station = equipment.station(params["station_id"])
            series = client.series(params["station_id"], t_from.isoformat(), t_to.isoformat())
            completeness = client.completeness(
                params["station_id"], t_from.isoformat(), t_to.isoformat()
            )
            gaps = client.gaps(params["station_id"], t_from.isoformat(), t_to.isoformat())
            rules = {r["param_code"]: r for r in client.rules(params["station_id"])}
            events = client.events(params["station_id"], t_from.isoformat(), t_to.isoformat())
            events_by_code: dict[str, list[dict]] = {}
            for event in events:
                events_by_code.setdefault(event["param_code"], []).append(event)
            context = {
                **context_base,
                "title": f"Суточный отчёт станции · {day.strftime('%d.%m.%Y')}",
                "station": station,
                "date": day.strftime("%d.%m.%Y"),
                "completeness": completeness,
                "completeness_degenerate": any(i.get("degenerate_full") for i in completeness["items"]),
                "charts": [
                    {
                        "code": s["code"],
                        "unit": s["unit"],
                        "raw_points": s["raw_points"],
                        "bucket_s": s["bucket_s"],
                        "image": pdf_renderer.chart_png(
                            s, f"{s['code']}, {s['unit']}",
                            rule=rules.get(s["code"]),
                            episodes=events_by_code.get(s["code"]),
                        ),
                    }
                    for s in series["series"]
                ],
                "stats": _stats(series["series"]),
                "gaps_table": _gaps_table(gaps),
                "total_gaps": sum(len(i["gaps"]) for i in gaps.get("items", [])),
                "events": events,
            }
            html = pdf_renderer.render_html("station_daily.html", context)

        elif kind == "pdf_station_period":
            t_from = datetime.fromisoformat(params["t_from"])
            t_to = datetime.fromisoformat(params["t_to"])
            station = equipment.station(params["station_id"])
            series = client.series(params["station_id"], t_from.isoformat(), t_to.isoformat())
            completeness = client.completeness(
                params["station_id"], t_from.isoformat(), t_to.isoformat()
            )
            gaps = client.gaps(params["station_id"], t_from.isoformat(), t_to.isoformat())
            rules = {r["param_code"]: r for r in client.rules(params["station_id"])}
            events = client.events(params["station_id"], t_from.isoformat(), t_to.isoformat())
            events_by_code = {}
            for event in events:
                events_by_code.setdefault(event["param_code"], []).append(event)
            context = {
                **context_base,
                "title": "Отчёт по станции за период",
                "station": station,
                "t_from": t_from.strftime("%d.%m.%Y"),
                "t_to": t_to.strftime("%d.%m.%Y"),
                "daily": _daily_aggregate(series["series"]),
                "charts": [
                    {
                        "code": s["code"],
                        "unit": s["unit"],
                        "raw_points": s["raw_points"],
                        "bucket_s": s["bucket_s"],
                        "image": pdf_renderer.chart_png(
                            s, f"{s['code']}, {s['unit']}",
                            rule=rules.get(s["code"]),
                            episodes=events_by_code.get(s["code"]),
                        ),
                    }
                    for s in series["series"]
                ],
                "completeness": completeness,
                "gaps_table": _gaps_table(gaps),
                "total_gaps": sum(len(i["gaps"]) for i in gaps.get("items", [])),
                "events": events,
            }
            html = pdf_renderer.render_html("station_period.html", context)

        elif kind == "pdf_org_summary":
            t_from = datetime.fromisoformat(params["t_from"])
            t_to = datetime.fromisoformat(params["t_to"])
            stations = equipment.stations()
            rows = []
            weak = []
            points_total = 0
            stations_active = 0
            for station in stations:
                comp = client.completeness(
                    station["id"], t_from.isoformat(), t_to.isoformat()
                )
                gaps = client.gaps(station["id"], t_from.isoformat(), t_to.isoformat())
                items = comp.get("items", [])
                received = sum(i["received"] for i in items)
                points_total += received
                if received > 0:
                    stations_active += 1
                values = [i["completeness"] for i in items if i.get("completeness") is not None]
                avg_c = sum(values) / len(values) if values else 0.0
                gaps_n = sum(len(i["gaps"]) for i in gaps.get("items", []))
                rows.append(
                    {
                        "name": station["name"],
                        "code": station["code"],
                        "status": station["status"],
                        "params_n": len(items),
                        "avg_completeness": avg_c,
                        "received": received,
                        "gaps_n": gaps_n,
                    }
                )
                for item in items:
                    if item.get("completeness") is not None and item["completeness"] < 0.95:
                        weak.append(
                            {
                                "name": station["name"],
                                "code": item["code"],
                                "completeness": item["completeness"],
                                "expected": item["expected"],
                                "received": item["received"],
                            }
                        )
            context = {
                **context_base,
                "title": "Сводный отчёт организации",
                "t_from": t_from.strftime("%d.%m.%Y"),
                "t_to": t_to.strftime("%d.%m.%Y"),
                "stations_total": len(stations),
                "stations_active": stations_active,
                "points_total": points_total,
                "rows": rows,
                "weak": weak,
            }
            html = pdf_renderer.render_html("org_summary.html", context)

        elif kind == "pdf_gaps":
            t_from = datetime.fromisoformat(params["t_from"])
            t_to = datetime.fromisoformat(params["t_to"])
            station = equipment.station(params["station_id"])
            gaps = client.gaps(params["station_id"], t_from.isoformat(), t_to.isoformat())
            items = []
            total_gaps = 0
            total_duration = 0.0
            total_missing = 0
            top = []
            for item in gaps.get("items", []):
                rows = []
                for gap in item.get("gaps", []):
                    total_gaps += 1
                    total_duration += gap["duration_s"]
                    total_missing += gap["missing_est"]
                    rows.append(
                        {
                            "from": _fmt_ts(gap["from"]),
                            "to": _fmt_ts(gap["to"]),
                            "duration_min": f"{gap['duration_s'] / 60:.0f}",
                            "missing_est": gap["missing_est"],
                            "severe": gap["duration_s"] > 3600,
                        }
                    )
                    top.append((item["code"], gap["duration_s"] / 60))
                items.append({**item, "gaps": rows})
            top = sorted(top, key=lambda t: -t[1])[:15]
            chart = ""
            if top:
                import matplotlib.pyplot as plt

                fig, ax = plt.subplots(figsize=(7.6, 2.6), dpi=120, constrained_layout=True)
                ax.barh(
                    [f"{code}" for code, _ in top],
                    [duration for _, duration in top],
                    color="#b91c1c",
                    alpha=0.8,
                )
                ax.set_xlabel("минуты", fontsize=8)
                ax.tick_params(labelsize=7)
                ax.grid(True, axis="x", lw=0.3, alpha=0.5)
                import base64
                import io

                buffer = io.BytesIO()
                fig.savefig(buffer, format="png")
                plt.close(fig)
                chart = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
            context = {
                **context_base,
                "title": "Отчёт о пропусках данных",
                "station": station,
                "t_from": t_from.strftime("%d.%m.%Y %H:%M"),
                "t_to": t_to.strftime("%d.%m.%Y %H:%M"),
                "items": items,
                "total_gaps": total_gaps,
                "total_duration_h": f"{total_duration / 3600:.1f}",
                "total_missing": total_missing,
                "chart": chart,
            }
            html = pdf_renderer.render_html("gaps.html", context)

        elif kind == "xlsx_series":
            t_from = datetime.fromisoformat(params["t_from"])
            t_to = datetime.fromisoformat(params["t_to"])
            # Флаг включения песочницы из формы отчёта (§6/B2): по умолчанию
            # тестовые точки исключены из всех листов (§19.7).
            include_sandbox = bool(params.get("include_sandbox", False))
            station = equipment.station(params["station_id"])
            series = client.series(
                params["station_id"],
                t_from.isoformat(),
                t_to.isoformat(),
                codes=params.get("codes"),
                max_points=params.get("max_points", 2000),
                include_sandbox=include_sandbox,
            )
            completeness = client.completeness(
                params["station_id"], t_from.isoformat(), t_to.isoformat(),
                include_sandbox=include_sandbox,
            )
            events = client.events(
                params["station_id"], t_from.isoformat(), t_to.isoformat()
            )
            qc = client.qc_counters(
                params["station_id"], t_from.isoformat(), t_to.isoformat(),
                include_sandbox=include_sandbox,
            )
            # Коррекции значений — столбец «Статус» листа «Часовые агрегаты»
            # (B4, §11): «исправлено» / «зафиксировано без правки».
            corrections = client.corrections(
                params["station_id"], t_from.isoformat(), t_to.isoformat()
            )
            content = xlsx_renderer.build_xlsx(
                series["series"],
                station,
                {
                    "t_from": t_from.strftime("%d.%m.%Y %H:%M"),
                    "t_to": t_to.strftime("%d.%m.%Y %H:%M"),
                    "org_name": org["name"],
                    "generated_at": context_base["generated_at"],
                    "include_sandbox": include_sandbox,
                },
                completeness,
                events=events,
                qc=qc,
                corrections=corrections,
            )
            rel = self._save(org_id, str(job["id"]), "xlsx", content)
            return rel, len(content), int((time.perf_counter() - started) * 1000), None

        else:
            raise ValueError(f"Неизвестный тип отчёта: {kind}")

        pdf_bytes = pdf_renderer.html_to_pdf(html)
        if pdf_bytes is None:
            content = html.encode("utf-8")
            rel = self._save(org_id, str(job["id"]), "html", content, note="fallback-html")
            return (
                rel,
                len(content),
                int((time.perf_counter() - started) * 1000),
                "NOTE: WeasyPrint недоступен — сохранён HTML-фолбэк (BASELINE §20)",
            )
        rel = self._save(org_id, str(job["id"]), "pdf", pdf_bytes)
        return rel, len(pdf_bytes), int((time.perf_counter() - started) * 1000), None

    def _save(self, org_id: str, job_id: str, ext: str, content: bytes, note: str = "") -> str:
        directory = self.storage / org_id
        directory.mkdir(parents=True, exist_ok=True)
        name = f"{job_id}.{ext}"
        (directory / name).write_bytes(content)
        return f"{org_id}/{name}"
