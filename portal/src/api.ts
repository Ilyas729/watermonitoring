// API-клиент: fetch-обёртка, хранение токенов, авторотация по refresh.
// Работает через vite-прокси (dev) или через шлюз nginx (compose).
// Маршрутизация по сервисам (A1): auth/orgs/users -> orgs:8000,
// stations -> equipment:8001, telemetry -> telemetry:8002, reports -> reports:8003.

import type {
  ApiKey,
  AuditEntryFull,
  CompletenessResponse,
  DeviceKey,
  GapsResponse,
  Invite,
  LoginResponse,
  Member,
  NormativeProfile,
  OperatorStat,
  OrgProfile,
  QcItem,
  ReportJob,
  Rule,
  SeriesResponse,
  Station,
  StationActivity,
  StationListItem,
  Summary,
  ThresholdEvent,
  UsageResponse,
  UserMe,
} from "./types";

const ACCESS_KEY = "gm.access";
const REFRESH_KEY = "gm.refresh";

export class ApiError extends Error {
  code: string;
  status: number;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function tokens(): { access: string | null; refresh: string | null } {
  return {
    access: localStorage.getItem(ACCESS_KEY),
    refresh: localStorage.getItem(REFRESH_KEY),
  };
}

export function setTokens(access: string | null, refresh: string | null) {
  if (access) localStorage.setItem(ACCESS_KEY, access);
  else localStorage.removeItem(ACCESS_KEY);
  if (refresh) localStorage.setItem(REFRESH_KEY, refresh);
  else localStorage.removeItem(REFRESH_KEY);
}

async function refreshTokens(): Promise<boolean> {
  const { refresh } = tokens();
  if (!refresh) return false;
  const response = await fetch("/api/v1/auth/refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: refresh }),
  });
  if (!response.ok) return false;
  const data: LoginResponse = await response.json();
  setTokens(data.access_token, data.refresh_token);
  return true;
}

export async function api<T>(
  path: string,
  options: RequestInit & { raw?: boolean } = {},
): Promise<T> {
  const call = async (): Promise<Response> =>
    fetch(path, {
      ...options,
      headers: {
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(tokens().access ? { Authorization: `Bearer ${tokens().access}` } : {}),
        ...(options.headers || {}),
      },
    });

  let response = await call();
  if (response.status === 401 && (await refreshTokens())) {
    response = await call();
  }
  if (response.status === 204) return undefined as T;
  if (!response.ok) {
    let code = "error";
    let message = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      code = body?.error?.code ?? code;
      message = body?.error?.message ?? message;
    } catch {
      /* без JSON-тела */
    }
    throw new ApiError(response.status, code, message);
  }
  if (options.raw) return (await response.blob()) as unknown as T;
  return (await response.json()) as T;
}

// ---------- Аутентификация (сервис orgs, auth слит — A1) ----------

export const authApi = {
  login: (email: string, password: string) =>
    api<LoginResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  logout: (refreshToken: string) =>
    api<void>("/api/v1/auth/logout", {
      method: "POST",
      body: JSON.stringify({ refresh_token: refreshToken }),
    }),
  me: () => api<UserMe>("/api/v1/users/me"),
  orgs: () => api<{ items: never[] }>("/api/v1/auth/orgs"),
  switch: (orgId: string) =>
    api<{ access_token: string; org: OrgProfile }>(`/api/v1/auth/orgs/${orgId}/switch`, {
      method: "POST",
    }),
  requestVerification: () =>
    api<void>("/api/v1/auth/verify-email/request", { method: "POST" }),
  confirmVerification: (token: string) =>
    api<void>("/api/v1/auth/verify-email/confirm", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),
  requestReset: (email: string) =>
    api<void>("/api/v1/auth/password-reset/request", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),
  confirmReset: (token: string, newPassword: string) =>
    api<void>("/api/v1/auth/password-reset/confirm", {
      method: "POST",
      body: JSON.stringify({ token, new_password: newPassword }),
    }),
  streamTicket: (stationId: string, codes: string[]) =>
    api<{ ticket: string; url: string }>("/api/v1/auth/stream-ticket", {
      method: "POST",
      body: JSON.stringify({ station_id: stationId, codes }),
    }),
};

// ---------- Организации (сервис orgs) ----------

