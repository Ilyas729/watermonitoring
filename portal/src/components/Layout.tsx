// Общие UI-компоненты: каркас, SVG-график, карточки, значки, пустые состояния.

import { useState, type ReactNode } from "react";
import { Link, NavLink, useNavigate } from "react-router-dom";

import { useAuth } from "../auth";

export function Spinner() {
  return <div className="spinner" aria-label="Загрузка" />;
}

export function Badge({ tone, children }: { tone: "ok" | "warn" | "bad" | "muted"; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

export function StatCard({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="stat-card">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {note ? <div className="stat-note">{note}</div> : null}
    </div>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="empty">
      <div className="empty-title">{title}</div>
      {hint ? <div className="muted">{hint}</div> : null}
    </div>
  );
}

export function Modal({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(event) => event.stopPropagation()}>
        <div className="modal-head">
          <b>{title}</b>
          <button className="btn-ghost" onClick={onClose}>Закрыть</button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  );
}

/** SVG-линейный график с наведением (без сторонних библиотек).
 * Ревизия 5: пунктирные линии норматива (§11/§9) и заливка эпизодов (§8). */
export function LineChart({
  points,
  unit,
  height = 220,
  thresholds = [],
  episodes = [],
}: {
  points: { ts: string; v: number; min?: number | null; max?: number | null }[];
  unit: string;
  height?: number;
  thresholds?: { low?: number | null; high?: number | null; label?: string }[];
  episodes?: { from: string; to: string }[];
}) {
  const [hover, setHover] = useState<number | null>(null);
  if (points.length < 2) {
    return <div className="chart-empty">Недостаточно точек для графика</div>;
  }
  const width = 900;
  const padding = { left: 46, right: 14, top: 14, bottom: 26 };
  const values = points.flatMap((p) => [p.v, p.min ?? p.v, p.max ?? p.v]);
  for (const t of thresholds) {
    if (t.low != null) values.push(t.low);
    if (t.high != null) values.push(t.high);
  }
  const minV = Math.min(...values);
  const maxV = Math.max(...values);
  const spanV = maxV - minV || 1;
  const x = (i: number) => padding.left + (i / (points.length - 1)) * (width - padding.left - padding.right);
  const y = (v: number) => padding.top + (1 - (v - minV) / spanV) * (height - padding.top - padding.bottom);
  const t0 = new Date(points[0].ts).getTime();
  const t1 = new Date(points[points.length - 1].ts).getTime();
  const xAt = (iso: string) => {
    if (t1 <= t0) return padding.left;
    const frac = Math.max(0, Math.min(1, (new Date(iso).getTime() - t0) / (t1 - t0)));
    return padding.left + frac * (width - padding.left - padding.right);
  };
  const path = points.map((p, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(p.v).toFixed(1)}`).join(" ");
  const band = points.some((p) => p.min != null)
    ? `M${points.map((p, i) => `${x(i).toFixed(1)},${y(p.max ?? p.v).toFixed(1)}`).join(" L")} L` +
      points
        .slice()
        .reverse()
        .map((p, ri) => {
          const i = points.length - 1 - ri;
          return `${x(i).toFixed(1)},${y(p.min ?? p.v).toFixed(1)}`;
        })
        .join(" L") +
      " Z"
    : null;
  const ts0 = new Date(points[0].ts);
  const ts1 = new Date(points[points.length - 1].ts);

  return (
    <svg
      className="chart"
      viewBox={`0 0 ${width} ${height}`}
      onMouseLeave={() => setHover(null)}
      onMouseMove={(event) => {
        const rect = (event.target as SVGElement).closest("svg")!.getBoundingClientRect();
        const rel = ((event.clientX - rect.left) / rect.width) * width;
        const index = Math.round(
          ((rel - padding.left) / (width - padding.left - padding.right)) * (points.length - 1),
        );
        setHover(Math.max(0, Math.min(points.length - 1, index)));
      }}
    >
      {[0, 0.25, 0.5, 0.75, 1].map((frac) => {
        const gy = padding.top + frac * (height - padding.top - padding.bottom);
        return (
          <g key={frac}>
            <line x1={padding.left} x2={width - padding.right} y1={gy} y2={gy} className="grid" />
            <text x={4} y={gy + 4} className="axis-label">
              {(maxV - frac * spanV).toFixed(1)}
            </text>
          </g>
        );
      })}
      {episodes.map((band, i) => (
        <rect
          key={`ep-${i}`}
          className="episode-band"
          x={xAt(band.from)}
          width={Math.max(3, xAt(band.to) - xAt(band.from))}
          y={padding.top}
          height={height - padding.top - padding.bottom}
        />
      ))}
      {band ? <path d={band} className="band" /> : null}
      {thresholds.map((t, i) => (
        <g key={`norm-${i}`}>
          {t.low != null ? (
            <>
              <line
                x1={padding.left}
                x2={width - padding.right}
                y1={y(t.low)}
                y2={y(t.low)}
                className="norm-line"
              />
              <text x={width - padding.right} y={y(t.low) - 3} textAnchor="end" className="norm-label">
                {t.label ? `${t.label} ≥ ${t.low}` : `норматив ${t.low}`}
              </text>
            </>
          ) : null}
          {t.high != null ? (
            <>
              <line
                x1={padding.left}
                x2={width - padding.right}
                y1={y(t.high)}
                y2={y(t.high)}
                className="norm-line"
              />
              <text x={width - padding.right} y={y(t.high) - 3} textAnchor="end" className="norm-label">
                {t.label ? `${t.label} ≤ ${t.high}` : `норматив ${t.high}`}
              </text>
            </>
          ) : null}
        </g>
      ))}
      <path d={path} className="line" />
      <text x={padding.left} y={height - 8} className="axis-label">
        {ts0.toLocaleString("ru-RU")}
      </text>
      <text x={width - padding.right} y={height - 8} textAnchor="end" className="axis-label">
        {ts1.toLocaleString("ru-RU")}
      </text>
      {hover !== null ? (
        <g>
          <line
            x1={x(hover)}
            x2={x(hover)}
            y1={padding.top}
            y2={height - padding.bottom}
            className="hover-line"
          />
          <circle cx={x(hover)} cy={y(points[hover].v)} r={4} className="hover-dot" />
          <text
            x={Math.min(x(hover) + 8, width - 150)}
            y={padding.top + 12}
            className="hover-text"
          >
            {new Date(points[hover].ts).toLocaleString("ru-RU")} · {points[hover].v.toFixed(2)} {unit}
          </text>
        </g>
      ) : null}
    </svg>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  const { user, org, memberships, logout, switchOrg } = useAuth();
  const navigate = useNavigate();
  const [orgMenu, setOrgMenu] = useState(false);
  // B7: журнал аудита и управление — только owner/operator.
  const canManage = org?.role === "owner" || org?.role === "operator";

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark">◈</span> ГидроМонитор
        </div>
        <nav>
          <NavLink to="/" end>Обзор</NavLink>
          <NavLink to="/stations">Станции</NavLink>
          <NavLink to="/reports">Отчёты</NavLink>
          <NavLink to="/team">Команда</NavLink>
          <NavLink to="/usage">План и потребление</NavLink>
          {canManage ? <NavLink to="/sandbox">Песочница</NavLink> : null}
          {canManage ? <NavLink to="/audit">Журнал аудита</NavLink> : null}
          <NavLink to="/settings">Настройки</NavLink>
          <NavLink to="/showcase">Витрина</NavLink>
          {user?.is_operator ? <NavLink to="/operator">Оператор платформы</NavLink> : null}
        </nav>
        <div className="sidebar-footer">
          <div className="muted">{user?.email}</div>
          <button
            className="btn-ghost"
            onClick={() => {
              void logout().then(() => navigate("/login"));
            }}
          >
            Выйти
          </button>
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <div className="org-switch" onClick={() => setOrgMenu(!orgMenu)}>
            <span className="org-name">{org?.org_name ?? "Без организации"}</span>
            <span className={`badge badge-${org?.tariff === "pro" ? "ok" : "muted"}`}>
              {org?.tariff === "pro" ? "PRO" : "FREE"}
            </span>
            {memberships.length > 1 ? <span className="muted">▾</span> : null}
            {orgMenu && memberships.length > 1 ? (
              <div className="org-menu">
                {memberships.map((item) => (
                  <div
                    key={item.org_id}
                    className={`org-menu-item ${item.org_id === org?.org_id ? "active" : ""}`}
                    onClick={(event) => {
                      event.stopPropagation();
                      setOrgMenu(false);
                      void switchOrg(item.org_id);
                    }}
                  >
                    <b>{item.org_name}</b>
                    <span className="muted"> · {item.role}</span>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
          <div className="muted">
            Роль: {org?.role ?? "—"} ·{" "}
            <Link to="/settings" className="link">
              профиль
            </Link>
          </div>
        </header>
        <main className="content">{children}</main>
      </div>
    </div>
  );
}
