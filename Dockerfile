# Единый образ приложений платформы (orgs / auth / telemetry / reports).
# Сервис выбирается командой в docker-compose.yml.
FROM python:3.12-slim

# Pango/Cairo нужны WeasyPrint (PDF-рендер отчётов), DejaVu — кириллица в PDF
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
        libcairo2 fonts-dejavu-core curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt pyproject.toml manage.py alembic.ini ./
COPY migrations ./migrations
COPY common ./common
COPY services ./services
COPY tools ./tools

RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir -e . --no-deps

ENV PYTHONUNBUFFERED=1 \
    REPORTS_STORAGE=/srv/var/reports

EXPOSE 8000 8001 8002 8003
# По умолчанию контейнер применяет миграции (compose переопределяет команду)
CMD ["python", "manage.py", "migrate"]
