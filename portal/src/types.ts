// Типы API-сущностей портала (совпадают с pydantic-схемами сервисов)

export interface OrgInfo {
  org_id: string;
  org_name: string;
  slug: string;
  tariff: string;
  role: string;
  created_at: string;
}

export interface LoginResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  org: OrgInfo | null;
  memberships: OrgInfo[];
}

export interface UserMe {
  id: string;
  email: string;
  name: string;
  is_operator: boolean;
  email_verified: boolean;
  memberships: OrgInfo[];
}

export interface Parameter {
  code: string;
  unit: string;
  min_value: number | null;
  max_value: number | null;
}

export interface Station {
  id: string;
  code: string;
  name: string;
  status: string;
  expected_interval_s: number;
  created_at: string;
  disabled_at: string | null;
  params: Parameter[];
  device_key?: string;
  normative_profile?: string | null;
  rules_applied?: boolean;
}

export interface Rule {
  id: string;
  station_id: string;
  param_code: string;
  op: "between" | "lte" | "gte";
  value_low: number | null;
  value_high: number | null;
  duration_sec: number;
  hysteresis_pct: number;
  close_delay_sec: number;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface ThresholdEvent {
  id: string;
  station_id: string;
  rule_id: string | null;
  param_code: string;
  unit: string;
  op: string;
  side: "above" | "below";
  norm_low: number | null;
  norm_high: number | null;
  opened_at: string;
  closed_at: string | null;
  close_reason: string | null;
  extremum_min: number | null;
  extremum_max: number | null;
  exceed_seconds: number;
  last_ts: string | null;
  last_value: number | null;
  ack_by: string | null;
  ack_at: string | null;
  ack_note: string | null;
}

export interface NormativeValue {
  param_code: string;
  unit: string;
  op: "between" | "lte" | "gte";
  value_low: number | null;
  value_high: number | null;
  source: string;
  status: "normative" | "expert";
  note: string;
}

export interface NormativeProfile {
  code: string;
  name: string;
  description: string;
  values: NormativeValue[];
}

export interface StationListItem {
  id: string;
  code: string;
  name: string;
  status: string;
  expected_interval_s: number;
  created_at: string;
}

export interface StationActivity {
  station_id: string;
  last_point_at: string | null;
  points_24h: number;
}

export interface DeviceKey {
  id: string;
  key_prefix: string;
  status: string;
  created_at: string;
  grace_until: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  device_key?: string;
}

export interface UsageResponse {
  plan: string;
  limits: {
    stations: number;
    users: number;
    reports_per_month: number | null;
    messages_per_day: number;
    retention_days: number;
  };
  usage: {
    users: number;
    stations: number | null;
    points_today: number | null;
    reports_month: number | null;
    storage_estimate_bytes: number | null;
  };
  storage_note: string;
}

export interface AuditEntryFull {
  id: number;
  service: string;
  user_id: string | null;
  action: string;
  entity: string;
  entity_id: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface SeriesPoint {
  ts: string;
  v: number;
  min?: number | null;
  max?: number | null;
  n?: number | null;
}

export interface SeriesItem {
  code: string;
  unit: string;
  bucket_s: number;
  raw_points: number;
  points: SeriesPoint[];
}

export interface SeriesResponse {
  station_id: string;
  from: string;
  to: string;
  series: SeriesItem[];
}

export interface Gap {
  from: string;
  to: string;
  duration_s: number;
  missing_est: number;
}

export interface GapsResponse {
  station_id: string;
  items: { code: string; unit: string; expected_interval_s: number; gaps: Gap[] }[];
}

export interface CompletenessResponse {
  station_id: string;
  window_from: string;
  window_to: string;
  active_window: { from: string; to: string; seconds: number };
  items: {
    code: string;
    unit: string;
    expected: number;
    received: number;
    completeness: number | null;
    degenerate_full: boolean;
  }[];
}

export interface Summary {
  stations_total: number;
  stations_active_24h: number;
  points_24h: number;
  points_prev_24h: number;
  avg_completeness_24h: number;
  open_events: number;
  last_point_at: string | null;
}

export interface ReportJob {
  id: string;
  kind: string;
  params: Record<string, unknown>;
  status: "queued" | "running" | "done" | "failed";
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  file_name: string | null;
  file_size: number | null;
  error: string | null;
  duration_ms: number | null;
}

export interface Member {
  user_id: string;
  email: string;
  name: string;
  role: string;
  created_at: string;
}

export interface Invite {
  id: string;
  email: string;
  role: string;
  created_at: string;
  expires_at: string;
  accepted_at: string | null;
  revoked: boolean;
  url?: string;
}

export interface ApiKey {
  id: string;
  name: string;
  key_prefix: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  key?: string;
}

export interface AuditEntry {
  id: number;
  user_id: string | null;
  action: string;
  entity: string;
  entity_id: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface OrgProfile {
  id: string;
  name: string;
  slug: string;
  tariff: string;
  settings: Record<string, unknown>;
  created_at: string;
}

export interface OperatorStat {
  org_id: string;
  org_name: string;
  stations_total: number;
  stations_active: number;
  points_period: number;
  points_prev: number;
  avg_completeness: number;
}

/** QC-счётчики станции за окно (§8/§16, ревизия 5): выбросы за физический
 * диапазон датчика — отдельно от агрегатов (§19.7). */
export interface QcItem {
  code: string;
  unit: string;
  ok: number;
  out_of_range: number;
}
