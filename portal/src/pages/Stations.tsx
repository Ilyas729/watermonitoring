// Список станций: статусы, активность, точки, полнота; создание станций (owner/operator).
// Мастер: физические диапазоны датчиков + профиль нормативов с предзаполнением
// пороговых правил (BASELINE §8/§9) — пороги можно править до создания.

import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

import { equipmentApi, telemetryApi } from "../api";
import { useAuth } from "../auth";
import { usePolling } from "../hooks";
import { Badge, EmptyState, Modal, Spinner } from "../components/Layout";
import { SandboxTester } from "../components/SandboxTester";
import type { NormativeProfile, Station } from "../types";

// Физические диапазоны датчиков (BASELINE §8: диапазон датчика ≠ норматив;
// значение вне диапазона — out_of_range/QC, а не «превышение»)
const PHYSICAL_DEFAULTS = [
  { code: "temp", unit: "°C", min_value: -5, max_value: 40 },
  { code: "ph", unit: "ед. pH", min_value: 0, max_value: 14 },
  { code: "do", unit: "мг/л", min_value: 0, max_value: 20 },
  { code: "turb", unit: "NTU", min_value: 0, max_value: 1000 },
  { code: "ec", unit: "мкСм/см", min_value: 0, max_value: 20000 },
];

type ParamRow = (typeof PHYSICAL_DEFAULTS)[number] & {
  enabled: boolean;
  ruleEnabled: boolean;
  ruleOp: "between" | "lte" | "gte";
  ruleLow: number | null;
  ruleHigh: number | null;
};

