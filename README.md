# ГидроМонитор

Мультиарендная платформа приёма, хранения и анализа телеметрии станций
экологического мониторинга водных объектов. **Ровно 4 сервиса по ТЗ п.1**
(orgs, equipment, telemetry, reports) + nginx-шлюз + SPA-портал на React;
**одна база PostgreSQL 16** с пятью схемами и изоляцией арендаторов на уровне
строк (**RLS**). Без TimescaleDB и внешних брокеров — осознанно
(см. `docs/BASELINE.md`, журнал §22).

Полная зафиксированная архитектура: [`docs/BASELINE.md`](docs/BASELINE.md)
(журнал §22: пп. 20–25 — ВАРИАНТ 2+, пп. 28–29 — доменное ядро §8/§9,
п. 30 — CI/Smoke, п. 31 — ревизия 5: A1/A2/A3-блокеры, песочница и витрина).
Факты о поставке (тесты, миграции, эндпойнты, роли, объём кода):
[`docs/FACTS.md`](docs/FACTS.md).
Бюджет соединений и роли БД: [`docs/CONNECTIONS.md`](docs/CONNECTIONS.md).
Отчёт этапа 3 и бенчмарки: [`docs/stage3_report.md`](docs/stage3_report.md),
[`docs/results/protocol.md`](docs/results/protocol.md).
Сценарий демонстрации: [`docs/DEMO.md`](docs/DEMO.md); диаграммы — [`docs/diagrams/`](docs/diagrams/).

## Состав сервисов

| Сервис | Порт | Схема БД | Роль БД | Отвечает за |
|---|---|---|---|---|
| orgs | 8000 | orgs + auth | orgs_app | идентичность: аккаунты, организации, приглашения, сессии (refresh-семейства), JWT/JWKS, план и квоты, сводный аудит |
| equipment | 8001 | equipment | equipment_app | станции, параметры (физ. диапазоны), ключи устройств (ротация с grace 72 ч), bulk-правила мастера |
| telemetry | 8002 | telemetry | telemetry_app | приём, **пороговые правила и события (§8)**, нормативные профили (§9), коррекция значений, ряды/пропуски/полнота/QC, SSE, ретенция |
| reports | 8003 | reports | reports_app + reports_worker | задания отчётов (4 PDF-шаблона + XLSX), воркер очереди |

## Требования

| Компонент | Версия | Примечание |
|---|---|---|
| Python | 3.12+ | `python --version` |
| PostgreSQL | **16.x** (проверено на 16.16) | EDB-сборка для Windows; TimescaleDB **не нужен** |
| Node.js | 20+ | только для портала (dev-сборка) |
| git | любой | |

Установка PostgreSQL 16 (Windows): стандартный установщик EDB → запомните
пароль пользователя `postgres` → компонент *Command Line Tools* нужен для
`pg_dump` (бэкапы). Расширения и `shared_preload_libraries` **не требуются**.

## Быстрый старт (локально, без Docker)

Windows (PowerShell):

```powershell
git clone <репозиторий> ; cd telemetry-platform
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install -e . --no-deps
python manage.py init-env      # 1. .env + генерация секретов и паролей ролей
#   → при необходимости поправьте пароль postgres в DATABASE_ADMIN_URL
python manage.py bootstrap     # 2. БД platform + роли сервисов (orgs_app, ...)
python manage.py migrate       # 3. миграции 0001..0007 (единая цепочка,
#   диапазон печатается из alembic head — без хардкода)
python manage.py seed          # 4. демо-данные (1 Pro + 3 Free, 12 станций,
#   правила из питьевого профиля, демо-события превышений)
python manage.py dev           # 5. сервисы: 8000..8003
```

Linux/macOS — то же самое (`python3 -m venv .venv; source .venv/bin/activate`).

Портал (второй терминал):

```bash
cd portal
npm install
npm run dev       # http://localhost:5173 (прокси на 8000-8003, nginx не нужен)
```

**Демо-вход:** `demo@gidro.ru / Demo1234` (владелец Pro-организации),
`operator@gidro.ru / Demo1234` (оператор платформы — панель `/operator`,
без членства в организациях).

### Экраны портала

Вход · Регистрация · Обзор (**открытые события**, §5) · Станции (мастер с
профилем нормативов и порогами; в финальном шаге — **песочница приёма**:
код ответа и метка источника) · Карточка станции (графики, SSE-поток,
**пороговые правила**, **события с квитированием/закрытием**,
**коррекция значений**, полнота, **ключи устройства**) · Отчёты · Команда ·
**План и потребление** (квоты, баннер 80 %, смена плана; в форме XLSX — флаг
«включить данные песочницы») · **Песочница** (§6: тестовый приём с источником
sandbox, ключ только в памяти вкладки) · **Журнал аудита** (фильтры, CSV) ·
Настройки (API-ключи внешних систем) · Панель оператора платформы.
Публичная **Витрина** — `/showcase` (лендинг, планы, `/docs`), без доступа к
тенантам. Плюс служебные: приглашение, подтверждение e-mail, сброс пароля.

