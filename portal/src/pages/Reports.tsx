// Отчёты: создание заданий (4 PDF-шаблона + XLSX), статус, скачивание.

import { useState } from "react";

import { equipmentApi, reportsApi } from "../api";
import { useAuth } from "../auth";
import { usePolling } from "../hooks";
import { Badge, EmptyState, Modal, Spinner } from "../components/Layout";
import type { StationListItem } from "../types";

const KINDS: { kind: string; label: string; fields: string[] }[] = [
  { kind: "pdf_station_daily", label: "Суточный отчёт станции (PDF)", fields: ["station", "date"] },
  { kind: "pdf_station_period", label: "Отчёт станции за период (PDF)", fields: ["station", "range"] },
  { kind: "pdf_org_summary", label: "Сводный отчёт организации (PDF)", fields: ["range"] },
  { kind: "pdf_gaps", label: "Отчёт о пропусках данных (PDF)", fields: ["station", "range"] },
  { kind: "xlsx_series", label: "Экспорт рядов телеметрии (XLSX)", fields: ["station", "range"] },
];

function isoNow() {
  return new Date().toISOString();
}
function isoDaysAgo(days: number) {
  return new Date(Date.now() - days * 86400_000).toISOString();
}

export function ReportsPage() {
  const { org } = useAuth();
  const { data: jobs, error, reload } = usePolling(() => reportsApi.list(), 5000);
  const [creating, setCreating] = useState(false);

  // B7: создание отчётов — owner/operator; viewer только читает список.
  const canCreate = org?.role === "owner" || org?.role === "operator";

  if (error) return <div className="error-box">{error}</div>;
  if (!jobs) return <Spinner />;

  return (
    <>
      <div className="page-head">
        <h1>Отчёты</h1>
        {canCreate ? <button className="btn" onClick={() => setCreating(true)}>+ Задание</button> : null}
      </div>
      <p className="muted">
        Фоновая генерация: 4 шаблона PDF (графики + таблицы + полнота) и экспорт XLSX.
        Статус обновляется каждые 5 с.
      </p>
      {jobs.length === 0 ? (
        <EmptyState title="Заданий пока нет" hint="Создайте первый отчёт" />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Тип</th><th>Статус</th><th>Создан</th><th className="num">Длительность</th><th>Файл</th><th>Ошибка</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((job) => (
              <tr key={job.id}>
                <td>{KINDS.find((k) => k.kind === job.kind)?.label ?? job.kind}</td>
                <td>
                  <Badge
                    tone={
                      job.status === "done" ? "ok" : job.status === "failed" ? "bad" : job.status === "running" ? "warn" : "muted"
                    }
                  >
                    {job.status}
                  </Badge>
                </td>
                <td className="muted">{new Date(job.created_at).toLocaleString("ru-RU")}</td>
                <td className="num">{job.duration_ms ? `${(job.duration_ms / 1000).toFixed(1)} с` : "—"}</td>
                <td>
                  {job.status === "done" && job.file_name ? (
                    <a
                      href={reportsApi.downloadUrl(job.id)}
                      download={job.file_name}
                      onClick={(event) => {
                        event.preventDefault();
                        void fetch(reportsApi.downloadUrl(job.id), {
                          headers: {
                            Authorization: `Bearer ${localStorage.getItem("gm.access") ?? ""}`,
                          },
                        })
                          .then((response) => {
                            if (!response.ok) throw new Error(String(response.status));
                            return response.blob();
                          })
                          .then((blob) => {
                            const url = URL.createObjectURL(blob);
                            const link = document.createElement("a");
                            link.href = url;
                            link.download = job.file_name ?? "report";
                            link.click();
                            URL.revokeObjectURL(url);
                          })
                          .catch(() => window.open(reportsApi.downloadUrl(job.id), "_blank"));
                      }}
                    >
                      {job.file_name}
                    </a>
                  ) : (
                    "—"
                  )}
                </td>
                <td className="muted" style={{ maxWidth: 260, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {job.error ?? ""}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {creating ? (
        <CreateJobModal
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

function CreateJobModal({ onClose, onCreated }: { onClose: () => void; onCreated: () => void }) {
  const [kind, setKind] = useState<string>("pdf_station_daily");
  const [stations, setStations] = useState<StationListItem[] | null>(null);
  const [stationId, setStationId] = useState("");
  const [date, setDate] = useState(new Date().toISOString().slice(0, 10));
  const [rangeDays, setRangeDays] = useState(7);
  const [includeSandbox, setIncludeSandbox] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useState(() => {
    void equipmentApi.stations().then((items) => {
      setStations(items);
      if (items.length > 0) setStationId(items[0].id);
    });
  });

  const needsStation = KINDS.find((k) => k.kind === kind)?.fields.includes("station");
  const needsDate = KINDS.find((k) => k.kind === kind)?.fields.includes("date");
  const needsRange = KINDS.find((k) => k.kind === kind)?.fields.includes("range");
  const isXlsx = kind === "xlsx_series";

  const submit = async () => {
    setError(null);
    try {
      const params: Record<string, unknown> = {};
      if (needsStation) params.station_id = stationId;
      if (needsDate) params.date = date;
      if (needsRange) {
        params.t_from = isoDaysAgo(rangeDays);
        params.t_to = isoNow();
      }
      // Флаг включения точек песочницы в XLSX (§6/§16, ревизия 5):
      // по умолчанию тестовые данные исключены (§19.7).
      if (isXlsx) params.include_sandbox = includeSandbox;
      await reportsApi.create(kind, params);
      onCreated();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Ошибка");
    }
  };

  return (
    <Modal title="Новое задание отчёта" onClose={onClose}>
      <div className="field">
        <label>Тип отчёта</label>
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          {KINDS.map((option) => (
            <option key={option.kind} value={option.kind}>
              {option.label}
            </option>
          ))}
        </select>
      </div>
      {needsStation ? (
        <div className="field">
          <label>Станция</label>
          <select value={stationId} onChange={(e) => setStationId(e.target.value)}>
            {(stations ?? []).map((station) => (
              <option key={station.id} value={station.id}>
                {station.name} ({station.code})
              </option>
            ))}
          </select>
          {stations && stations.length === 0 ? <span className="muted">Нет станций</span> : null}
        </div>
      ) : null}
      {needsDate ? (
        <div className="field">
          <label>Сутки</label>
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </div>
      ) : null}
      {needsRange ? (
        <div className="field">
          <label>Период</label>
          <select value={rangeDays} onChange={(e) => setRangeDays(Number(e.target.value))}>
            <option value={1}>Сутки</option>
            <option value={7}>7 дней</option>
            <option value={30}>30 дней</option>
          </select>
        </div>
      ) : null}
      {isXlsx ? (
        <div className="field">
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={includeSandbox}
              onChange={(e) => setIncludeSandbox(e.target.checked)}
            />
            Включить данные песочницы (источник sandbox, §6) — по умолчанию
            тестовые точки исключены из листов (§19.7)
          </label>
        </div>
      ) : null}
      {error ? <div className="error-box">{error}</div> : null}
      <div className="btn-row" style={{ justifyContent: "flex-end", marginTop: 10 }}>
        <button className="btn-ghost" onClick={onClose}>Отмена</button>
        <button className="btn" onClick={() => void submit()}>Поставить в очередь</button>
      </div>
    </Modal>
  );
}
