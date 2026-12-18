// Карточка станции: графики параметров (polling + SSE), пропуски, полнота,
// пороговые правила, события и коррекция значений (BASELINE §8/§12).

import { useCallback, useMemo, useState } from "react";
import { useParams } from "react-router-dom";

import { equipmentApi, telemetryApi } from "../api";
import { useAuth } from "../auth";
import { usePolling, useStationStream, type LivePoint } from "../hooks";
import { Badge, LineChart, Modal, Spinner } from "../components/Layout";
import type { DeviceKey, Rule, SeriesPoint, ThresholdEvent } from "../types";

function isoLocalNow(): string {
  return new Date().toISOString();
}

function hoursAgo(hours: number): string {
  return new Date(Date.now() - hours * 3600_000).toISOString();
}

export function StationDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { org } = useAuth();
  const [range, setRange] = useState(6); // часов
  const [live, setLive] = useState(true); // SSE поверх polling (BASELINE §12)
  const [livePoints, setLivePoints] = useState<Record<string, SeriesPoint[]>>({});

  // Пунктир норматива и заливка эпизодов на графиках (§11/§8, ревизия 5):
  // правила и события читаются тем же polling-циклом.
  const rulesData = usePolling(() => (id ? telemetryApi.rules(id) : Promise.resolve([])), 30000).data;
  const eventsData = usePolling(
    () => (id ? telemetryApi.stationEvents(id, "all") : Promise.resolve([])),
    30000,
  ).data;

  const load = useCallback(async () => {
    if (!id) return null;
    const [station, series] = await Promise.all([
      equipmentApi.station(id),
      telemetryApi.series(id, hoursAgo(range), isoLocalNow()),
    ]);
    return { station, series };
  }, [id, range]);

  const { data, error, reload } = usePolling(load, 30000);

  const onLivePoints = useCallback((points: LivePoint[]) => {
    if (!points.length) return;
    setLivePoints((previous) => {
      const next = { ...previous };
      for (const point of points) {
        const bucket = (next[point.code] ?? []).filter((p) => p.ts < point.ts);
        bucket.push({ ts: point.ts, v: point.v });
        next[point.code] = bucket.slice(-500);
      }
      return next;
    });
  }, []);

  const { connected } = useStationStream(live ? (id ?? null) : null, [], onLivePoints);

  const merged = useMemo(() => {
    if (!data) return null;
    const series = data.series.series.map((item) => {
      const extra = livePoints[item.code] ?? [];
      const points = [...item.points];
      for (const point of extra) {
        if (!points.length || points[points.length - 1].ts < point.ts) {
          points.push(point);
        }
      }
      return { ...item, points };
    });
    return { station: data.station, series };
  }, [data, livePoints]);

  if (error) return <div className="error-box">{error}</div>;
  if (!merged) return <Spinner />;

  const { station, series } = merged;
  const canManage = org?.role === "owner" || org?.role === "operator";

  const toggleStatus = async () => {
    if (!id) return;
    await equipmentApi.updateStation(id, { status: station.status === "active" ? "disabled" : "active" });
    void reload();
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{station.name}</h1>
          <span className="muted">
            код {station.code} · интервал {station.expected_interval_s} c ·{" "}
            <Badge tone={station.status === "active" ? "ok" : "muted"}>
              {station.status === "active" ? "активна" : "отключена"}
            </Badge>
          </span>
        </div>
        <div className="btn-row">
          <select value={range} onChange={(e) => setRange(Number(e.target.value))}>
            <option value={1}>1 час</option>
            <option value={6}>6 часов</option>
            <option value={24}>24 часа</option>
            <option value={168}>7 дней</option>
          </select>
          <button className={live ? "btn" : "btn-ghost"} onClick={() => setLive(!live)}>
            {connected ? "SSE: живой поток" : live ? "SSE: подключение…" : "SSE выключен"}
          </button>
          {canManage ? (
            <button className="btn-ghost" onClick={() => void toggleStatus()}>
              {station.status === "active" ? "Отключить" : "Включить"}
            </button>
          ) : null}
        </div>
      </div>

      {series.length === 0 ? (
        <p className="muted">У станции нет параметров.</p>
      ) : (
        series.map((item) => {
          const thresholds = (rulesData ?? [])
            .filter((r) => r.param_code === item.code && r.enabled)
            .map((r) =>
              r.op === "gte"
                ? { low: r.value_low, high: null as number | null }
                : r.op === "lte"
                  ? { low: null as number | null, high: r.value_high }
                  : { low: r.value_low, high: r.value_high },
            );
          const episodes = (eventsData ?? [])
            .filter((e) => e.param_code === item.code)
            .map((e) => ({
              from: e.opened_at,
              to: (e.closed_at ?? e.last_ts) ?? e.opened_at,
            }));
          return (
            <div className="chart-block" key={item.code}>
              <div className="chart-head">
                <b>
                  {item.code} <span className="muted">{item.unit}</span>
                </b>
                <span className="muted">
                  {item.raw_points.toLocaleString("ru-RU")} точек
                  {item.bucket_s > 0 ? ` · агрегация ${item.bucket_s} с (лимит 2000/параметр)` : ""}
                  {livePoints[item.code]?.length ? ` · +${livePoints[item.code].length} живых` : ""}
                </span>
              </div>
              <LineChart
                points={item.points}
                unit={item.unit}
                thresholds={thresholds}
                episodes={episodes}
              />
            </div>
          );
        })
      )}

      {station.rules_applied === false ? (
        <div className="error-box">
          Правила мастера не применены (сервис телеметрии был недоступен при
          создании).{" "}
          <button
            className="btn"
            onClick={async () => {
              await equipmentApi.retryRules(station.id);
              void reload();
            }}
          >
            Применить правила повторно
          </button>
        </div>
      ) : null}

      {canManage ? <RulesBlock stationId={id!} params={station.params} onChange={() => void reload()} /> : null}
      <EventsBlock stationId={id!} canManage={canManage} />
      {canManage ? <CorrectionBlock stationId={id!} params={station.params} /> : null}
      {canManage ? <KeysBlock stationId={id!} /> : null}
      <CompletenessBlock id={id!} />
      <GapsBlock id={id!} />
    </>
  );
}

