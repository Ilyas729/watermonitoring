// Экран «План и потребление» (B4, BASELINE §6/§12): квоты, баннер при 80 %, смена плана.

import { useState } from "react";

import { orgsApi } from "../api";
import { useAuth } from "../auth";
import { usePolling } from "../hooks";
import { Badge, Spinner } from "../components/Layout";

function fmtBytes(bytes: number | null): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} КБ`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} МБ`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} ГБ`;
}

function UsageCard({
  label,
  used,
  limit,
  hint,
}: {
  label: string;
  used: number | null;
  limit: number | null;
  hint?: string;
}) {
  const unlimited = limit === null || limit === undefined;
  const ratio = unlimited || used === null ? 0 : limit > 0 ? used / limit : 0;
  const tone = unlimited || used === null
    ? "muted"
    : ratio >= 1
      ? "bad"
      : ratio >= 0.8
        ? "warn"
        : "ok";
  return (
    <div className="stat-card">
      <div className="stat-label">{label}</div>
      <div className="stat-value" style={{ fontSize: 20 }}>
        {used === null ? "—" : used.toLocaleString("ru-RU")}
        <span className="muted" style={{ fontSize: 14 }}>
          {" / "}
          {unlimited ? "без лимита" : limit!.toLocaleString("ru-RU")}
        </span>
      </div>
      <div className="stat-note">
        {unlimited || used === null ? (
          <Badge tone="muted">{unlimited ? "PRO: без лимита" : "нет данных"}</Badge>
        ) : (
          <Badge tone={tone as "ok" | "warn" | "bad"}>
            {ratio >= 1 ? "лимит исчерпан" : `${Math.round(ratio * 100)} %`}
            {ratio >= 0.8 && ratio < 1 ? " — близко к лимиту" : ""}
          </Badge>
        )}
        {hint ? <div className="muted" style={{ marginTop: 4 }}>{hint}</div> : null}
      </div>
    </div>
  );
}

export function UsagePage() {
  const { org, refreshUser } = useAuth();
  const { data, error, reload } = usePolling(() => orgsApi.usage(), 30000);
  const [switching, setSwitching] = useState(false);

  if (error) return <div className="error-box">{error}</div>;
  if (!data) return <Spinner />;

  const isOwner = org?.role === "owner";
  const warnings: string[] = [];
  const check = (label: string, used: number | null, limit: number | null) => {
    if (used !== null && limit !== null && limit > 0 && used / limit >= 0.8) {
      warnings.push(
        used / limit >= 1
          ? `«${label}»: лимит исчерпан (${used} из ${limit})`
          : `«${label}»: использовано ${Math.round((used / limit) * 100)} % лимита`,
      );
    }
  };
  check("Станции", data.usage.stations, data.limits.stations);
  check("Пользователи", data.usage.users, data.limits.users);
  check("Сообщения за сутки", data.usage.points_today, data.limits.messages_per_day);
  check("Отчёты за месяц", data.usage.reports_month, data.limits.reports_per_month);

  const changePlan = async (plan: "free" | "pro") => {
    setSwitching(true);
    try {
      await orgsApi.changePlan(plan);
      await refreshUser();
      await reload();
    } finally {
      setSwitching(false);
    }
  };

  return (
    <>
      <div className="page-head">
        <h1>План и потребление</h1>
        <Badge tone={data.plan === "pro" ? "ok" : "muted"}>
          {data.plan === "pro" ? "PRO" : "FREE"}
        </Badge>
      </div>

      {warnings.length > 0 ? (
        <div className={warnings.some((w) => w.includes("исчерпан")) ? "error-box" : "warn-box"}>
          {warnings.map((warning) => (
            <div key={warning}>{warning}</div>
          ))}
        </div>
      ) : null}

      <div className="cards">
        <UsageCard label="Станции" used={data.usage.stations} limit={data.limits.stations}
          hint="считаются все станции, включая отключённые" />
        <UsageCard label="Пользователи" used={data.usage.users} limit={data.limits.users} />
        <UsageCard label="Сообщения за сутки (МСК)" used={data.usage.points_today}
          limit={data.limits.messages_per_day} hint="новые точки; повторные отправки не считаются" />
        <UsageCard label="Отчёты за месяц (МСК)" used={data.usage.reports_month}
          limit={data.limits.reports_per_month} />
        <UsageCard label="Хранение сырья (оценка)" used={data.usage.storage_estimate_bytes}
          limit={null} hint={`ретенция плана: ${data.limits.retention_days} сут.`} />
      </div>

      <h2>Тарифный план</h2>
      <table>
        <thead>
          <tr><th>Ресурс</th><th className="num">FREE</th><th className="num">PRO</th></tr>
        </thead>
        <tbody>
          <tr><td>Станций</td><td className="num">3</td><td className="num">20</td></tr>
          <tr><td>Пользователей</td><td className="num">3</td><td className="num">10</td></tr>
          <tr><td>Отчётов в месяц</td><td className="num">5</td><td className="num">без лимита</td></tr>
          <tr><td>Сообщений в сутки</td><td className="num">10 000</td><td className="num">200 000</td></tr>
          <tr><td>Хранение сырья</td><td className="num">30 сут.</td><td className="num">90 сут.</td></tr>
        </tbody>
      </table>
      {isOwner ? (
        <div className="btn-row" style={{ marginTop: 12 }}>
          {data.plan === "free" ? (
            <button className="btn" disabled={switching} onClick={() => void changePlan("pro")}>
              Перейти на PRO
            </button>
          ) : (
            <button className="btn-ghost" disabled={switching} onClick={() => void changePlan("free")}>
              Перейти на FREE
            </button>
          )}
          <span className="muted" style={{ alignSelf: "center" }}>
            смена плана вступает в силу сразу; при даунгрейде данные старше 30 суток
            очищаются в течение суток
          </span>
        </div>
      ) : (
        <p className="muted">Смену плана выполняет владелец организации.</p>
      )}
    </>
  );
}
