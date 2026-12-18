// Журнал аудита (B5): сводный по всем сервисам, фильтры, экспорт CSV, читаемые детали.

import { useState } from "react";

import { orgsApi } from "../api";
import { usePolling } from "../hooks";
import { Badge, Spinner } from "../components/Layout";
import type { AuditEntryFull } from "../types";

const ACTION_TITLES: Record<string, string> = {
  "auth.login": "Вход в систему",
  "auth.switch_org": "Переключение организации",
  "seed.demo": "Демо-данные",
  "org.update": "Изменение организации",
  "org.plan_change": "Смена плана",
  "invite.create": "Приглашение создано",
  "invite.revoke": "Приглашение отозвано",
  "member.role_change": "Изменение роли участника",
  "member.remove": "Удаление участника",
  "api_key.create": "API-ключ создан",
  "api_key.revoke": "API-ключ отозван",
  "station.create": "Станция создана",
  "station.update": "Станция изменена",
  "station.delete": "Станция удалена",
  "key.rotate": "Ротация ключа устройства",
  "key.revoke": "Отзыв ключа устройства",
  "report.create": "Отчёт создан",
  "report.download": "Отчёт скачан",
};

const PAYLOAD_KEYS: Record<string, string> = {
  code: "код",
  name: "название",
  role: "роль",
  email: "e-mail",
  status: "статус",
  plan: "план",
  from: "было",
  to: "стало",
  kind: "тип",
  file: "файл",
  station_id: "станция",
  user_agent: "клиент",
  grace_hours: "grace, ч",
  params: "параметры",
  expected_interval_s: "интервал, с",
  from_org: "из организации",
  source: "источник",
};

function readablePayload(entry: AuditEntryFull): string {
  const parts: string[] = [];
  for (const [key, value] of Object.entries(entry.payload ?? {})) {
    const title = PAYLOAD_KEYS[key] ?? key;
    let rendered = value;
    if (Array.isArray(value)) rendered = value.join(", ");
    else if (value !== null && typeof value === "object") rendered = JSON.stringify(value);
    parts.push(`${title}: ${rendered}`);
  }
  return parts.join("; ");
}

export function AuditPage() {
  const [action, setAction] = useState("");
  const [entity, setEntity] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [applied, setApplied] = useState<{ action: string; entity: string; from: string; to: string }>({
    action: "", entity: "", from: "", to: "",
  });

  const { data, error } = usePolling(
    () => orgsApi.audit({
      action: applied.action || undefined,
      entity: applied.entity || undefined,
      from: applied.from ? new Date(applied.from).toISOString() : undefined,
      to: applied.to ? new Date(applied.to).toISOString() : undefined,
      limit: 200,
    }),
    30000,
  );

  const apply = () => setApplied({ action, entity, from, to });

  if (error) return <div className="error-box">{error}</div>;

  return (
    <>
      <div className="page-head">
        <h1>Журнал аудита</h1>
        <a
          className="btn-ghost"
          href={orgsApi.auditExportUrl({
            action: applied.action || undefined,
            entity: applied.entity || undefined,
          })}
        >
          Экспорт CSV
        </a>
      </div>
      <p className="muted">
        Сводный журнал действий по всем сервисам платформы (организации, оборудование,
        телеметрия, отчёты). Доступен ролям owner и operator.
      </p>

      <div className="cards" style={{ marginBottom: 14 }}>
        <div className="field">
          <label>Действие (часть кода)</label>
          <input value={action} onChange={(e) => setAction(e.target.value)} placeholder="station." />
        </div>
        <div className="field">
          <label>Объект</label>
          <input value={entity} onChange={(e) => setEntity(e.target.value)} placeholder="station / report / …" />
        </div>
        <div className="field">
          <label>С (дата)</label>
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        </div>
        <div className="field">
          <label>По (дата)</label>
          <input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </div>
        <div className="field" style={{ alignSelf: "end" }}>
          <button className="btn" onClick={apply}>Применить</button>
        </div>
      </div>

      {!data ? (
        <Spinner />
      ) : data.items.length === 0 ? (
        <p className="muted">Записей нет.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Время</th>
              <th>Сервис</th>
              <th>Действие</th>
              <th>Объект</th>
              <th>Детали</th>
            </tr>
          </thead>
          <tbody>
            {data.items.map((entry) => (
              <tr key={`${entry.service}-${entry.id}`}>
                <td className="muted">{new Date(entry.created_at).toLocaleString("ru-RU")}</td>
                <td><Badge tone="muted">{entry.service}</Badge></td>
                <td>{ACTION_TITLES[entry.action] ?? entry.action}</td>
                <td className="muted">
                  {entry.entity}
                  {entry.entity_id ? ` · ${entry.entity_id.slice(0, 8)}…` : ""}
                </td>
                <td className="muted">{readablePayload(entry) || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
