# MANIFEST — ревизия 5: полная поставка «как задумывали» (полный срез)

**Версия:** rev5 от 19.12.2026 — **полный срез репозитория** (не патч).
Ставится начисто (или поверх любой прошлой ревизии: миграция 0007
добавляет столбец, существующие данные не трогаются).

**Протестировано в песочнице (scram-кластер, 2 vCPU):** 148 тестов зелёные
на свежем .env без ручных ALTER ROLE (common 27, orgs 51, equipment 18,
telemetry 39, reports 13); ruff чист; портал tsc -b && vite build без
warnings; полный путь на чистой БД (init-env → bootstrap → migrate → seed);
backup → restore → сверка целостности OK (326 307 = 326 307 точек);
local_smoke по живым сервисам OK (PDF-магия проверена); секрет-гард OK;
свежий бенчмарк (2245,6 точек/с, p50/p95/p99 201/329/394 мс, free до
стены 429); 22 диаграммы ГОСТ 7.32; 12 скриншотов демо. Docker в песочнице
недоступен: compose-smoke/restore-smoke выверены статически (bash -n +
разбор), runtime-прогон сделает CI при пуше.

## Инвентарь экранов портала (§12 → файл → статус)

| Экран BASELINE §12 | Файл портала | Статус |
|---|---|---|
| Вход / регистрация | pages/AuthPages.tsx | реализован |
| Присоединение по приглашению | pages/AuthPages.tsx (InvitePage) | реализован |
| Дашборд (статусы, полнота, открытые события) | pages/Dashboard.tsx | реализован (§5, 4-й компонент) |
| Реестр станций + мастер 4 шага | pages/Stations.tsx | реализован (профиль предзаполняет пороги) |
| Карточка станции (графики, события, правила, коррекция, ключи, полнота, пропуски, QC) | pages/StationDetail.tsx | реализован; ревизия 5: пунктир норматива + эпизоды на графиках, колонка «Вне диапазона (QC)» |
| Ключи станции (ротация grace 72 ч) | StationDetail.tsx (Ключи устройства) | реализован |
| Отчёты (4 PDF + XLSX) | pages/Reports.tsx | реализован; ревизия 5: флаг «включить данные песочницы» |
| Пользователи и приглашения | pages/Team.tsx | реализован |
| Настройки (API-ключи) | pages/Settings.tsx | реализован |
| План и потребление (баннер 80 %, смена плана) | pages/Usage.tsx | реализован |
| Журнал аудита (фильтры, CSV) | pages/Audit.tsx | реализован |
| Панель оператора платформы | pages/Operator.tsx | реализован (read-only, §22 п. 32) |
| Переключатель организаций | components/Layout.tsx | реализован; SSE переподключается (§7) |
| Песочница (§6/§12) | pages/Sandbox.tsx + components/SandboxTester.tsx + шаг мастера | реализован (ревизия 5; source=sandbox, §19.7) |
| Витрина (§6/§12) | pages/Showcase.tsx, /showcase | реализован (ревизия 5; публичная, /docs) |

## Перечень изменений (журнал BASELINE §22 пп. 31–33)

1. **A1** — блокер «четыре падающих теста» закрыт: единый источник истины
   tests/conftest.py (URL/пароли после load_env; литералы в тестах удалены);
   ADMIN_URL из PYTEST_ADMIN_URL/DATABASE_ADMIN_URL, заглушка не
   подставляется; регрессия семи ролей после прогона (SELECT 1); init-env
   на копии в tmp_path с finally-восстановлением; backup.py:
   str(make_url)=«***» → исходная строка окружения; _bin(): PG_BIN_DIR →
   PATH → бандл pgserver. Диагноз подтверждён на scram: было 4 failed +
   125 errors (каскад от перезаписи паролей), стало 148 зелёных.
2. **A2** — секрет-гард tools/smoke/secrets_guard.py (CI-шаг): PEM/.env/
   литералы вне allowlist; .gitignore: .env.*, !.env.example, secrets/,
   artifacts/, *.tsbuildinfo; CI-матрица расширена набором common.
3. **A3** — manage.py migrate: диапазон из alembic head (хардкод
   «0001..0005» врал на 0006); Vite: смешанный импорт api.ts устранён
   (hooks.ts, AuthPages.tsx), сборка без warnings; station_token в
   types.ts отсутствует (проверено grep).
4. **B2 (песочница §6/§12)** — миграция 0007 points.source; публичный
   POST /api/v1/ingest: канал по заголовкам (ключ → device 201/200;
   ключ+Bearer оператора org станции → sandbox), битый токен 401 до
   записи, чужая org 403, viewer 403, пустой ключ 401 до резолва, квота
   429 с Retry-After; песочница не перезаписывает устройство (DO NOTHING)
   и не участвует в агрегатах/порогах (§19.7); include_sandbox во всех
   internal-выборках и листах XLSX (флаг в форме отчёта); тесты 36–38.
5. **B3 (витрина)** — /showcase публичная (лендинг, планы, /docs);
   шлюз: /docs + /openapi.json; внутренние роутеры include_in_schema=False;
   закрыт скрытый разрыв маршрутизации /api/v1/data (нормативы не
   доходили до браузера — профиль мастера был пуст).
