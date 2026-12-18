# Диаграммы (22 рисунка, ГОСТ 7.32)

Подпись «Рисунок N – Название» — ПОД рисунком, по центру, сквозная
нумерация (как в принятом образце КП кафедры ИУ6). PNG — 300 dpi,
готовы к вставке в РПЗ; SVG — векторный рендер; .mmd — исходники.

## Состав и назначение

- **Рисунок 1** – Диаграмма вариантов использования: Варианты использования по ролям (§3): владелец/оператор/наблюдатель, оператор платформы, станции. Mermaid flowchart. — `fig01-use-cases.png`
- **Рисунок 2** – Контекстная схема: система и внешние акторы: Контекст: система и внешние акторы (пользователи, устройства, Prometheus/Grafana, бэкапы). — `fig02-context.png`
- **Рисунок 3** – Структурная схема: 4 сервиса, шлюз, PostgreSQL, портал: Структурная схема: 4 сервиса + шлюз nginx + PostgreSQL (5 схем) + SPA-портал; внутренние вызовы X-Internal-Token. — `fig03-structure.png`
- **Рисунок 4** – Схема БД: orgs + auth (миграции 0001–0002): Схема orgs + auth: организации, членства, приглашения, api_keys, аудит, platform_audit; sessions (refresh-семейства), keys (RS256/kid), email_tokens. — `fig04-db-orgs-auth.png`
- **Рисунок 5** – Схема БД: equipment (миграции 0001→0003→0005→0006): Схема equipment: станции (нормативный профиль, bulk-правила), параметры (физические диапазоны), device_keys (grace 72 ч); find_device_by_key. — `fig05-db-equipment.png`
- **Рисунок 6** – Схема БД: telemetry (миграции 0003→0005→0006→0007): Схема telemetry: points (quality, source device|sandbox), intake_batches (квота), нормативы, правила, события (снимки), rule_state, operator_stats. — `fig06-db-telemetry.png`
- **Рисунок 7** – Схема БД: reports (миграции 0004→0005): Схема reports: jobs (params_hash, идемпотентность), claim/finish (SKIP LOCKED), данные воркера по §10. — `fig07-db-reports.png`
- **Рисунок 8** – Последовательность аутентификации (RS256, kid, ротация, отзыв семейства): Sequence: login → JWT RS256/kid → JWKS-кэш; ротация refresh; повторное использование — отзыв семейства; switch-org. — `fig08-seq-auth.png`
- **Рисунок 9** – Последовательность приёма телеметрии (resolve → RLS → QC → квота → правила → событие): Sequence: приём /api/v1/ingest: 401 до резолва → resolve (кэш) → RLS → QC → квота (429+Retry-After) → upsert → правила в транзакции → событие. — `fig09-seq-intake.png`
- **Рисунок 10** – Состояния эпизода превышения (§8: duration, гистерезис, close_delay): stateDiagram: эпизод — накопление duration, открытие, закрытие с гистерезисом 5 % и close_delay; пропуск связи не норма; out_of_range/sandbox/backfill исключены. — `fig10-episode-states.png`
- **Рисунок 11** – Последовательность формирования отчёта (SKIP LOCKED → рендер → выдача): Sequence: отчёт — идемпотентная постановка, claim (SKIP LOCKED), сбор данных пер-станционно, рендер PDF/XLSX, файлы, org-проверка при скачивании. — `fig11-seq-report.png`
- **Рисунок 12** – Блок-схема: часовые бакеты и полнота (окно МСК, активное окно станции): Блок-схема: окно (правая граница исключена), кламп ретенции, формула бакета МСК, автоукрупнение, полнота по активному окну, вырожденный случай. — `fig12-buckets-completeness.png`
- **Рисунок 13** – Последовательность ротации device-ключа (grace 72 ч, отзыв): Sequence: ротация ключа — старый в grace 72 ч, новый active; истечение/отзыв → 401 через кэш ≤ 15 с; sweeper. — `fig13-seq-key-rotation.png`
- **Рисунок 14** – Поток org_id: JWT → SET LOCAL → политики RLS: Поток org_id: JWT → Principal → SET LOCAL → политики RLS → изоляция (чужие → 404) → автосброс на COMMIT. — `fig14-orgid-flow.png`
- **Рисунок 15** – Аудит: журнал организации против platform_audit: Аудит: четыре журнала схем (append-only, запись в той же транзакции) + platform_audit вне RLS; сводный журнал orgs с CSV. — `fig15-audit.png`
- **Рисунок 16** – Развёртывание: 6 контейнеров, порты, volumes, сети: Развёртывание: 6 контейнеров (профиль full), порты, volumes, сети; профили observability и dev; TLS edge. — `fig16-deployment.png`
- **Рисунок 17** – CI pipeline: линт, секрет-гард, тесты, сборка, smoke: CI: линт + секрет-гард → матрица 5 наборов (148 тестов) → сборка → compose-smoke → restore-smoke. — `fig17-ci-pipeline.png`
- **Рисунок 18** – Ретенция: пакетный DELETE по горизонту плана (§6/§14): Ретенция: цикл раз в час, горизонт по плану каждой организации, пакетный DELETE по 20 000 строк, RLS в джобе; DROP-страховка 90 сут. — `fig18-retention.png`
- **Рисунок 19** – bench-throughput: График данных (matplotlib): пропускная способность приёма, free против pro; источник — docs/results/stage3_benchmark.json (B13b/B14). — `fig19-bench-throughput.png`
- **Рисунок 20** – bench-latency: График данных (matplotlib): задержка приёма p50/p95/p99; источник — B13b ревизии 5. — `fig20-bench-latency.png`
- **Рисунок 21** – screenshot-dashboard: Скриншот живого портала: дашборд с открытым событием (дефицит O₂ на «Москва-2», §5). — `fig21-screenshot-dashboard.png`
- **Рисунок 22** – screenshot-station: Скриншот живого портала: карточка «Яуза-1» — пунктир норматива pH 6–9 и заливка эпизода (§11). — `fig22-screenshot-station.png`

