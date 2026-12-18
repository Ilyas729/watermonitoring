// Панель оператора платформы: cross-организационная статистика (claim oper в JWT).

import { useState } from "react";

import { telemetryApi } from "../api";
import { usePolling } from "../hooks";
import { Badge, EmptyState, Spinner } from "../components/Layout";

export function OperatorPage() {
  const [hours, setHours] = useState(24);
  const { data, error } = usePolling(() => telemetryApi.operatorStats(hours), 15000);

  return (
    <>
      <div className="page-head">
        <h1>Оператор платформы</h1>
        <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
          <option value={1}>1 час</option>
          <option value={24}>24 часа</option>
          <option value={168}>7 дней</option>
        </select>
      </div>
      <p className="muted">
        Статистика всех организаций за окно. Считается функцией SECURITY DEFINER
        (telemetry.operator_stats) — RLS-изоляция не нарушается.
      </p>
      {error ? <div className="error-box">{error}</div> : null}
      {!data ? (
        <Spinner />
      ) : data.items.length === 0 ? (
        <EmptyState title="Нет данных" />
      ) : (
        <div className="op-grid">
          {data.items.map((item) => (
            <div className="op-card" key={item.org_id}>
              <div className="page-head" style={{ marginBottom: 8 }}>
                <b>{item.org_name}</b>
                <Badge tone={item.avg_completeness >= 0.95 ? "ok" : item.avg_completeness >= 0.8 ? "warn" : "bad"}>
                  полнота {(item.avg_completeness * 100).toFixed(1)} %
                </Badge>
              </div>
              <table>
                <tbody>
                  <tr><td>Станций</td><td className="num">{item.stations_total}</td></tr>
                  <tr><td>Активны</td><td className="num">{item.stations_active}</td></tr>
                  <tr><td>Точек за окно</td><td className="num">{item.points_period.toLocaleString("ru-RU")}</td></tr>
                  <tr><td>Точек за прошлое окно</td><td className="num">{item.points_prev.toLocaleString("ru-RU")}</td></tr>
                </tbody>
              </table>
              <div className="op-bar">
                <div
                  style={{
                    width: `${item.stations_total ? (item.stations_active / item.stations_total) * 100 : 0}%`,
                  }}
                />
              </div>
              <div className="muted" style={{ marginTop: 6, fontSize: 12 }}>
                активность станций: {item.stations_active} из {item.stations_total}
              </div>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
