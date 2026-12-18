"""PDF-рендер отчётов: Jinja2-шаблоны, графики matplotlib, WeasyPrint с HTML-фолбэком.

Если системные библиотеки GTK/Pango недоступны (типично для Windows без
MSYS2), отчёт сохраняется как самодостаточный HTML — путь демо не рвётся,
а корректность PDF-рендера дополнительно проверяется в CI (BASELINE §20).
"""
from __future__ import annotations

import base64
import io
from datetime import UTC, datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

try:  # WeasyPrint требует Pango/Cairo в системе
    from weasyprint import HTML

    HAVE_WEASYPRINT = True
except Exception:  # pragma: no cover - зависит от окружения
    HAVE_WEASYPRINT = False

_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html"]),
)


def _fmt(value: datetime) -> str:
    return value.strftime("%d.%m.%Y %H:%M") if value else ""


def parse_points(points: list[dict]) -> list[dict]:
    """Приводит точки ряда к datetime/float."""
    parsed = []
    for point in points:
        ts = point["ts"]
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        parsed.append({"ts": ts, "v": point["v"], "min": point.get("min"), "max": point.get("max")})
    return parsed


def _rule_lines(rule: dict | None) -> list[tuple[float, str]]:
    """Линии норматива для графика: (уровень, подпись). between — обе границы,
    lte — верхняя, gte — нижняя (BASELINE §11)."""
    if not rule:
        return []
    if rule.get("op") == "between":
        lines = []
        if rule.get("value_low") is not None:
            lines.append((float(rule["value_low"]), "норматив: нижняя"))
        if rule.get("value_high") is not None:
            lines.append((float(rule["value_high"]), "норматив: верхняя"))
        return lines
    if rule.get("op") == "lte" and rule.get("value_high") is not None:
        return [(float(rule["value_high"]), "норматив: не выше")]
    if rule.get("op") == "gte" and rule.get("value_low") is not None:
        return [(float(rule["value_low"]), "норматив: не ниже")]
    return []


def chart_png(
    series_item: dict,
    title: str,
    rule: dict | None = None,
    episodes: list[dict] | None = None,
) -> str:
    """Линейный график параметра в data-URI PNG (для встраивания в HTML).

    §11: линия норматива — пунктиром (pH — две границы, O₂ — нижняя),
    эпизоды превышения — заливка axvspan; ось времени — МСК (шаблон
    подставляет метки, matplotlib рисует по фактическим меткам ts).
    """
    points = parse_points(series_item.get("points", []))
    fig, ax = plt.subplots(figsize=(7.6, 2.9), dpi=120, constrained_layout=True)
    if points:
        xs = [p["ts"] for p in points]
        vs = [p["v"] for p in points]
        ax.plot(xs, vs, lw=1.1, color="#0b6fa4")
        if points[0].get("min") is not None:
            mins = [p["min"] for p in points]
            maxs = [p["max"] for p in points]
            ax.fill_between(xs, mins, maxs, color="#0b6fa4", alpha=0.14, lw=0)
            ax.plot(xs, mins, lw=0.6, color="#0b6fa4", alpha=0.55)
            ax.plot(xs, maxs, lw=0.6, color="#0b6fa4", alpha=0.55)
    # эпизоды превышения — заливка (§11)
    for episode in episodes or []:
        start, end = episode.get("opened_at"), episode.get("closed_at") or datetime.now(UTC)
        if isinstance(start, str):
            start = datetime.fromisoformat(start)
        if isinstance(end, str):
            end = datetime.fromisoformat(end)
        if start is None:
            continue
        ax.axvspan(start, end, color="#b91c1c", alpha=0.15, lw=0)
    # линия норматива — пунктир (§11)
    for level, _label in _rule_lines(rule):
        ax.axhline(level, color="#b91c1c", lw=1.0, ls=(0, (5, 3)), alpha=0.9)
    ax.set_title(title, fontsize=9)
    ax.grid(True, lw=0.3, alpha=0.5)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m %H:%M"))
    ax.tick_params(labelsize=7)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png")
    plt.close(fig)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def render_html(template: str, context: dict) -> str:
    return _env.get_template(template).render(**context)


def html_to_pdf(html: str) -> bytes | None:
    """PDF через WeasyPrint; None — если библиотека недоступна (HTML-фолбэк)."""
    if not HAVE_WEASYPRINT:
        return None
    return HTML(string=html).write_pdf()
