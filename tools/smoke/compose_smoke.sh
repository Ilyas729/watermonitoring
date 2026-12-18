#!/usr/bin/env bash
# compose-smoke: 6 контейнеров, health/ready через шлюз, сквозной сценарий
# (регистрация -> логин -> станция -> приём -> ряд -> отчёт -> скачивание).
# Артефакты: logs/compose-logs.txt, logs/compose-ps.txt, logs/smoke.txt
#
# Ревизия 4 (BASELINE §22 п. 30):
# - каждое поле JSON-ответа извлекается через jget — fail-fast: нет поля /
#   пусто / не JSON -> сценарий останавливается, в логе имя поля и список
#   доступных ключей (пустая переменная больше не «протекает» вперёд);
# - «ок» в smoke-логе печатается только при фактическом успехе шага:
#   каждая строка отчёта привязана к коду HTTP (раньше «приём данных ок»
#   печатался безусловно даже при 401);
# - ключ станции читается из поля device_key (StationSecretOut): поля
#   «station_token» в API нет с ввода ключей устройств (миграция 0005) —
#   старая строка падала KeyError и оставляла переменную пустой;
# - unhealthy-контейнер после ожидания — ПРОВАЛ сценария (раньше игнорировался);
#   ps --format json разбирается и как массив, и как построчный JSON;
# - логи контейнеров и разбор стека — в EXIT-ловушке: собираются при любом
#   выходе, включая fail-fast по jget.
set -euo pipefail
cd "$(dirname "$0")/../../deploy"

LOGS="../artifacts/compose"
mkdir -p "$LOGS"

FAILED=0

step() { echo "== $1" | tee -a "$LOGS/smoke.txt"; }
note() { echo "  $1" | tee -a "$LOGS/smoke.txt"; }

cleanup() {
  docker compose logs --no-color > "$LOGS/compose-logs.txt" 2>&1 || true
  docker compose ps --all > "$LOGS/compose-ps.txt" 2>&1 || true
  docker compose down > /dev/null 2>&1 || true
}
trap cleanup EXIT

# Извлечение поля JSON-ответа с fail-fast: $1 — тело ответа, $2 — поле.
# Не JSON / нет поля / пустое значение -> причина в stderr, выход 1.
jget() {
  local body="$1" field="$2" value
  value=$(printf '%s' "$body" | python3 -c '
import json, sys
try:
    doc = json.load(sys.stdin)
except Exception as exc:
    sys.stderr.write(f"jget: ответ не является JSON ({exc})\n")
    sys.exit(1)
field = sys.argv[1]
if not isinstance(doc, dict):
    sys.stderr.write(f"jget: ожидался JSON-объект, получен {type(doc).__name__}\n")
    sys.exit(1)
if field not in doc:
    sys.stderr.write(
        f"jget: в ответе нет поля {field!r}; доступные ключи: {sorted(doc)}\n"
    )
    sys.exit(1)
value = doc[field]
if value is None or (isinstance(value, str) and not value.strip()):
    sys.stderr.write(f"jget: поле {field!r} пустое\n")
    sys.exit(1)
print(value)
' "$field") || {
    # причина уже напечатана в stderr (видна в логе CI)
    echo "  ОШИБКА jget: поле '$field' не извлечено — сценарий остановлен" \
      | tee -a "$LOGS/smoke.txt" >&2
    exit 1
  }
  printf '%s' "$value"
}

step "Поднимаем postgres и применяем миграции"
docker compose up -d postgres
for _ in $(seq 1 30); do
  if docker compose exec -T postgres pg_isready -U postgres >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
docker compose run --rm orgs python manage.py migrate || exit 1

step "Поднимаем весь стек (6 контейнеров)"
docker compose up -d
sleep 5

