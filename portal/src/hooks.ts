// Хуки: опрос (polling) и SSE-подписка (BASELINE §8: сначала polling, SSE сверху).

import { useCallback, useEffect, useRef, useState } from "react";

import { authApi } from "./api";
import { useAuth } from "./auth";

export function usePolling<T>(loader: () => Promise<T>, intervalMs = 5000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  const tick = useCallback(async () => {
    try {
      const result = await loaderRef.current();
      setData(result);
      setError(null);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, []);

  useEffect(() => {
    void tick();
    const timer = window.setInterval(() => void tick(), intervalMs);
    return () => window.clearInterval(timer);
  }, [tick, intervalMs]);

  return { data, error, reload: tick };
}

export interface LivePoint {
  code: string;
  ts: string;
  v: number;
}

/** SSE-поток станции. Билет берётся у auth (EventSource не умеет заголовки);
 * при ошибке соединения вызывающий код остаётся на polling.
 * При переключении организации (BASELINE §7) соединение ЗАКРЫВАЕТСЯ и
 * переподключается с новым билетом — старый билет привязан к прежней org. */
export function useStationStream(
  stationId: string | null,
  codes: string[],
  onPoints: (points: LivePoint[]) => void,
) {
  const { org } = useAuth();
  const orgId = org?.org_id ?? null;
  const [connected, setConnected] = useState(false);
  const onPointsRef = useRef(onPoints);
  onPointsRef.current = onPoints;

  useEffect(() => {
    if (!stationId) return;
    let source: EventSource | null = null;
    let stopped = false;
    let retry = 0;

    const connect = async () => {
      if (stopped) return;
      try {
        const ticket = await authApi.streamTicket(stationId, codes);
        source = new EventSource(`/api/v1/telemetry/stations/${stationId}/stream?ticket=${ticket.ticket}`);
        source.addEventListener("open", () => {
          setConnected(true);
          retry = 0;
        });
        source.addEventListener("snapshot", (event) => {
          const payload = JSON.parse((event as MessageEvent).data);
          onPointsRef.current(payload.points ?? []);
        });
        source.addEventListener("points", (event) => {
          const payload = JSON.parse((event as MessageEvent).data);
          onPointsRef.current(payload.points ?? []);
        });
        source.addEventListener("error", () => {
          setConnected(false);
          source?.close();
          if (!stopped && retry < 5) {
            retry += 1;
            window.setTimeout(() => void connect(), 2000 * retry);
          }
        });
      } catch {
        setConnected(false);
      }
    };

    void connect();
    return () => {
      stopped = true;
      source?.close();
      setConnected(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stationId, codes.join(","), orgId]);

  return { connected };
}