/** Пороговые правила станции (BASELINE §8/§12): полноценный CRUD. */
function RulesBlock({
  stationId,
  params,
  onChange,
}: {
  stationId: string;
  params: { code: string; unit: string }[];
  onChange: () => void;
}) {
  const { data: rules, reload } = usePolling(() => telemetryApi.rules(stationId), 30000);
  const [editing, setEditing] = useState<Rule | "new" | null>(null);
  if (!rules) return null;

  const ruleLabel = (rule: Rule) =>
    rule.op === "between"
      ? `интервал ${rule.value_low}–${rule.value_high}`
      : rule.op === "lte"
        ? `не выше ${rule.value_high}`
        : `не ниже ${rule.value_low}`;

  return (
    <>
      <h2>Пороговые правила</h2>
      <p className="muted">
        Эпизод открывается при непрерывном превышении ≥ длительности, закрывается
        при возврате в норму с гистерезисом, удерживаемом время закрытия. Пропуск
        связи — не норма (BASELINE §8).
      </p>
      <div className="btn-row" style={{ marginBottom: 10 }}>
        <button className="btn" onClick={() => setEditing("new")}>+ Правило</button>
      </div>
      {rules.length === 0 ? (
        <p className="muted">Правил нет — превышения не отслеживаются.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Параметр</th><th>Условие</th><th className="num">Длит., с</th>
              <th className="num">Гистерезис, %</th><th className="num">Закрытие, с</th>
              <th>Вкл</th><th />
            </tr>
          </thead>
          <tbody>
            {rules.map((rule) => (
              <tr key={rule.id}>
                <td>{rule.param_code}</td>
                <td>{ruleLabel(rule)}</td>
                <td className="num">{rule.duration_sec}</td>
                <td className="num">{rule.hysteresis_pct}</td>
                <td className="num">{rule.close_delay_sec}</td>
                <td>
                  <input
                    type="checkbox" checked={rule.enabled}
                    onChange={async (e) => {
                      await telemetryApi.updateRule(stationId, rule.id, { enabled: e.target.checked });
                      void reload();
                    }}
                  />
                </td>
                <td className="btn-row">
                  <button className="btn-ghost" onClick={() => setEditing(rule)}>Изменить</button>
                  <button
                    className="btn-danger"
                    onClick={async () => {
                      await telemetryApi.deleteRule(stationId, rule.id);
                      void reload();
                      onChange();
                    }}
                  >
                    Удалить
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {editing ? (
        <RuleModal
          stationId={stationId}
          params={params}
          rule={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            void reload();
            onChange();
          }}
        />
      ) : null}
    </>
  );
}

function RuleModal({
  stationId,
  params,
  rule,
  onClose,
  onSaved,
}: {
  stationId: string;
  params: { code: string; unit: string }[];
  rule: Rule | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [paramCode, setParamCode] = useState(rule?.param_code ?? params[0]?.code ?? "");
  const [op, setOp] = useState<"between" | "lte" | "gte">(rule?.op ?? "between");
  const [low, setLow] = useState<string>(rule?.value_low?.toString() ?? "");
  const [high, setHigh] = useState<string>(rule?.value_high?.toString() ?? "");
  const [duration, setDuration] = useState(rule?.duration_sec ?? 180);
  const [hysteresis, setHysteresis] = useState(rule?.hysteresis_pct ?? 5);
  const [closeDelay, setCloseDelay] = useState(rule?.close_delay_sec ?? 120);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setError(null);
    const payload = {
      param_code: paramCode,
      op,
      value_low: op === "lte" ? null : low === "" ? null : Number(low),
      value_high: op === "gte" ? null : high === "" ? null : Number(high),
      duration_sec: duration,
      hysteresis_pct: hysteresis,
      close_delay_sec: closeDelay,
      enabled: rule?.enabled ?? true,
    };
    try {
      if (rule) {
        await telemetryApi.updateRule(stationId, rule.id, payload);
      } else {
        await telemetryApi.createRule(stationId, payload);
      }
      onSaved();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Ошибка");
    }
  };

  return (
    <Modal title={rule ? `Правило — ${rule.param_code}` : "Новое правило"} onClose={onClose}>
      <div className="grid-2">
        <div className="field">
          <label>Параметр</label>
          <select value={paramCode} onChange={(e) => setParamCode(e.target.value)} disabled={!!rule}>
            {params.map((p) => (
              <option key={p.code} value={p.code}>{p.code}</option>
            ))}
          </select>
        </div>
        <div className="field">
          <label>Условие</label>
          <select value={op} onChange={(e) => setOp(e.target.value as typeof op)}>
            <option value="between">интервал</option>
            <option value="lte">не выше</option>
            <option value="gte">не ниже</option>
          </select>
        </div>
      </div>
      <div className="grid-2">
        <div className="field">
          <label>Нижний порог</label>
          <input
            type="number" value={low} disabled={op === "lte"}
            onChange={(e) => setLow(e.target.value)}
          />
        </div>
        <div className="field">
          <label>Верхний порог</label>
          <input
            type="number" value={high} disabled={op === "gte"}
            onChange={(e) => setHigh(e.target.value)}
          />
        </div>
      </div>
      <div className="grid-3">
        <div className="field">
          <label>Длительность, с</label>
          <input type="number" value={duration} min={0} onChange={(e) => setDuration(Number(e.target.value))} />
        </div>
        <div className="field">
          <label>Гистерезис, %</label>
          <input type="number" value={hysteresis} min={0} max={50} onChange={(e) => setHysteresis(Number(e.target.value))} />
        </div>
        <div className="field">
          <label>Закрытие, с</label>
          <input type="number" value={closeDelay} min={0} onChange={(e) => setCloseDelay(Number(e.target.value))} />
        </div>
      </div>
      {error ? <div className="error-box">{error}</div> : null}
      <div className="btn-row" style={{ justifyContent: "flex-end", marginTop: 12 }}>
        <button className="btn-ghost" onClick={onClose}>Отмена</button>
        <button className="btn" onClick={() => void submit()}>Сохранить</button>
      </div>
    </Modal>
  );
}

/** События-эпизоды станции: квитирование и закрытие — operator+ (§19.5). */
function EventsBlock({ stationId, canManage }: { stationId: string; canManage: boolean }) {
  const [status, setStatus] = useState("all");
  const { data: events, reload } = usePolling(
    () => telemetryApi.stationEvents(stationId, status),
    30000,
  );
  const [closing, setClosing] = useState<ThresholdEvent | null>(null);
  if (!events) return null;

  return (
    <>
      <h2>События превышений</h2>
      <div className="btn-row" style={{ marginBottom: 10 }}>
        {[
          ["all", "Все"],
          ["open", "Открытые"],
          ["closed", "Закрытые"],
        ].map(([value, label]) => (
          <button
            key={value}
            className={status === value ? "btn" : "btn-ghost"}
            onClick={() => setStatus(value)}
          >
            {label}
          </button>
        ))}
      </div>
      {events.length === 0 ? (
        <p className="muted">Событий нет.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Параметр</th><th>Сторона</th><th>Открыто</th><th>Закрыто</th>
              <th className="num">Длительность</th><th className="num">Экстремум</th>
              <th>Квитирование</th><th />
            </tr>
          </thead>
          <tbody>
            {events.map((event) => (
              <tr key={event.id}>
                <td>
                  {event.param_code} <span className="muted">{event.unit}</span>
                </td>
                <td>{event.side === "above" ? "выше" : "ниже"}</td>
                <td className="muted">{new Date(event.opened_at).toLocaleString("ru-RU")}</td>
                <td className="muted">
                  {event.closed_at
                    ? new Date(event.closed_at).toLocaleString("ru-RU")
                    : "—"}
                </td>
                <td className="num">{Math.round(event.exceed_seconds / 60)} мин</td>
                <td className="num">
                  {event.side === "above"
                    ? (event.extremum_max ?? "—")
                    : (event.extremum_min ?? "—")}
                </td>
                <td className="muted">{event.ack_at ? "заквитировано" : "—"}</td>
                <td className="btn-row">
                  {canManage && !event.ack_at ? (
                    <button
                      className="btn-ghost"
                      onClick={async () => {
                        await telemetryApi.ackEvent(event.id);
                        void reload();
                      }}
                    >
                      Квитировать
                    </button>
                  ) : null}
                  {canManage && !event.closed_at ? (
                    <button className="btn-ghost" onClick={() => setClosing(event)}>
                      Закрыть
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {closing ? (
        <CloseEventModal
          event={closing}
          onClose={() => setClosing(null)}
          onClosed={() => {
            setClosing(null);
            void reload();
          }}
        />
      ) : null}
    </>
  );
}

function CloseEventModal({
  event,
  onClose,
  onClosed,
}: {
  event: ThresholdEvent;
  onClose: () => void;
  onClosed: () => void;
}) {
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  return (
    <Modal title={`Закрытие события — ${event.param_code}`} onClose={onClose}>
      <p className="muted">
        Причина обязательна (§8) и попадёт в журнал вместе с автором.
      </p>
      <div className="field">
        <label>Причина закрытия</label>
        <input
          value={reason}
          placeholder="например: ложное срабатывание — дрейф датчика"
          onChange={(e) => setReason(e.target.value)}
          minLength={3}
        />
      </div>
      {error ? <div className="error-box">{error}</div> : null}
      <div className="btn-row" style={{ justifyContent: "flex-end", marginTop: 12 }}>
        <button className="btn-ghost" onClick={onClose}>Отмена</button>
        <button
          className="btn"
          disabled={reason.trim().length < 3}
          onClick={async () => {
            try {
              await telemetryApi.closeEvent(event.id, reason.trim());
              onClosed();
            } catch (exc) {
              setError(exc instanceof Error ? exc.message : "Ошибка");
            }
          }}
        >
          Закрыть событие
        </button>
      </div>
    </Modal>
  );
}

/** Коррекция принятого значения по естественному ключу (§8): причина обязательна. */
function CorrectionBlock({
  stationId,
  params,
}: {
  stationId: string;
  params: { code: string; unit: string }[];
}) {
  const [paramCode, setParamCode] = useState(params[0]?.code ?? "");
  const [ts, setTs] = useState("");
  const [value, setValue] = useState("");
  const [quality, setQuality] = useState<"g" | "s">("g");
  const [reason, setReason] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setError(null);
    setMessage(null);
    try {
      await telemetryApi.correctPoint({
        station_id: stationId,
        param_code: paramCode,
        ts: new Date(ts).toISOString(),
        value: value === "" ? undefined : Number(value),
        quality,
        reason: reason.trim(),
      });
      setMessage("Значение исправлено; series и отчёты увидят его при следующем чтении.");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Ошибка");
    }
  };

  return (
    <>
      <h2>Коррекция значения</h2>
      <p className="muted">
        По естественному ключу (параметр + метка времени). Меняются значение и/или
        качество; метка времени и источник неизменяемы. События не
        переоцениваются (§8) — причина обязательна и пишется в аудит вместе с
        автором.
      </p>
      <div className="grid-4">
        <div className="field">
          <label>Параметр</label>
          <select value={paramCode} onChange={(e) => setParamCode(e.target.value)}>
            {params.map((p) => (
              <option key={p.code} value={p.code}>{p.code}</option>
            ))}
          </select>
        </div>
        <div className="field">
          <label>Метка времени</label>
          <input type="datetime-local" value={ts} onChange={(e) => setTs(e.target.value)} />
        </div>
        <div className="field">
          <label>Новое значение</label>
          <input type="number" value={value} onChange={(e) => setValue(e.target.value)} />
        </div>
        <div className="field">
          <label>Качество</label>
          <select value={quality} onChange={(e) => setQuality(e.target.value as "g" | "s")}>
            <option value="g">валидное</option>
            <option value="s">вне диапазона (QC)</option>
          </select>
        </div>
      </div>
      <div className="field">
        <label>Причина (обязательна)</label>
        <input
          value={reason}
          placeholder="например: калибровка датчика — показание завышено"
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
      {error ? <div className="error-box">{error}</div> : null}
      {message ? <p className="muted">{message}</p> : null}
      <div className="btn-row" style={{ justifyContent: "flex-end", marginTop: 8 }}>
        <button
          className="btn"
          disabled={!ts || reason.trim().length < 3}
          onClick={() => void submit()}
        >
          Исправить
        </button>
      </div>
    </>
  );
}

/** Ключи устройства станции (B6): список, ротация с grace 72 ч, отзыв. */
function KeysBlock({ stationId }: { stationId: string }) {
  const { data: keys, reload } = usePolling(() => equipmentApi.keys(stationId), 30000);
  const [rotated, setRotated] = useState<DeviceKey | null>(null);

  if (!keys) return null;

  const rotate = async () => {
    const key = await equipmentApi.rotateKey(stationId);
    setRotated(key);
    void reload();
  };

  return (
    <>
      <h2>Ключи устройства</h2>
      <p className="muted">
        Ротация переводит действующий ключ в grace на 72 ч — устройство продолжает
        отправлять данные, пока не получит новый ключ.
      </p>
      <div className="btn-row" style={{ marginBottom: 10 }}>
        <button className="btn" onClick={() => void rotate()}>Ротация ключа</button>
      </div>
      <table>
        <thead>
          <tr>
            <th>Префикс</th><th>Статус</th><th>Создан</th><th>Grace до</th><th>Последнее использование</th><th />
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => (
            <tr key={key.id}>
              <td className="muted">{key.key_prefix}…</td>
              <td>
                <Badge tone={key.status === "active" ? "ok" : key.status === "grace" ? "warn" : "bad"}>
                  {key.status === "active" ? "активен" : key.status === "grace" ? "grace (ротация)" : "отозван"}
                </Badge>
              </td>
              <td className="muted">{new Date(key.created_at).toLocaleString("ru-RU")}</td>
              <td className="muted">{key.grace_until ? new Date(key.grace_until).toLocaleString("ru-RU") : "—"}</td>
              <td className="muted">{key.last_used_at ? new Date(key.last_used_at).toLocaleString("ru-RU") : "—"}</td>
              <td>
                {key.status !== "revoked" ? (
                  <button
                    className="btn-danger"
                    onClick={async () => {
                      await equipmentApi.revokeKey(stationId, key.id);
                      void reload();
                    }}
                  >
                    Отозвать
                  </button>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {rotated ? (
        <Modal title="Новый ключ устройства" onClose={() => setRotated(null)}>
          <p>Ключ показывается <b>один раз</b> — прежний работает ещё 72 часа:</p>
          <div className="token-box">{rotated.device_key}</div>
          <div className="btn-row" style={{ justifyContent: "flex-end", marginTop: 10 }}>
            <button className="btn" onClick={() => setRotated(null)}>Готово</button>
          </div>
        </Modal>
      ) : null}
    </>
  );
}

function CompletenessBlock({ id }: { id: string }) {
  const { data } = usePolling(
    () => telemetryApi.completeness(id, hoursAgo(24), isoLocalNow()),
    60000,
  );
  // QC-счётчики той же карточки (§8/§16, ревизия 5): выбросы за физический
  // диапазон датчика видны рядом с полнотой приёма.
  const { data: qc } = usePolling(
    () => telemetryApi.qc(id, hoursAgo(24), isoLocalNow()),
    60000,
  );
  const qcByCode = new Map((qc ?? []).map((item) => [item.code, item.out_of_range]));
  if (!data) return null;
  return (
    <>
      <h2>Полнота приёма (24 ч)</h2>
      <table>
        <thead>
          <tr>
            <th>Параметр</th>
            <th className="num">Ожидалось</th>
            <th className="num">Принято</th>
            <th className="num">Полнота</th>
            <th className="num">Вне диапазона (QC)</th>
          </tr>
        </thead>
        <tbody>
          {data.items.map((item) => (
            <tr key={item.code}>
              <td>
                {item.code} <span className="muted">{item.unit}</span>
              </td>
              <td className="num">{item.expected}</td>
              <td className="num">{item.received}</td>
              <td className="num">
                {item.completeness === null ? (
                  "—"
                ) : (
                  <Badge tone={item.completeness >= 0.95 ? "ok" : item.completeness >= 0.8 ? "warn" : "bad"}>
                    {(item.completeness * 100).toFixed(1)} %
                    {item.degenerate_full ? " (вырожд. случай)" : ""}
                  </Badge>
                )}
              </td>
              <td className="num">
                {qcByCode.get(item.code) ? (
                  <Badge tone="warn">{qcByCode.get(item.code)}</Badge>
                ) : (
                  "0"
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted">Активное окно: {new Date(data.active_window.from).toLocaleString("ru-RU")} — {new Date(data.active_window.to).toLocaleString("ru-RU")}</p>
    </>
  );
}

function GapsBlock({ id }: { id: string }) {
  const { data } = usePolling(() => telemetryApi.gaps(id, hoursAgo(168), isoLocalNow()), 60000);
  if (!data) return null;
  const total = data.items.reduce((sum, item) => sum + item.gaps.length, 0);
  return (
    <>
      <h2>Пропуски за 7 дней</h2>
      {total === 0 ? (
        <p className="muted">Пропусков не обнаружено.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Параметр</th><th>Начало</th><th>Конец</th><th className="num">Минут</th><th className="num">Оценка потери</th>
            </tr>
          </thead>
          <tbody>
            {data.items.flatMap((item) =>
              item.gaps.map((gap, index) => (
                <tr key={`${item.code}-${index}`}>
                  <td>{item.code}</td>
                  <td>{new Date(gap.from).toLocaleString("ru-RU")}</td>
                  <td>{new Date(gap.to).toLocaleString("ru-RU")}</td>
                  <td className="num">{(gap.duration_s / 60).toFixed(0)}</td>
                  <td className="num">{gap.missing_est}</td>
                </tr>
              )),
            )}
          </tbody>
        </table>
      )}
    </>
  );
}
