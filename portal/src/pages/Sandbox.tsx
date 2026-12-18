// Экран «Песочница» (BASELINE §6/§12, ревизия 5): тестовый приём телеметрии
// по device-ключу с источником sandbox. Выбор станции подгружает её параметры;
// ключ вставляется пользователем и живёт только в памяти вкладки.

import { useEffect, useState } from "react";

import { equipmentApi } from "../api";
import { EmptyState, Spinner } from "../components/Layout";
import { SandboxTester } from "../components/SandboxTester";
import type { Station, StationListItem } from "../types";

export function SandboxPage() {
  const [stations, setStations] = useState<StationListItem[] | null>(null);
  const [selected, setSelected] = useState<Station | null>(null);
  const [stationId, setStationId] = useState("");

  useEffect(() => {
    equipmentApi
      .stations()
      .then((items) => setStations(items))
      .catch(() => setStations([]));
  }, []);

  useEffect(() => {
    if (!stationId) {
      setSelected(null);
      return;
    }
    equipmentApi
      .station(stationId)
      .then(setSelected)
      .catch(() => setSelected(null));
  }, [stationId]);

  if (stations === null) return <Spinner />;
  if (!stations.length) {
    return (
      <EmptyState
        title="Нет станций"
        hint="Создайте станцию в реестре — и возвращайтесь проверять приём."
      />
    );
  }

  return (
    <div>
      <h1>Песочница приёма</h1>
      <p className="muted">
        Проверьте, как станция принимает данные, — без влияния на рабочие
        агрегаты, пороги и отчёты (§6/§19.7). Отправка идёт от вашего имени
        (operator/owner), точки помечаются источником <b>sandbox</b>.
      </p>
      <div className="field">
        <label>Станция</label>
        <select value={stationId} onChange={(e) => setStationId(e.target.value)}>
          <option value="">— выберите станцию —</option>
          {stations.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name} ({s.code})
            </option>
          ))}
        </select>
      </div>
      {selected ? (
        <SandboxTester
          key={selected.id}
          params={selected.params.map((p) => ({ code: p.code, unit: p.unit }))}
        />
      ) : (
        <EmptyState
          title="Станция не выбрана"
          hint="Выберите станцию — появятся её параметры и форма тестового пакета."
        />
      )}
    </div>
  );
}
