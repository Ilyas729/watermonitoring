"""Движок пороговых правил: эпизоды по BASELINE §8.

Чистые функции без БД — используются транзакцией приёма (services/telemetry/
routers/internal.py) и демо-сидом (tools/seed_demo.py). Состояние правила
хранится в telemetry.rule_state, поэтому непрерывность и накопление
длительности переживают границы пачки и рестарт процесса приёма.

Семантика (BASELINE §8):
- оцениваются только валидные значения (quality='g'): измерение вне
  физического диапазона датчика (out_of_range) исключено из порогов
  (инвариант §19.7);
- открытие — непрерывное превышение >= duration_sec; непрерывность
  прерывается валидным значением в зоне возврата (не превышением);
- закрытие — значение в зоне возврата (порог +- гистерезис %), удерживаемое
  close_delay_sec; значения в полосе гистерезиса сбрасывают удержание;
- пропуск связи НЕ норма: разрыв времени не закрывает эпизод и не
  обнуляет накопление (last_ts отслеживается для детекции);
- op='between': превышение — выход за любой край, хранятся ОБА края
  экстремума (GREATEST/LEAST);
- закрытие идемпотентно, поля квитирования не перезаписываются;
- исторические пакеты (is_backfill: ts старше 2 x poll_interval на момент
  приёма) правила не оценивают — фильтрует вызывающий.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

OP_BETWEEN = "between"
OP_LTE = "lte"
OP_GTE = "gte"


@dataclass(frozen=True)
class RuleConfig:
    """Пороговое правило (отражение telemetry.threshold_rules)."""

    rule_id: str
    param_code: str
    op: str
    value_low: float | None
    value_high: float | None
    duration_sec: int = 180
    hysteresis_pct: float = 5.0
    close_delay_sec: int = 120
    enabled: bool = True


@dataclass
class RuleRuntimeState:
    """Сохраняемое состояние правила (отражение telemetry.rule_state)."""

    in_episode: bool = False
    event_id: str | None = None
    run_started_at: datetime | None = None
    exceed_seconds: float = 0.0
    extremum_min: float | None = None
    extremum_max: float | None = None
    pending_close_since: datetime | None = None
    last_ts: datetime | None = None
    last_value: float | None = None
    # служебное (не сохраняется): сторона открытого эпизода
    side: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Transition:
    """Результат оценки: открытие/закрытие эпизода."""

    kind: str  # "open" | "close"
    side: str  # "above" | "below" (для close — сторона закрываемого эпизода)
    at: datetime
    opened_at: datetime
    extremum_min: float | None
    extremum_max: float | None
    exceed_seconds: float
    event_id: str | None = None  # присваивает вызывающий при открытии


def _hysteresis_abs(value: float, pct: float) -> float:
    """Абсолютная полоса гистерезиса: pct % от величины порога."""
    return abs(value) * pct / 100.0


class EpisodeEngine:
    """Последовательная оценка точек одного параметра по одному правилу.

    Подаются только «свежие» валидные точки, отсортированные по ts и
    большие state.last_ts (идемпотентность повторного приёма).
    """

    def __init__(self, rule: RuleConfig, state: RuleRuntimeState):
        self.rule = rule
        self.state = state

    # ---------- зоны значений ----------

    def _exceeding(self, value: float) -> str | None:
        """'above' | 'below' | None (в норме)."""
        if self.rule.op == OP_LTE:
            if value > self.rule.value_high:
                return "above"
            return None
        if self.rule.op == OP_GTE:
            if value < self.rule.value_low:
                return "below"
            return None
        # between: выход за любой край — превышение
        if value < self.rule.value_low:
            return "below"
        if value > self.rule.value_high:
            return "above"
        return None

    def _recovered(self, value: float) -> bool:
        """Зона возврата: значение уверенно вернулось в норму (с гистерезисом).

        Для between возврат — внутрь полосы, суженной на гистерезис с обеих
        сторон; для lte/gte — за порог внутрь на гистерезис (§8: закрытие при
        значении <= порог - гистерезис, зеркально для нижних).
        """
        pct = self.rule.hysteresis_pct
        if self.rule.op == OP_LTE:
            return value <= self.rule.value_high - _hysteresis_abs(self.rule.value_high, pct)
        if self.rule.op == OP_GTE:
            return value >= self.rule.value_low + _hysteresis_abs(self.rule.value_low, pct)
        low, high = self.rule.value_low, self.rule.value_high
        return (
            value >= low + _hysteresis_abs(low, pct)
            and value <= high - _hysteresis_abs(high, pct)
        )

    # ---------- основной поток ----------

    def feed(self, ts: datetime, value: float, quality: str = "g") -> list[Transition]:
        """Одна точка -> список переходов. out_of_range оценивается как
        «связь жива, значения нет»: last_ts обновляется, пороги не оцениваются.
        """
        state = self.state
        transitions: list[Transition] = []
        if state.last_ts is not None and ts <= state.last_ts:
            return transitions  # дубль/задним числом — уже учтено

        state.last_ts = ts
        state.last_value = value
        if quality != "g":
            return transitions

        side = self._exceeding(value)

        if side is not None:
            # Превышение: удержание возврата сброшено (полоса гистерезиса
            # тоже сбрасывает — см. ниже нейтральная зона).
            state.pending_close_since = None
            if state.run_started_at is None:
                state.run_started_at = ts
                state.extremum_min = value
                state.extremum_max = value
                state.side = side
            else:
                state.extremum_min = min(state.extremum_min, value)
                state.extremum_max = max(state.extremum_max, value)
            state.exceed_seconds = (ts - state.run_started_at).total_seconds()

            if not state.in_episode and state.exceed_seconds >= self.rule.duration_sec:
                state.in_episode = True
                transitions.append(
                    Transition(
                        kind="open",
                        side=state.side or side,
                        at=ts,
                        opened_at=state.run_started_at,
                        extremum_min=state.extremum_min,
                        extremum_max=state.extremum_max,
                        exceed_seconds=state.exceed_seconds,
                    )
                )
            return transitions

        # Значение в норме (или в полосе гистерезиса)
        recovered = self._recovered(value)
        if state.in_episode:
            if recovered:
                if state.pending_close_since is None:
                    state.pending_close_since = ts
                held = (ts - state.pending_close_since).total_seconds()
                if held >= self.rule.close_delay_sec:
                    transitions.append(
                        Transition(
                            kind="close",
                            side=state.side or "above",
                            at=ts,
                            opened_at=state.run_started_at,
                            extremum_min=state.extremum_min,
                            extremum_max=state.extremum_max,
                            exceed_seconds=state.exceed_seconds,
                            event_id=state.event_id,
                        )
                    )
                    self._reset_run()
            else:
                # полоса гистерезиса: не превышение, но и не уверенный
                # возврат — удержание close_delay прерывается (§8: значение
                # удерживается В ЗОНЕ возврата close_delay_sec).
                state.pending_close_since = None
            return transitions

        # эпизода нет: возврат в норму обнуляет накопление непрерывности
        if recovered:
            self._reset_run()
        else:
            state.pending_close_since = None
        return transitions

    def _reset_run(self) -> None:
        state = self.state
        state.in_episode = False
        state.event_id = None
        state.run_started_at = None
        state.exceed_seconds = 0.0
        state.extremum_min = None
        state.extremum_max = None
        state.pending_close_since = None
        state.side = None


def backfill_cutoff(poll_interval_s: int, now: datetime) -> datetime:
    """Граница «исторического» пакета: ts старше 2 x poll_interval (§8)."""
    return now - timedelta(seconds=2 * max(1, poll_interval_s))