export function StationsPage() {
  const navigate = useNavigate();
  const { org } = useAuth();
  const { data: stations, error, reload } = usePolling(() => equipmentApi.stations(), 10000);
  const { data: activity } = usePolling(() => telemetryApi.stationsActivity(), 15000);
  const [creating, setCreating] = useState(false);

  const canManage = org?.role === "owner" || org?.role === "operator";
  const activityById = new Map((activity?.items ?? []).map((item) => [item.station_id, item]));

  if (error) return <div className="error-box">{error}</div>;
  if (!stations) return <Spinner />;

  return (
    <>
      <div className="page-head">
        <h1>Станции</h1>
        {canManage ? <button className="btn" onClick={() => setCreating(true)}>+ Станция</button> : null}
      </div>
      {stations.length === 0 ? (
        <EmptyState title="Станций пока нет" hint="Создайте первую станцию и подключите к ней устройство" />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Название</th>
              <th>Код</th>
              <th>Статус</th>
              <th className="num">Интервал, с</th>
              <th className="num">Точек за 24 ч</th>
              <th>Последняя точка</th>
            </tr>
          </thead>
          <tbody>
            {stations.map((station) => {
              const stats = activityById.get(station.id);
              return (
                <tr key={station.id} className="clickable" onClick={() => navigate(`/stations/${station.id}`)}>
                  <td>{station.name}</td>
                  <td className="muted">{station.code}</td>
                  <td>
                    <Badge tone={station.status === "active" ? "ok" : "muted"}>
                      {station.status === "active" ? "активна" : "отключена"}
                    </Badge>
                  </td>
                  <td className="num">{station.expected_interval_s}</td>
                  <td className="num">{(stats?.points_24h ?? 0).toLocaleString("ru-RU")}</td>
                  <td className="muted">
                    {stats?.last_point_at ? new Date(stats.last_point_at).toLocaleString("ru-RU") : "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {creating ? (
        <CreateStationModal
          onClose={() => setCreating(false)}
          onCreated={() => {
            setCreating(false);
            void reload();
          }}
        />
      ) : null}
    </>
  );
}

function rulesFromProfile(profile: NormativeProfile | null, rows: ParamRow[]): ParamRow[] {
  if (!profile) return rows;
  const byCode = new Map(profile.values.map((v) => [v.param_code, v]));
  return rows.map((row) => {
    const normative = byCode.get(row.code);
    if (!normative) {
      return { ...row, ruleEnabled: false };
    }
    return {
      ...row,
      ruleEnabled: row.enabled,
      ruleOp: normative.op,
      ruleLow: normative.value_low,
      ruleHigh: normative.value_high,
    };
  });
}

function CreateStationModal({ onClose, onCreated }: { onClose: () => void; onCreated: () => void }) {
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [interval, setInterval] = useState(60);
  const [profileCode, setProfileCode] = useState("drinking");
  const [params, setParams] = useState<ParamRow[]>(
    PHYSICAL_DEFAULTS.map((p) => ({
      ...p,
      enabled: true,
      ruleEnabled: false,
      ruleOp: "between" as const,
      ruleLow: null,
      ruleHigh: null,
    })),
  );
  const [created, setCreated] = useState<Station | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [profiles, setProfiles] = useState<NormativeProfile[] | null>(null);

  useEffect(() => {
    telemetryApi
      .normatives()
      .then((items) => {
        setProfiles(items);
        setParams((rows) => rulesFromProfile(items.find((p) => p.code === "drinking") ?? null, rows));
      })
      .catch(() => setProfiles([]));
  }, []);

  const activeProfile = profiles?.find((p) => p.code === profileCode) ?? null;

  const switchProfile = (nextCode: string) => {
    setProfileCode(nextCode);
    setParams((rows) => rulesFromProfile(profiles?.find((p) => p.code === nextCode) ?? null, rows));
  };

  const patch = (index: number, changes: Partial<ParamRow>) =>
    setParams(params.map((p, i) => (i === index ? { ...p, ...changes } : p)));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    try {
      const station = await equipmentApi.createStation({
        code,
        name,
        expected_interval_s: interval,
        normative_profile: profileCode || null,
        params: params
          .filter((p) => p.enabled)
          .map(({ code: c, unit, min_value, max_value }) => ({ code: c, unit, min_value, max_value })),
        rules: params
          .filter((p) => p.enabled && p.ruleEnabled)
          .map((p) => ({
            param_code: p.code,
            op: p.ruleOp,
            value_low: p.ruleOp === "between" || p.ruleOp === "gte" ? p.ruleLow : null,
            value_high: p.ruleOp === "between" || p.ruleOp === "lte" ? p.ruleHigh : null,
            duration_sec: 180,
            hysteresis_pct: 5,
            close_delay_sec: 120,
            enabled: true,
          })),
      });
      setCreated(station);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Ошибка");
    }
  };

  if (created) {
    return (
      <Modal title="Станция создана" onClose={onClose}>
        <p>Ключ устройства показывается <b>один раз</b> — сохраните его для настройки устройства:</p>
        <div className="token-box">{created.device_key}</div>
        {created.rules_applied === false ? (
          <p className="error-box">
            Правила не применены (сервис телеметрии был недоступен) — повторите на
            карточке станции, кнопка «Применить правила повторно».
          </p>
        ) : null}
        <p className="muted">
          Отправка данных: <code>POST /api/v1/ingest</code> с заголовком <code>X-Station-Token</code>
          (пример — в README). Ротация ключа — на карточке станции, раздел «Ключи устройства».
        </p>
        <h4 style={{ margin: "12px 0 4px" }}>Песочница: проверьте приём</h4>
        <p className="muted" style={{ marginTop: 0 }}>
          Тестовый пакет с новым ключом — код ответа и метка источника (§12):
          точки помечаются <b>sandbox</b> и не влияют на агрегаты и пороги (§19.7).
        </p>
        <SandboxTester
          deviceKey={created.device_key}
          params={created.params.map((p) => ({ code: p.code, unit: p.unit }))}
        />
        <div className="btn-row" style={{ justifyContent: "flex-end" }}>
          <button className="btn" onClick={onCreated}>Готово</button>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title="Новая станция" onClose={onClose}>
      <form onSubmit={submit}>
        <div className="grid-2">
          <div className="field">
            <label>Код станции (латиница)</label>
            <input value={code} onChange={(e) => setCode(e.target.value)} pattern="[A-Za-z0-9_-]+" required minLength={2} />
          </div>
          <div className="field">
            <label>Название</label>
            <input value={name} onChange={(e) => setName(e.target.value)} required minLength={2} />
          </div>
        </div>
        <div className="grid-2">
          <div className="field">
            <label>Ожидаемый интервал опроса, секунд</label>
            <input type="number" value={interval} min={5} max={86400} onChange={(e) => setInterval(Number(e.target.value))} />
          </div>
          <div className="field">
            <label>Профиль нормативов (пороги предзаполняются)</label>
            <select value={profileCode} onChange={(e) => switchProfile(e.target.value)}>
              <option value="">— без профиля —</option>
              {(profiles ?? []).map((p) => (
                <option key={p.code} value={p.code}>{p.name}</option>
              ))}
            </select>
          </div>
        </div>
        {activeProfile ? (
          <p className="muted" style={{ marginTop: 4 }}>{activeProfile.description}</p>
        ) : null}
        <label className="muted">
          Параметры: физический диапазон датчика (вне диапазона — QC) и пороговое
          правило (превышение внутри диапазона — событие)
        </label>
        <table style={{ marginTop: 6 }}>
          <thead>
            <tr>
              <th>Код</th><th>Ед.</th>
              <th className="num">Физ. мин</th><th className="num">Физ. макс</th>
              <th>Вкл</th>
              <th>Правило</th><th className="num">Нижний порог</th><th className="num">Верхний порог</th>
            </tr>
          </thead>
          <tbody>
            {params.map((param, index) => (
                <tr key={param.code}>
                  <td>{param.code}</td>
                  <td className="muted">{param.unit}</td>
                  <td className="num">
                    <input
                      style={{ width: 76 }} type="number" value={param.min_value}
                      onChange={(e) => patch(index, { min_value: Number(e.target.value) })}
                    />
                  </td>
                  <td className="num">
                    <input
                      style={{ width: 76 }} type="number" value={param.max_value}
                      onChange={(e) => patch(index, { max_value: Number(e.target.value) })}
                    />
                  </td>
                  <td>
                    <input
                      type="checkbox" checked={param.enabled}
                      onChange={(e) => patch(index, { enabled: e.target.checked, ruleEnabled: e.target.checked && param.ruleEnabled })}
                    />
                  </td>
                  <td>
                    <div className="btn-row" style={{ gap: 4 }}>
                      <select
                        value={param.ruleOp}
                        disabled={!param.ruleEnabled}
                        onChange={(e) => patch(index, { ruleOp: e.target.value as ParamRow["ruleOp"] })}
                      >
                        <option value="between">интервал</option>
                        <option value="lte">не выше</option>
                        <option value="gte">не ниже</option>
                      </select>
                      <input
                        type="checkbox" checked={param.ruleEnabled}
                        onChange={(e) => patch(index, { ruleEnabled: e.target.checked })}
                      />
                    </div>
                  </td>
                  <td className="num">
                    <input
                      style={{ width: 76 }} type="number" value={param.ruleLow ?? ""}
                      disabled={!param.ruleEnabled || param.ruleOp === "lte"}
                      onChange={(e) => patch(index, { ruleLow: e.target.value === "" ? null : Number(e.target.value) })}
                    />
                  </td>
                  <td className="num">
                    <input
                      style={{ width: 76 }} type="number" value={param.ruleHigh ?? ""}
                      disabled={!param.ruleEnabled || param.ruleOp === "gte"}
                      onChange={(e) => patch(index, { ruleHigh: e.target.value === "" ? null : Number(e.target.value) })}
                    />
                  </td>
                </tr>
            ))}
          </tbody>
        </table>
        {activeProfile ? (
          <p className="muted" style={{ marginTop: 6 }}>
            Источники порогов: {activeProfile.values.map((v) => `${v.param_code} — ${
              v.status === "normative" ? v.source : `${v.source} (не норматив)`
            }`).join("; ")}.
          </p>
        ) : null}
        {error ? <div className="error-box">{error}</div> : null}
        <div className="btn-row" style={{ justifyContent: "flex-end", marginTop: 12 }}>
          <button type="button" className="btn-ghost" onClick={onClose}>Отмена</button>
          <button className="btn">Создать</button>
        </div>
      </form>
    </Modal>
  );
}