export const orgsApi = {
  register: (payload: { org_name: string; email: string; password: string; user_name: string }) =>
    api<{ org_id: string; user_id: string; slug: string }>("/api/v1/orgs/register", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  profile: () => api<OrgProfile>("/api/v1/orgs"),
  update: (payload: { name?: string }) =>
    api<OrgProfile>("/api/v1/orgs", { method: "PATCH", body: JSON.stringify(payload) }),
  changePlan: (plan: "free" | "pro") =>
    api<OrgProfile>("/api/v1/orgs/plan", { method: "POST", body: JSON.stringify({ plan }) }),
  usage: () => api<UsageResponse>("/api/v1/orgs/usage"),
  audit: (filters: { action?: string; entity?: string; from?: string; to?: string; limit?: number } = {}) => {
    const params = new URLSearchParams();
    if (filters.action) params.set("action", filters.action);
    if (filters.entity) params.set("entity", filters.entity);
    if (filters.from) params.set("t_from", filters.from);
    if (filters.to) params.set("t_to", filters.to);
    params.set("limit", String(filters.limit ?? 100));
    return api<{ items: AuditEntryFull[]; total: number }>(`/api/v1/orgs/audit?${params}`);
  },
  auditExportUrl: (filters: { action?: string; entity?: string } = {}) => {
    const params = new URLSearchParams();
    if (filters.action) params.set("action", filters.action);
    if (filters.entity) params.set("entity", filters.entity);
    return `/api/v1/orgs/audit/export?${params}`;
  },
  members: () => api<Member[]>("/api/v1/orgs/members"),
  changeRole: (userId: string, role: string) =>
    api<Member>(`/api/v1/orgs/members/${userId}`, { method: "PATCH", body: JSON.stringify({ role }) }),
  removeMember: (userId: string) =>
    api<void>(`/api/v1/orgs/members/${userId}`, { method: "DELETE" }),
  invites: () => api<Invite[]>("/api/v1/orgs/invites"),
  createInvite: (email: string, role: string) =>
    api<Invite>("/api/v1/orgs/invites", { method: "POST", body: JSON.stringify({ email, role }) }),
  revokeInvite: (id: string) => api<void>(`/api/v1/orgs/invites/${id}`, { method: "DELETE" }),
  acceptInvite: (token: string) =>
    api<{ org_id: string; role: string }>("/api/v1/orgs/invites/accept", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),
  apiKeys: () => api<ApiKey[]>("/api/v1/orgs/api-keys"),
  createApiKey: (name: string) =>
    api<ApiKey>("/api/v1/orgs/api-keys", { method: "POST", body: JSON.stringify({ name }) }),
  revokeApiKey: (id: string) => api<void>(`/api/v1/orgs/api-keys/${id}`, { method: "DELETE" }),
};

// ---------- Оборудование (сервис equipment, A1/B6) ----------

export const equipmentApi = {
  stations: () => api<StationListItem[]>("/api/v1/stations"),
  station: (id: string) => api<Station>(`/api/v1/stations/${id}`),
  createStation: (payload: {
    code: string;
    name: string;
    expected_interval_s: number;
    params: { code: string; unit: string; min_value: number | null; max_value: number | null }[];
    normative_profile?: string | null;
    rules?: {
      param_code: string;
      op: "between" | "lte" | "gte";
      value_low?: number | null;
      value_high?: number | null;
      duration_sec?: number;
      hysteresis_pct?: number;
      close_delay_sec?: number;
      enabled?: boolean;
    }[];
  }) =>
    api<Station>("/api/v1/stations", { method: "POST", body: JSON.stringify(payload) }),
  updateStation: (id: string, payload: Record<string, unknown>) =>
    api<Station>(`/api/v1/stations/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteStation: (id: string) => api<void>(`/api/v1/stations/${id}`, { method: "DELETE" }),
  retryRules: (stationId: string) =>
    api<Station>(`/api/v1/stations/${stationId}/rules/retry`, { method: "POST" }),
  keys: (stationId: string) => api<DeviceKey[]>(`/api/v1/stations/${stationId}/keys`),
  rotateKey: (stationId: string) =>
    api<DeviceKey>(`/api/v1/stations/${stationId}/keys`, { method: "POST" }),
  revokeKey: (stationId: string, keyId: string) =>
    api<void>(`/api/v1/stations/${stationId}/keys/${keyId}`, { method: "DELETE" }),
};

// ---------- Телеметрия (сервис telemetry) ----------

export const telemetryApi = {
  summary: () => api<Summary>("/api/v1/telemetry/summary"),
  stationsActivity: () =>
    api<{ items: StationActivity[] }>("/api/v1/telemetry/stations/activity"),
  series: (id: string, from: string, to: string, codes?: string[], maxPoints = 2000) =>
    api<SeriesResponse>(
      `/api/v1/telemetry/stations/${id}/series?t_from=${from}&t_to=${to}&max_points=${maxPoints}` +
        (codes && codes.length ? `&codes=${codes.join(",")}` : ""),
    ),
  gaps: (id: string, from: string, to: string) =>
    api<GapsResponse>(`/api/v1/telemetry/stations/${id}/gaps?t_from=${from}&t_to=${to}`),
  qc: (id: string, from: string, to: string) =>
    api<{ items: QcItem[] }>(`/api/v1/telemetry/stations/${id}/qc?t_from=${from}&t_to=${to}`).then((r) => r.items),
  completeness: (id: string, from: string, to: string) =>
    api<CompletenessResponse>(`/api/v1/telemetry/stations/${id}/completeness?t_from=${from}&t_to=${to}`),
  operatorStats: (hours = 24) =>
    api<{ hours: number; items: OperatorStat[] }>(`/api/v1/operator/stats?hours=${hours}`),
  // Правила и события (BASELINE §8/§9)
  normatives: () => api<NormativeProfile[]>("/api/v1/data/normatives"),
  rules: (stationId: string) => api<Rule[]>(`/api/v1/telemetry/stations/${stationId}/rules`),
  createRule: (
    stationId: string,
    payload: {
      param_code: string;
      op: "between" | "lte" | "gte";
      value_low?: number | null;
      value_high?: number | null;
      duration_sec?: number;
      hysteresis_pct?: number;
      close_delay_sec?: number;
      enabled?: boolean;
    },
  ) =>
    api<Rule>(`/api/v1/telemetry/stations/${stationId}/rules`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateRule: (stationId: string, ruleId: string, payload: Record<string, unknown>) =>
    api<Rule>(`/api/v1/telemetry/stations/${stationId}/rules/${ruleId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteRule: (stationId: string, ruleId: string) =>
    api<void>(`/api/v1/telemetry/stations/${stationId}/rules/${ruleId}`, { method: "DELETE" }),
  stationEvents: (stationId: string, status = "all") =>
    api<ThresholdEvent[]>(
      `/api/v1/telemetry/stations/${stationId}/events?status=${status}`,
    ),
  openEvents: (limit = 50) =>
    api<ThresholdEvent[]>(`/api/v1/telemetry/events/open?limit=${limit}`),
  ackEvent: (eventId: string, note?: string) =>
    api<ThresholdEvent>(`/api/v1/telemetry/events/${eventId}/ack`, {
      method: "POST",
      body: JSON.stringify({ note: note ?? null }),
    }),
  closeEvent: (eventId: string, reason: string) =>
    api<ThresholdEvent>(`/api/v1/telemetry/events/${eventId}/close`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  correctPoint: (payload: {
    station_id: string;
    ts: string;
    param_code: string;
    value?: number;
    quality?: "g" | "s";
    reason: string;
  }) =>
    api<{
      station_id: string;
      param_code: string;
      ts: string;
      value: number;
      quality: string;
      corrected: boolean;
    }>("/api/v1/telemetry/points/correct", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

// ---------- Отчёты (сервис reports) ----------

export const reportsApi = {
  list: (status?: string) =>
    api<ReportJob[]>(`/api/v1/reports${status ? `?status=${status}` : ""}`),
  create: (kind: string, params: Record<string, unknown>) =>
    api<ReportJob>("/api/v1/reports", { method: "POST", body: JSON.stringify({ kind, params }) }),
  get: (id: string) => api<ReportJob>(`/api/v1/reports/${id}`),
  downloadUrl: (id: string) => `/api/v1/reports/${id}/download`,
};

// ---------- Песочница приёма (BASELINE §6/§12, ревизия 5) ----------

export const sandboxApi = {
  /** Тестовый пакет в канал sandbox: Bearer пользователя + X-Station-Token.
   *  Ошибки НЕ бросаются: экран песочницы показывает фактический код ответа
   *  201/200/401/403/409/429 и метку источника (§6). */
  ingest: async (deviceKey: string, values: Record<string, number>) => {
    const call = () =>
      fetch("/api/v1/ingest", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Station-Token": deviceKey,
          ...(tokens().access ? { Authorization: `Bearer ${tokens().access}` } : {}),
        },
        body: JSON.stringify({ points: [{ ts: new Date().toISOString(), values }] }),
      });
    let response = await call();
    if (response.status === 401 && (await refreshTokens())) {
      response = await call();
    }
    let body: { error?: { code?: string; message?: string } } = {};
    try {
      body = await response.json();
    } catch {
      /* без JSON-тела */
    }
    return {
      status: response.status,
      code: body?.error?.code ?? (response.ok ? "ok" : `http_${response.status}`),
      message:
        body?.error?.message ?? (response.ok ? "Тестовый пакет принят" : `HTTP ${response.status}`),
    };
  },
};
