// Главный экран: карточки состояния организации (polling 15 c).
// Четвёртый компонент дашборда — открытые события (BASELINE §5).

import { Link } from "react-router-dom";

import { LineChart, StatCard } from "../components/Layout";
import { useAuth } from "../auth";
import { usePolling } from "../hooks";
import { equipmentApi, telemetryApi } from "../api";

export function DashboardPage() {
  const { org } = useAuth();
  const { data: summary, error } = usePolling(() => telemetryApi.summary(), 15000);
  const { data: openEvents } = usePolling(() => telemetryApi.openEvents(20), 15000);
  const { data: stations } = usePolling(() => equipmentApi.stations(), 60000);

  const completenessPercent = summary ? (summary.avg_completeness_24h * 100).toFixed(1) : "—";
  const completenessTone = !summary
    ? "muted"
    : summary.avg_completeness_24h >= 0.95
      ? "ok"
      : summary.avg_completeness_24h >= 0.8
        ? "warn"
        : "bad";
  const stationName = (id: string) =>
    stations?.find((s) => s.id === id)?.name ?? "станция";

  return (
    <>
      <div className="page-head">
        <h1>Обзор — {org?.org_name ?? ""}</h1>
        <span className="muted">обновление каждые 15 с</span>
      </div>
      {error ? <div className="error-box">{error}</div> : null}
      {!summary ? (
        <div className="spinner" />
      ) : (
        <>
          <div className="cards">
            <StatCard label="Станций" value={String(summary.stations_total)} />
            <StatCard label="Активны за 24 ч" value={String(summary.stations_active_24h)} />
            <StatCard label="Точек за 24 ч" value={summary.points_24h.toLocaleString("ru-RU")} />
            <StatCard
              label="Открытые события"
              value={String(summary.open_events)}
              note="превышения нормативов (BASELINE §5)"
            />
            <StatCard
              label={`Полнота · ${completenessTone === "ok" ? "норма" : "внимание"}`}
              value={`${completenessPercent}%`}
              note="по активному окну станций (BASELINE §16)"
            />
          </div>

          <h2>Открытые события</h2>
          {!openEvents || openEvents.length === 0 ? (
            <p className="muted">Открытых превышений нет.</p>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Станция</th>
                  <th>Параметр</th>
                  <th>Открыто (МСК)</th>
                  <th>Сторона</th>
                  <th className="num">Длительность</th>
                  <th className="num">Экстремум</th>
                  <th>Квитирование</th>
                </tr>
              </thead>
              <tbody>
                {openEvents.map((event) => (
                  <tr key={event.id} className="clickable">
                    <td>
                      <Link to={`/stations/${event.station_id}`}>{stationName(event.station_id)}</Link>
                    </td>
                    <td>
                      {event.param_code} <span className="muted">{event.unit}</span>
                    </td>
                    <td className="muted">{new Date(event.opened_at).toLocaleString("ru-RU")}</td>
                    <td>{event.side === "above" ? "выше норматива" : "ниже норматива"}</td>
                    <td className="num">{Math.round(event.exceed_seconds / 60)} мин</td>
                    <td className="num">
                      {event.side === "above"
                        ? (event.extremum_max ?? "—")
                        : (event.extremum_min ?? "—")}
                    </td>
                    <td className="muted">{event.ack_at ? "заквитировано" : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          <h2>Последняя точка данных</h2>
          <p className="muted">
            {summary.last_point_at
              ? new Date(summary.last_point_at).toLocaleString("ru-RU")
              : "данных пока нет"}
          </p>
          <h2>Сводка</h2>
          <table>
            <tbody>
              <tr>
                <td>Точек за предыдущие 24 ч</td>
                <td className="num">{summary.points_prev_24h.toLocaleString("ru-RU")}</td>
              </tr>
              <tr>
                <td>Динамика приёма</td>
                <td className="num">
                  {summary.points_prev_24h > 0
                    ? `${(((summary.points_24h - summary.points_prev_24h) / summary.points_prev_24h) * 100).toFixed(1)} %`
                    : "—"}
                </td>
              </tr>
              <tr>
                <td>Тариф организации</td>
                <td className="num">{org?.tariff === "pro" ? "PRO" : "FREE"}</td>
              </tr>
            </tbody>
          </table>
        </>
      )}
      {/* Декоративный спарклайн заглушек нет: реальные графики — на странице станции */}
      <div style={{ display: "none" }}>
        <LineChart points={[]} unit="" />
      </div>
    </>
  );
}
