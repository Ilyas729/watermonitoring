// Витрина (BASELINE §6/§12, ревизия 5): публичная демо-страница с образцовыми
// данными — без доступа к тенантам. Лендинг + таблица планов + ссылка на /docs.

import { Link } from "react-router-dom";

const PLANS: { resource: string; free: string; pro: string }[] = [
  { resource: "Станций (включая отключённые)", free: "3", pro: "20" },
  { resource: "Пользователей", free: "3", pro: "10" },
  { resource: "Отчётов в календарный месяц (МСК)", free: "5", pro: "без лимита" },
  { resource: "Сообщений в сутки (МСК)", free: "10 000", pro: "200 000" },
  { resource: "Хранение сырья", free: "30 суток", pro: "90 суток" },
];

const SAMPLE = [
  { label: "Станций в демо-профиле", value: "12", note: "4 организации, план Pro" },
  { label: "Параметров качества воды", value: "5", note: "pH, мутность, O₂, EC, температура" },
  { label: "Точек телеметрии", value: "≈ 326 000", note: "суточное окно демо-профиля" },
  { label: "Пороговых правил", value: "30", note: "питьевой профиль СанПиН 1.2.3685-21" },
];

export function ShowcasePage() {
  return (
    <div className="showcase">
      <div className="showcase-hero">
        <div className="brand">
          <span className="brand-mark">◈</span> ГидроМонитор
        </div>
        <h1>Мониторинг качества воды как сервис</h1>
        <p className="muted">
          Телеметрия станций, пороговые правила по нормативам СанПиН, события
          нарушений, отчёты PDF/XLSX — четыре микросервиса, один портал,
          изоляция данных организаций (RLS). Это витрина с образцовыми данными
          демо-профиля:Tenant-данные недоступны с этой страницы.
        </p>
        <div className="btn-row">
          <Link className="btn" to="/register">
            Создать организацию
          </Link>
          <a className="btn btn-ghost" href="/docs" target="_blank" rel="noreferrer">
            Документация API
          </a>
        </div>
      </div>

      <div className="grid-4">
        {SAMPLE.map((card) => (
          <div className="stat-card" key={card.label}>
            <div className="stat-label">{card.label}</div>
            <div className="stat-value">{card.value}</div>
            <div className="stat-note">{card.note}</div>
          </div>
        ))}
      </div>

      <h2>Планы</h2>
      <table className="table plan-table">
        <thead>
          <tr>
            <th>Ресурс</th>
            <th>Free</th>
            <th>Pro</th>
          </tr>
        </thead>
        <tbody>
          {PLANS.map((row) => (
            <tr key={row.resource}>
              <td>{row.resource}</td>
              <td>{row.free}</td>
              <td>{row.pro}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted">
        Планы различаются квотами и сроком хранения сырья; биллинг не входит в
        КП. Открытая документация API — на <a href="/docs" target="_blank" rel="noreferrer">/docs</a>.
      </p>
    </div>
  );
}