Почта без Mailpit: `EMAIL_TRANSPORT=dir` (по умолчанию) — письма
сохраняются файлами `.eml` в `var/outbox/`, ссылка подтверждения копируется
из файла. `console` — печать в лог, `smtp` — Mailpit (профиль compose dev).

## Команды manage.py

| Команда | Назначение |
|---|---|
| `init-env` | создать `.env` (генерирует INTERNAL_TOKEN и пароли всех ролей, синхронизирует их в URL) |
| `bootstrap` | создать БД `platform` и роли (platform_owner, платформенная, 5 прикладных) — идемпотентно |
| `migrate` | применить миграции Alembic (единая цепочка, диапазон из alembic head) |
| `seed` | демо-данные: 1 Pro + 3 Free организации, станции, ключи устройств, телеметрия за 7 суток, правила и события (питьевой профиль) |
| `dev` | поднять 4 сервиса (порты 8000–8003) |
| `test` | тесты pytest (148, включая матрицу ролей через HTTP и SQL-проверку RLS) |
| `bench --seed / --run` | бенчмарки (отдельная БД `platform_bench`; протокол — в `docs/results/`) |
| `backup` / `restore --path` | резервная копия / восстановление (pg_dump -Fc; restore сам пересоздаёт роли) |

## Отправка данных со станции

Ключ устройства печатается при создании станции (портал → Станции → +
Станция) один раз; ротация — карточка станции, раздел «Ключи устройства»
(прежний ключ работает ещё 72 часа — grace-окно). Публичный приём —
`POST /api/v1/ingest` (BASELINE §8; в dev — через vite-прокси, в compose —
через шлюз):

```bash
curl -X POST http://127.0.0.1:8002/api/v1/ingest \
  -H "X-Station-Token: st_..." \
  -H "Content-Type: application/json" \
  -d '{"points":[{"ts":"2026-12-19T10:00:00Z","values":{"temp":12.4,"ph":7.2}}]}'
```

Каналы (§6, источник определяется заголовками):

- только `X-Station-Token` — **device** (станции, имитатор): 201 при новых
  точках (расход квоты), 200 на идемпотентный дубликат (квоту не расходует);
- `X-Station-Token` + `Authorization: Bearer` оператора организации станции —
  **sandbox** (песочница портала): точки помечаются `source='sandbox'`,
  исключены из агрегатов и порогов (инвариант §19.7) и НЕ перезаписывают
  данные устройства. Битый токен — 401, чужая организация — 403,
  viewer — 403, отключённая станция — 409, исчерпана квота — 429 с Retry-After.

Внутренний `POST /internal/data` (порт 8002, для CI/smoke) остаётся каналом
устройства. Значения вне ФИЗИЧЕСКОГО диапазона датчика сохраняются с
качеством `s` (out_of_range): исключаются из агрегатов и порогов, учитываются
в QC-счётчиках (§8). Превышение норматива внутри диапазона — валидное
значение и даёт событие-эпизод (открывается при непрерывном превышении
≥ duration_sec, закрывается возвратом в норму с гистерезисом; пропуск связи —
не норма). Чужой ключ/станция — 401/404.

## Правила, события и нормативы (§8/§9)

- **Профили нормативов** — справочник в telemetry (миграция 0006), публичный
  `GET /api/v1/data/normatives`. Питьевой профиль: pH 6–9 и мутность
  ≤ 2,6 ЕМФ — СанПиН 1.2.3685-21; O₂ ≥ 6,0 мг/дм³, EC и расход — экспертные
  пороги с пометкой «не норматив».
- **Мастер станции** предзаполняет пороги выбранного профиля с правкой и
  передаёт их в telemetry контрактом `POST /internal/data/rules/bulk`
  (идемпотентный replace; при отказе — флаг «правила не применены» и кнопка
  повтора на карточке станции).
- **CRUD правил** — `GET/POST/PATCH/DELETE
  /api/v1/telemetry/stations/{id}/rules[/{rule_id}]`, роль operator и выше;
  эпизоды: duration_sec / гистерезис 5 % / close_delay_sec, для `between` —
  оба края экстремума; состояние правила (`rule_state`) переживает границу
  пачки и рестарт процесса приёма.
- **События** — `GET /api/v1/telemetry/stations/{id}/events`, открытые по
  организации — `GET /api/v1/telemetry/events/open` (дашборд, §5);
  квитирование и закрытие с причиной — operator+ (§19.5). При отключении
  станции открытые события закрываются с причиной автоматически.
- **Коррекция значения** — `POST /api/v1/telemetry/points/correct` по
  естественному ключу (station_id, ts, param_code): меняет value и/или
  качество, причина обязательна, аудит в той же транзакции; события не
  переоцениваются (§19.10).
- **Отчёты**: XLSX «Превышения» — из событий по нормативам, out_of_range — в
  QC-колонке листа «Полнота»; «Часовые агрегаты» — со столбцом «Статус»
  («исправлено» / «зафиксировано без правки» — по журналу коррекций §8,
  ревизия 5); в форме XLSX — флаг «включить данные песочницы» (§6);
  на графиках PDF — линия норматива пунктиром и заливка эпизодов (§11).