## Рендеринг (воспроизведение)

```bash
python scripts/make_diagrams.py   # mermaid (mmdc) + matplotlib + подписи
```

По одному рисунку: `mmdc -i src/figNN.mmd -o figNN.svg -b white -w 1300 -s 2`.

## Отступления от формата .mmd (§22 п. 33)

- Рисунки **19–20** — графики данных (бенчмарк ревизии 5):
  Mermaid не предназначен для графиков данных — рендер matplotlib
  (PNG 300 dpi + SVG), источник данных docs/results/stage3_benchmark.json;
  код — функции fig19_20() в scripts/make_diagrams.py.
- Рисунки **21–22** — скриншоты живого портала (docs/demo-screens):
  .mmd не применяется по определению; подпись добавлена тем же ГОСТ-блоком.

## Привязка к разделам РПЗ

| Рисунок | Раздел РПЗ |
|---|---|
| 1 | 1. Анализ |
| 2 | 1. Анализ |
| 3 | 2. Архитектура и реализация |
| 4 | 2. Архитектура и реализация |
| 5 | 2. Архитектура и реализация |
| 6 | 2. Архитектура и реализация |
| 7 | 2. Архитектура и реализация |
| 8 | 2. Архитектура и реализация |
| 9 | 2. Архитектура и реализация |
| 10 | 2. Архитектура и реализация |
| 11 | 2. Архитектура и реализация |
| 12 | 2. Архитектура и реализация |
| 13 | 2. Архитектура и реализация |
| 14 | 2. Архитектура и реализация |
| 15 | 2. Архитектура и реализация |
| 16 | 3. Тестирование и развёртывание |
| 17 | 3. Тестирование и развёртывание |
| 18 | 3. Тестирование и развёртывание |
| 19 | 3. Тестирование и развёртывание |
| 20 | 3. Тестирование и развёртывание |
| 21 | 3. Тестирование и развёртывание |
| 22 | 3. Тестирование и развёртывание |

Разделы РПЗ (§17): **1. Анализ** · **2. Архитектура и реализация** ·
**3. Тестирование и развёртывание**.

## Матрица RBAC «процесс → роль → доступ → контекст» (ТАБЛИЦЕЙ, не диаграммой)


| Процесс | Роль БД | Доступ | Контекст RLS |
|---|---|---|---|
| API orgs: регистрация, план, usage, сводный аудит | orgs_app | orgs.* + auth.* | SET LOCAL |
| Логин/refresh/switch-org/JWKS/билеты SSE | orgs_app | auth.sessions/keys/email_tokens | платформенный слой |
| Резолв ключа приёма | equipment_app | equipment.find_device_by_key (definer) | без контекста |
| API equipment: станции, ключи, квоты станций | equipment_app | equipment.stations/parameters/device_keys | SET LOCAL |
| Приём telemetry — синхронная транзакция: points + intake_batches + оценка правил §8 | telemetry_app | INSERT/SELECT telemetry.points, intake_batches | SET LOCAL из резолва |
| Чтение рядов/полноты/QC (JWT или X-Api-Key) | telemetry_app | telemetry.points | SET LOCAL |
| Квоты/usage/аудит телеметрии; GET /internal/corrections | telemetry_app | telemetry.intake_batches, audit_log | SET LOCAL |
| API reports: создание, список, скачивание | reports_app | reports.jobs (строгий RLS) | SET LOCAL |
| Воркер отчётов — очередь | reports_worker | reports.jobs (пермиссивная) + claim/finish (definer) | без контекста |
| Джоб ретенции (батчевый DELETE по плану) | telemetry_app | telemetry.points (DELETE) | SET LOCAL по итерации организаций |
| Бэкап/восстановление, миграции, бенчмарк | platform_owner | все схемы (владелец) | без RLS |
| Панель оператора платформы | telemetry_app | telemetry.operator_stats (definer; проверка is_operator ДО вызова) | без RLS |

Источник норм: BASELINE §3. Матрица не дублируется рисунком —
по требованию это таблица.
