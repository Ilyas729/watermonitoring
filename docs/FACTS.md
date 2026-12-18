# FACTS — проверенные цифры поставки (ревизия 5, 19.12.2026)

Все числа получены с живого стенда (см. «Как проверено»); расхождения с
фактом — ошибка этого файла. Источник норм: `docs/BASELINE.md` v4.4.

## 1. Тесты — 148, все зелёные

Прогон: `python manage.py test` (pytest, scram-аутентификация кластера,
.env со случайными паролями init-env; без ручных ALTER ROLE).

| Набор | Тестов | Что покрывает |
|---|---|---|
| common | 27 | бюджеты соединений, роли/гранты SQL, быстрый старт (init-env/seed/backup), контракты request_id, парсер времени |
| orgs | 51 | регистрация, приглашения, матрица ролей, refresh-семейства, JWKS, квоты 409/429, RLS-изоляция двух организаций |
| equipment | 18 | станции, ключи (ротация/grace/отзыв), bulk-правила §10.3, retry, закрытие событий при отключении |
| telemetry | 39 | приём (идемпотентность, QC, 429), ряды/полнота/пропуски, МСК-границы, SSE, правила/события/коррекция, нормативы, песочница (test_36–38), ретенция (test_39), матрица X-Station-Token (test_32–35) |
| reports | 13 | идемпотентность создания, квоты Free 5/мес, PDF/XLSX-рендер, чужой id → 404, столбец «Статус», флаг include_sandbox |

CI: матрица из этих 5 наборов + lint (ruff, чисто) + secrets-guard (чисто).

## 2. Миграции — 7 (единая цепочка, alembic head = 0007)

| Ревизия | Содержание |
|---|---|
| 0001 | схемы orgs, equipment; роли и гранты |
| 0002 | auth: sessions (семейства), keys (RS256), email_tokens |
| 0003 | telemetry: points, intake_batches, RLS, operator_stats |
| 0004 | reports: jobs, claim/finish |
| 0005 | ключи устройств (device_keys, grace 72 ч), перенос таблиц в equipment, platform_app без грантов |
| 0006 | доменное ядро §8/§9: нормативы (питьевой профиль), правила, события, rule_state; профиль на станции |
| 0007 | points.source device|sandbox (§6/§19.7) |

`python manage.py migrate` печатает фактический диапазон из alembic head.

## 3. Эндпойнты — по декораторам маршрутов в исходниках

| Сервис | Публичные /api/v1 | Внутренние /internal |
|---|---|---|
| orgs | 26 (auth, организации, приглашения, члены, api-ключи, аудит+CSV, usage, план, switch-org, JWKS, билеты SSE) | 2 (+/internal/orgs/{id} бриф) |
| equipment | 9 (станции, ключи, retry правил) | 5 (keys/resolve, станции, usage, аудит) |
| telemetry | 19 (ingest, ряды, полнота, пропуски, QC, нормативы, правила CRUD, события, квитирование, закрытие, коррекция, сводка, активность, SSE, панель оператора) | 12 (series, gaps, completeness, qc-counters, corrections, events, rules, data, usage, audit, rules/bulk, close-station) |
| reports | 4 (создание, список, статус, скачивание) | 2 (аудит, usage) |

Метод: regex `@router.(get|post|patch|delete)\("…"\)` по
`services/*/routers/*.py`; служебные `/health`, `/ready`, `/metrics` — по 3
на каждый из 4 сервисов (не считаются в таблице). Полная машина маршрутов —
OpenAPI `/docs` (внутренние роутеры скрыты: include_in_schema=False).

## 4. Пять схем, 24 таблицы (+ alembic_version)

| Схема | Таблиц | Таблицы |
|---|---|---|
| orgs | 7 | organizations, users, memberships, invites, api_keys, audit_log, platform_audit |
| auth | 3 | sessions, keys, email_tokens |
| equipment | 4 | stations, parameters, device_keys, audit_log |
| telemetry | 8 | points, intake_batches, normative_profiles, normative_values, threshold_rules, threshold_events, rule_state, audit_log |
| reports | 2 | jobs, audit_log |

Проверено запросом information_schema к живой БД `platform`.

## 5. Роль БД — 7

platform_owner (владелец: миграции, бэкап, бенчмарк) · platform_app (без
грантов на схемы) · orgs_app · equipment_app · telemetry_app · reports_app
(гранты только на свою схему, строгий RLS) · reports_worker (только очередь
отчётов). Матрица «процесс → роль → доступ → контекст» — таблицей в
`docs/diagrams/README.md` (BASELINE §3).

## 6. Объём кода (строки, wc -l)

| Компонент | Строк | Файлов |
|---|---|---|
| services/ (python) | 7 756 | 30 |
| common/ | 889 | 10 |
| migrations/versions | 1 471 | 7 |
| tools/ (bootstrap, seed, bench, backup, smoke ×3, secrets_guard) | 1 806 | 9 |
| tests/ | 4 032 | 9 |
| portal/src (ts/tsx/css) | 4 256 | 20 |
| deploy/ (compose, шлюз ×2, initdb, prometheus, grafana) | 457 | 8 |
| manage.py + alembic.ini + pyproject + Dockerfile | 399 | 4 |

Портал: 20 файлов React/TS (12 маршрутов + компоненты); 22 диаграммы —
18 Mermaid (.mmd + SVG + PNG 300 dpi), 2 matplotlib, 2 скриншота.

## 7. Журнал §22 — 14 записей (пп. 20–33)

20–25 ВАРИАНТ 2+ (роли, единая БД) · 26 XLSX к §11 · 27 парсинг офсета ·
28 доменное ядро §8/§9 · 29 §16/§17 к синхронному приёму · 30 CI/Smoke
(матрица X-Station-Token) · 31 блокеры A1–A3 · 32 песочница/витрина/XLSX-статус ·
33 документация к факту. Полные тексты — BASELINE.md, раздел 22.

## 8. Бенчмарк (свежий, ревизия 5) — docs/results/

PostgreSQL 16 (pgserver 16.2; CI/compose — postgres:16.16), 2 vCPU / 4 ГБ.
8 018 400 точек (Pro 20×5×30 сут×34,56 с + Free 3×2×2×60 с), рост B3 +45 %.
Приём (1000 станций, 3 правила/станцию в транзакции): **2245,6 точек/с**;
задержка **p50 201 / p95 329 / p99 394 мс**; ошибки 0. Free до квотной
стены: 9 900 точек за 0,93 с → 429 с Retry-After (лимит 10 000/сутки).
RLS-накладные: +13,1 %. B3: p95 16 → 10,7 мс при +45 % строк — деградации
нет. Протокол: docs/results/protocol.md.

## Как проверено

- тесты: `python manage.py test` на scram-кластере (pgserver), свежий .env;
- миграции/таблицы/роли: information_schema + pg_roles живой БД;
- эндпойнты: подсчёт по исходникам (метод в §3), OpenAPI на /docs;
- объём: `wc -l` по дереву (дата: 19.12.2026, ревизия 5);
- бенчмарк: `python manage.py bench --seed && --run`, данные
  docs/results/stage3_benchmark.json;
- smoke: local_smoke по живым сервисам (SMOKE: OK), compose/restore-smoke
  выверены статически (bash -n; Docker в песочнице недоступен), PDF-магия
  проверена local_smoke;
- диаграммы: docs/diagrams/ (22 PNG, 300 dpi, ГОСТ 7.32).