## WeasyPrint (PDF-отчёты) на Windows

Воркер отчётов рендерит PDF через WeasyPrint. На Windows нужны GTK-библиотеки:

1. `pip install weasyprint` (уже в requirements.txt);
2. установите GTK3-runtime: [github.com/tschoonj/GTK-for-Windows-Runtime-Environment](https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment) → перезапустите терминал;
3. проверка: `python -c "import weasyprint; print('OK')"`.

**PDF-рендер дополнительно проверяется в CI** (compose-smoke скачивает отчёт
и проверяет магию `%PDF`). Если GTK недоступен, отчёт автоматически сохраняется
как самодостаточный HTML (задание получает пометку NOTE) — демо не ломается.

## Профили запуска в Docker

```bash
cd deploy
docker compose up -d                                   # базовый профиль: 6 контейнеров
docker compose --profile dev up -d                    # + Mailpit: http://localhost:8025
docker compose --profile observability up -d          # + Prometheus :9090, Grafana :3000
bash ../deploy/tls/gen-cert.sh
docker compose --profile edge up -d                   # + TLS-шлюз :8443 (демо-сертификат)
```

Перед `up` выполните миграции: `docker compose run --rm orgs python manage.py migrate`.
Почта в dev-профиле: установите `EMAIL_TRANSPORT=smtp` (Mailpit на `mailpit:1025`).

## CI

> ``.github/workflows/ci.yml``: lint (ruff) и **секрет-гард** (падает при
литералах паролей/PEM/`.env` в отслеживаемых файлах — ревизия 5) →
матрица тестов 5 наборов (common/orgs/equipment/telemetry/reports; каждый
поднимает все 4 сервиса на реальных портах против `postgres:16.16`) →
сборка образов → **compose-smoke** (6 контейнеров, сквозной сценарий
регистрация → логин → станция → приём → ряд → отчёт → скачивание,
артефакты: логи) → **restore-smoke** (бэкап → drop → restore → контроль строк).

## Конфигурация (`.env`)

Переменные — с комментариями в [`.env.example`](.env.example). Ключевые:
`DATABASE_ADMIN_URL` (только bootstrap), подключения сервисов
(`ORGS_DATABASE_URL` и т.п. — роль своего сервиса), `MIGRATE_DATABASE_URL`
(владелец), `INTERNAL_TOKEN` (секрет сервис→сервис), адреса внутренних
вызовов (`*_INTERNAL_URL`), `EMAIL_TRANSPORT=dir|console|smtp`,
`REPORTS_WORKER_ENABLED`, `TELEMETRY_RETENTION_ENABLED`.

## Структура репозитория

```
common/       общая библиотека (RLS, JWT, бюджеты соединений, request_id,
              контракты внутренних API, планы/квоты, почта)
services/     orgs (идентичность), equipment, telemetry, reports
migrations/   единая цепочка Alembic: 0001_orgs → 0006_domain_core
portal/       React/TS/Vite, SVG-графики, polling+SSE
deploy/       compose (профили dev/observability/edge), шлюз, Prometheus/Grafana, TLS
tools/        bootstrap, seed_demo, bench, backup, smoke
docs/         BASELINE.md, CONNECTIONS.md, stage3_report.md, results/
tests/        common, orgs (+аутентификация, матрица ролей), equipment, telemetry, reports
.github/      CI: lint → тесты → сборка → compose-smoke → restore-smoke
```

## Тесты

```bash
python manage.py test          # все 148
python -m pytest tests/telemetry -q   # только telemetry (39)
python tools/smoke/secrets_guard.py   # секрет-гард: 0 — чисто (CI-шаг)
```

Тесты поднимают все четыре сервиса как реальные uvicorn-сервера —
внутренние вызовы (резолв ключей, usage, аудит) проходят по HTTP как в бою;
матрица ролей (viewer/operator/owner/platform_admin) проверяется сквозно.

## Известные ограничения

- TimescaleDB/cagg/rollup не используются — решение зафиксировано (BASELINE §22).
- Пер-станционная выборка в ~2,4× дороже bulk-запроса — решение на этап 5 (журнал §22, J-10).
- Один воркер отчётов (масштабируется добавлением процессов, роль общая).
- Приём не отклоняет пакеты с ts старше горизонта ретенции (исторические
  пакеты не оцениваются правилами — §8/§22 п. 21); ретенция удаляет их
  плановым проходом (§14).
- Панель оператора платформы — только чтение; блокировка организаций —
  точка роста (BASELINE §6).
- Go-интеграция не реализуется и не планируется (README ревизии 3 упоминал
  docs/go_integration.md — файл удалён в ревизии 5, §22 п. 31).
- Grafana/Prometheus в рантайме проверяются контейнерным профилем
  `observability`; конфигурации выверены статически (§22 п. 31).