step "Ожидаем healthy всех контейнеров"
UNHEALTHY="?"
for _ in $(seq 1 40); do
  UNHEALTHY=$(docker compose ps --format json 2>/dev/null | python3 -c '
import json, sys
raw = sys.stdin.read()
rows = []
try:
    doc = json.loads(raw)
    rows = doc if isinstance(doc, list) else [doc]
except ValueError:
    for line in raw.splitlines():
        if line.strip():
            rows.append(json.loads(line))
bad = [
    r.get("Name", "?") for r in rows
    if not isinstance(r, dict) or r.get("Health") != "healthy"
]
print(len(bad))
if bad:
    sys.stderr.write("unhealthy: " + ", ".join(bad) + "\n")
' || echo "?")
  if [ "$UNHEALTHY" = "0" ]; then
    break
  fi
  sleep 3
done
docker compose ps | tee "$LOGS/compose-ps.txt"
if [ "$UNHEALTHY" != "0" ]; then
  note "ПРОВАЛ: не все контейнеры healthy (ожидали 0, осталось $UNHEALTHY)"
  FAILED=1
fi

step "Пробы health/ready через шлюз"
for SVC in orgs equipment telemetry reports; do
  for PROBE in health ready; do
    CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:8080/gz/$PROBE/$SVC")
    if [ "$CODE" = "200" ]; then
      note "/gz/$PROBE/$SVC -> $CODE"
    else
      note "ПРОВАЛ: /gz/$PROBE/$SVC -> $CODE (ожидался 200)"
      FAILED=1
    fi
  done
done

step "Внутренние API недоступны через шлюз"
CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:8080/internal/data")
if [ "$CODE" = "403" ]; then
  note "/internal/data -> $CODE (ожидается 403)"
else
  note "ПРОВАЛ: /internal/data -> $CODE (ожидался 403)"
  FAILED=1
fi

step "Сквозной сценарий через шлюз"
GZ="http://127.0.0.1:8080"
SUFFIX=$RANDOM
EMAIL="smoke-$SUFFIX@example.com"

CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$GZ/api/v1/orgs/register" \
  -H 'Content-Type: application/json' \
  -d "{\"org_name\":\"Smoke Org $SUFFIX\",\"email\":\"$EMAIL\",\"password\":\"Smoke1234\",\"user_name\":\"Смоук Тест\"}")
if [ "$CODE" = "201" ]; then
  note "регистрация ок (201)"
else
  note "ПРОВАЛ: регистрация -> $CODE (ожидался 201)"
  FAILED=1
fi

LOGIN=$(curl -sf -X POST "$GZ/api/v1/auth/login" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"password\":\"Smoke1234\"}") \
  || { note "ПРОВАЛ: логин (curl)"; FAILED=1; }
TOKEN=$(jget "$LOGIN" access_token)
note "логин ок, токен получен"

STATION=$(curl -sf -X POST "$GZ/api/v1/stations" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"code":"smoke-1","name":"Smoke станция","params":[{"code":"temp","unit":"C","min_value":0,"max_value":30}]}') \
  || { note "ПРОВАЛ: создание станции (curl)"; FAILED=1; }
DEVICE_KEY=$(jget "$STATION" device_key)
STATION_ID=$(jget "$STATION" id)
note "станция создана: $STATION_ID (ключ устройства получен)"

NOW=$(python3 -c 'from datetime import datetime,timezone; print(datetime.now(timezone.utc).isoformat())')
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST "http://127.0.0.1:8002/internal/data" \
  -H "X-Station-Token: $DEVICE_KEY" -H 'Content-Type: application/json' \
  -d "{\"points\":[{\"ts\":\"$NOW\",\"values\":{\"temp\":12.5}}]}")
if [ "$CODE" = "200" ]; then
  note "приём данных ок (200)"
else
  note "ПРОВАЛ: приём данных -> $CODE (ожидался 200; ключ не пустой: jget)"
  FAILED=1
fi

SERIES_CODE=$(curl -s -o /dev/null -w "%{http_code}" \
  "$GZ/api/v1/telemetry/stations/$STATION_ID/series?t_from=$(python3 -c 'from datetime import datetime,timezone,timedelta; print((datetime.now(timezone.utc)-timedelta(hours=1)).isoformat())')&t_to=$NOW" \
  -H "Authorization: Bearer $TOKEN")
if [ "$SERIES_CODE" = "200" ]; then
  note "ряд через шлюз -> $SERIES_CODE"
else
  note "ПРОВАЛ: ряд через шлюз -> $SERIES_CODE (ожидался 200)"
  FAILED=1
fi

JOB=$(curl -sf -X POST "$GZ/api/v1/reports" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"kind\":\"pdf_station_daily\",\"params\":{\"station_id\":\"$STATION_ID\",\"date\":\"$(date +%F)\"}}") \
  || { note "ПРОВАЛ: создание отчёта (curl)"; FAILED=1; }
JOB_ID=$(jget "$JOB" id)
STATUS=""
for _ in $(seq 1 30); do
  STATUS=$(curl -s "$GZ/api/v1/reports/$JOB_ID" -H "Authorization: Bearer $TOKEN" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || echo "?")
  if [ "$STATUS" = "done" ] || [ "$STATUS" = "failed" ]; then
    break
  fi
  sleep 2
done
if [ "$STATUS" = "done" ]; then
  note "отчёт: done"
else
  note "ПРОВАЛ: отчёт -> $STATUS (ожидался done)"
  FAILED=1
fi

PDF=$(curl -s -o /tmp/smoke.pdf -w "%{http_code}" "$GZ/api/v1/reports/$JOB_ID/download" \
  -H "Authorization: Bearer $TOKEN")
if [ "$PDF" = "200" ] && head -c 4 /tmp/smoke.pdf | grep -q "%PDF"; then
  note "PDF валиден (%PDF, $PDF)"
else
  note "ПРОВАЛ: PDF -> $PDF (ожидался 200 и магия %PDF)"
  FAILED=1
fi

if [ "$FAILED" = "0" ]; then
  echo "SMOKE: OK" | tee -a "$LOGS/smoke.txt"
  exit 0
fi
echo "SMOKE: FAILED" | tee -a "$LOGS/smoke.txt"
exit 1