6. **B4 (XLSX-статус §11)** — GET /internal/corrections (audit value.correct)
   → столбец «Статус»: исправлено / зафиксировано без правки; листы
   «Часовые агрегаты» / «Превышения» / «Полнота»+QC; тесты reports 13.
7. **B5** — retention-тест 39 (бакетный DELETE по горизонтам планов,
   2 удалённых строк ровно по сценариям Free/Pro); покрытие квот/
   идемпотентности/SSE-изоляции/404-403 — существующими тестами;
   Prometheus: /metrics всех сервисов живьём (local_smoke), конфиги
   Prometheus/Grafana статически; TLS — статически (Docker недоступен).
8. **B6** — README к факту (148, /api/v1/ingest, экраны, ограничения);
   .env.example (+PLATFORM_DB_NAME/PG_BIN_DIR/PLATFORM_BENCH_DB);
   docs/go_integration.md удалён (Go не применяется — примечание в README);
   BASELINE v4.4 (§4, §10, §12, §16, §22 пп. 31–33).
9. **C-трек** — docs/FACTS.md (проверенные цифры), docs/results/protocol.md
   (свежий бенчмарк: B13b с правилами в транзакции, B14 free-стена; три
   спящих бага bench.py исправлены: FK-видимость, conn.commit(), метки B14),
   docs/DEMO.md + docs/demo-screens/ (12 скриншотов), docs/diagrams/
   (22 рисунка ГОСТ 7.32, .mmd+SVG+PNG 300 dpi, RBAC таблицей).
   Портал: карточка станции — пунктир норматива и заливка эпизодов на
   графиках, колонка «Вне диапазона (QC)», GET /api/v1/telemetry/stations/{id}/qc.

## Таблица файлов ревизии 5 (ключевые; полный срез — весь архив)

| Путь | Действие | Зачем |
|---|---|---|
| migrations/versions/0007_sandbox_source.py | A | points.source device|sandbox |
| services/telemetry/intake.py | A | общее ядро приёма (каналы, квота, правила) |
| services/telemetry/routers/ingest.py | A | публичный /api/v1/ingest + канал песочницы |
| services/telemetry/routers/internal.py | M | тонкая обёртка; include_sandbox; /internal/corrections |
| services/telemetry/routers/public.py | M | фильтр source в дашборде/SSE; /qc |
| services/telemetry/queries.py | M | include_sandbox во всех выборках |
| services/reports/* (schemas, data_client, worker, xlsx.py) | M | флаг песочницы + столбец «Статус» |
| tests/conftest.py | M | единый источник URL; регрессия 7 ролей |
| tests/common/{connections,quickstart}.py | M | литеральные пароли удалены |
| tests/telemetry/test_telemetry.py | M | +test_36..39 (песочница, ретенция) |
| tests/reports/test_reports.py | M | +test_13 (флаг), «Статус» в test_6 |
| tools/smoke/secrets_guard.py | A | CI-шаг секрет-гарда |
| tools/bench.py | M | правила в B13b, B14 free-стена, p50/p99; 3 бага |
| tools/backup.py | M | str(make_url)→***; pgserver-фолбэк бинарников |
| manage.py | M | диапазон миграций из alembic head |
| .github/workflows/ci.yml | M | secrets-guard + матрица common |
| .gitignore / .env.example | M | секреты/артефакты; переменные |
| deploy/gateway/nginx.conf | M | /api/v1/ingest, /api/v1/data, /docs |
| portal/vite.config.ts | M | прокси ingest/data/docs |
| portal/src/* (api, hooks, Layout, App, types, styles) | M | песочница/витрина/QC/графики/SSE-switch |
| portal/src/pages/{Sandbox,Showcase}.tsx, components/SandboxTester.tsx | A | экраны B2/B3 |
| portal/src/pages/{Stations,StationDetail,Reports,AuthPages}.tsx | M | мастер-песочница, нормативы+QC+эпизоды, флаг XLSX |
| docs/{BASELINE,FACTS,DEMO}.md, docs/results/protocol.md | M/A | документация к факту |
| docs/diagrams/ + docs/demo-screens/ | A | 22 рисунка + 12 скриншотов |
| README.md | M | к факту; go_integration.md удалён |
| MANIFEST.md | M | этот файл |

## Шаги после распаковки (начисто)

```bash
python -m venv .venv && . .venv/bin/activate    # Windows: py -3.12 -m venv .venv
pip install -r requirements.txt && pip install -e . --no-deps
python manage.py init-env      # впишите пароль postgres в DATABASE_ADMIN_URL
python manage.py bootstrap
python manage.py migrate       # 0001..0007, диапазон печатается из alembic
python manage.py seed          # 12 станций, правила, события
python manage.py test          # 148 зелёных (без ручных ALTER ROLE)
python manage.py dev           # 8000–8003
cd portal && npm install && npm run dev   # 5173
# демо за 5–7 минут: docs/DEMO.md
# бенчмарк: python manage.py bench --seed && python manage.py bench --run
```

## Выполняет пользователь (в песочнице без Docker не проверялось)

- CI-прогон при пуше (runtime compose-smoke/restore-smoke);
- контейнерные профили: `docker compose up -d`, `--profile observability`
  (Prometheus/Grafana), `--profile dev` (Mailpit), `--profile edge` (TLS
  8443) — конфигурации выверены статически.
