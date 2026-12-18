// Песочница приёма (BASELINE §6/§12, ревизия 5): тестовый пакет в канал
// sandbox — Bearer пользователя + ключ устройства. Ключ живёт ТОЛЬКО в памяти
// вкладки (state), не сохраняется ни в localStorage, ни в URL (§6).
// Экран показывает фактический код ответа: 201/200/401/403/429 и метку
// источника; точки песочницы исключены из агрегатов и порогов (§19.7).

import { useMemo, useState } from "react";

import { sandboxApi } from "../api";
import { Badge } from "./Layout";

export interface SandboxParam {
  code: string;
  unit: string;
}

const CODE_LABELS: Record<number, string> = {
  201: "201 — тестовый пакет принят (новые точки)",
  200: "200 — идемпотентный дубликат (квоту не расходует)",
  401: "401 — ключ или токен недействительны",
  403: "403 — нет прав на песочницу этой организации",
  409: "409 — станция отключена",
  429: "429 — суточная квота сообщений исчерпана (Retry-After в заголовке)",
};

export function SandboxTester({
  deviceKey,
  params,
}: {
  deviceKey?: string | null;
  params: SandboxParam[];
}) {
  const [key, setKey] = useState(deviceKey ?? "");
  const [values, setValues] = useState<Record<string, string>>({});
  const [result, setResult] = useState<{
    status: number;
    code: string;
    message: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);

  const payloadPreview = useMemo(() => {
    const filled: Record<string, number> = {};
    for (const p of params) {
      const raw = values[p.code];
      if (raw !== undefined && raw !== "") filled[p.code] = Number(raw);
    }
    return JSON.stringify({ points: [{ ts: new Date().toISOString(), values: filled }] }, null, 2);
  }, [params, values]);

  const send = async () => {
    setBusy(true);
    setResult(null);
    const filled: Record<string, number> = {};
    for (const p of params) {
      const raw = values[p.code];
      if (raw !== undefined && raw !== "" && Number.isFinite(Number(raw))) {
        filled[p.code] = Number(raw);
      }
    }
    try {
      const response = await sandboxApi.ingest(key.trim(), filled);
      setResult(response);
    } finally {
      setBusy(false);
    }
  };

  const canSend = key.trim().length > 0 && params.some((p) => values[p.code] !== undefined && values[p.code] !== "");

  return (
    <div className="sandbox-tester">
      <p className="muted">
        Пакет уходит на <code>POST /api/v1/ingest</code> с заголовками{" "}
        <code>X-Station-Token</code> (ключ устройства) и <code>Authorization</code>{" "}
        (ваша сессия) — источник <b>sandbox</b>. Тестовые точки исключены из
        агрегатов, порогов и отчётов по умолчанию (инвариант §19.7) и не
        перезаписывают данные устройства.
      </p>
      <div className="field">
        <label>Ключ устройства (только в памяти вкладки)</label>
        <input
          value={key}
          onChange={(e) => setKey(e.target.value)}
          placeholder="вставьте ключ, показанный при создании/ротации"
          autoComplete="off"
          spellCheck={false}
        />
      </div>
      {params.length ? (
        <div className="grid-2">
          {params.map((p) => (
            <div className="field" key={p.code}>
              <label>
                {p.code}, {p.unit}
              </label>
              <input
                value={values[p.code] ?? ""}
                onChange={(e) => setValues({ ...values, [p.code]: e.target.value })}
                inputMode="decimal"
                placeholder="значение тестового пакета"
              />
            </div>
          ))}
        </div>
      ) : null}
      <div className="btn-row">
        <button className="btn" onClick={() => void send()} disabled={busy || !canSend}>
          {busy ? "Отправка…" : "Отправить тестовый пакет"}
        </button>
      </div>
      <details className="sandbox-payload">
        <summary className="muted">Тело пакета (предпросмотр)</summary>
        <pre>{payloadPreview}</pre>
      </details>
      {result ? (
        <div className={`sandbox-result sandbox-result-${result.status < 400 ? "ok" : "bad"}`}>
          <div className="sandbox-result-head">
            <Badge tone={result.status < 400 ? "ok" : "bad"}>
              {CODE_LABELS[result.status] ?? `HTTP ${result.status}`}
            </Badge>
            <Badge tone="muted">источник: sandbox</Badge>
          </div>
          <div className="muted">
            {result.code} — {result.message}
          </div>
        </div>
      ) : null}
    </div>
  );
}
