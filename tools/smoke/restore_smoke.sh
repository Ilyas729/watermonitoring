#!/usr/bin/env bash
# restore-smoke: резервная копия и восстановление БД в контейнере postgres.
# Проверка: dump -> drop -> restore -> количество строк совпадает.
set -uo pipefail
cd "$(dirname "$0")/../../deploy"

LOGS="../artifacts/restore"
mkdir -p "$LOGS"

step() { echo "== $1" | tee -a "$LOGS/restore-smoke.txt"; }

step "Поднимаем postgres"
docker compose up -d postgres
for _ in $(seq 1 30); do
  docker compose exec -T postgres pg_isready -U postgres >/dev/null 2>&1 && break
  sleep 2
done
docker compose run --rm orgs python manage.py migrate

step "Заполняем контрольные данные"
docker compose run --rm -e DATABASE_ADMIN_URL=postgresql+psycopg://postgres:postgres@postgres:5432/postgres \
  orgs python - <<'PY'
import os, sys
sys.path.insert(0, "/srv")
H = "postgres:5432/platform"
os.environ["MIGRATE_DATABASE_URL"] = f"postgresql+psycopg://platform_owner:own-compose@{H}"
os.environ["ORGS_DATABASE_URL"] = f"postgresql+psycopg://orgs_app:orgs-compose@{H}"
os.environ["EQUIPMENT_DATABASE_URL"] = f"postgresql+psycopg://equipment_app:equipment-compose@{H}"
os.environ["TELEMETRY_DATABASE_URL"] = f"postgresql+psycopg://telemetry_app:telemetry-compose@{H}"
os.environ["REPORTS_DATABASE_URL"] = f"postgresql+psycopg://reports_app:reports-compose@{H}"
from tools.seed_demo import main
main()
PY

step "Снимаем копию (pg_dump)"
docker compose exec -T postgres pg_dump -U platform_owner -Fc platform > "$LOGS/platform.dump"
ls -la "$LOGS/platform.dump"

BEFORE=$(docker compose exec -T postgres psql -U platform_owner -d platform -Atc "SELECT count(*) FROM orgs.organizations")
echo "  организаций до восстановления: $BEFORE" | tee -a "$LOGS/restore-smoke.txt"

step "Уничтожаем и восстанавливаем базу"
docker compose exec -T postgres psql -U postgres -d postgres -c "DROP DATABASE platform WITH (FORCE);" 
docker compose exec -T postgres psql -U postgres -d postgres -c "CREATE DATABASE platform OWNER platform_owner;"
docker compose exec -T postgres pg_restore -U platform_owner -d platform --no-password < "$LOGS/platform.dump"

AFTER=$(docker compose exec -T postgres psql -U platform_owner -d platform -Atc "SELECT count(*) FROM orgs.organizations")
POINTS=$(docker compose exec -T postgres psql -U platform_owner -d platform -Atc "SELECT count(*) FROM telemetry.points")
echo "  организаций после: $AFTER; точек: $POINTS" | tee -a "$LOGS/restore-smoke.txt"

docker compose down

if [ "$BEFORE" = "$AFTER" ]; then
  echo "RESTORE-SMOKE: OK" | tee -a "$LOGS/restore-smoke.txt"
  exit 0
fi
echo "RESTORE-SMOKE: FAILED" | tee -a "$LOGS/restore-smoke.txt"
exit 1
