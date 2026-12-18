-- Инициализация контейнера postgres (docker-entrypoint-initdb.d).
-- Образ запускается с POSTGRES_USER=postgres; роли платформы и БД создаём здесь.

-- Роли сервисов (A2): прикладные гранты выдаёт миграция 0005.
CREATE ROLE platform_owner LOGIN PASSWORD 'own-compose';
CREATE ROLE platform_app  LOGIN PASSWORD 'app-compose';
CREATE ROLE orgs_app      LOGIN PASSWORD 'orgs-compose';
CREATE ROLE equipment_app LOGIN PASSWORD 'equipment-compose';
CREATE ROLE telemetry_app LOGIN PASSWORD 'telemetry-compose';
CREATE ROLE reports_app   LOGIN PASSWORD 'reports-compose';
CREATE ROLE reports_worker LOGIN PASSWORD 'reports-worker-compose';
CREATE DATABASE platform OWNER platform_owner;

\connect platform

GRANT USAGE ON SCHEMA public TO platform_owner, platform_app;
