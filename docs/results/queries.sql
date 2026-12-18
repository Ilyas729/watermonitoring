-- ============================================================
-- Этап 3. Замерные SQL-запросы (репозиторий запросов бенчмарка).
-- Полные протоколы: docs/results/protocol.md, stage3_benchmark.json (v2)
-- Воспроизведение: python manage.py bench --seed && python manage.py bench --run
-- Контекст всех запросов: SET LOCAL app.org_id = '<uuid Pro-организации>';
-- ============================================================

-- ------------------------------------------------------------
-- B1/B3: выборка ряда за 24 ч по параметру.
-- Если точек больше max_points (2000 на параметр, BASELINE §5),
-- сервер агрегирует в бакеты (запрос 2), иначе отдаёт сырые точки (1).
-- ------------------------------------------------------------
-- (1) количество точек в окне
SELECT count(*)
FROM telemetry.points
WHERE parameter_id = :parameter_id
  AND ts BETWEEN :t_from AND :t_to;

-- (2) агрегация в бакеты (пример: шаг 60 с)
SELECT to_timestamp(floor(extract(epoch FROM ts) / 60) * 60) AS bucket,
       avg(value) AS v,
       min(value) AS mn,
       max(value) AS mx,
       count(*)    AS n
FROM telemetry.points
WHERE parameter_id = :parameter_id
  AND ts BETWEEN :t_from AND :t_to
GROUP BY 1
ORDER BY 1;

-- ------------------------------------------------------------
-- B2: накладные расходы RLS.
-- Один и тот же запрос (2) выполняется от platform_app
-- (SET app.org_id, политики RLS применяются) и от platform_owner
-- (владелец таблиц, RLS не принудительна). Контекст устанавливается
-- один раз на соединение; перед замером — прогрев 3 итерации.
-- ------------------------------------------------------------

-- ------------------------------------------------------------
-- B13a: агрегационный замер — суточные бакеты по всем станциям
-- организации за 30 суток (7,5 млн строк Pro-организации).
-- ------------------------------------------------------------
SELECT pr.station_id,
       date_trunc('day', p.ts) AS day,
       avg(p.value),
       min(p.value),
       max(p.value),
       count(*)
FROM telemetry.points p
JOIN telemetry.parameters pr ON pr.id = p.parameter_id
WHERE p.org_id = :org_id
  AND p.ts > now() - interval '30 days'
GROUP BY 1, 2
ORDER BY 1, 2;

-- ------------------------------------------------------------
-- B13b: приём данных (нагрузочный прогон, 1000 станций).
-- Запрос выполняется сервисом telemetry при POST /internal/data;
-- идемпотентный upsert по (parameter_id, ts).
-- ------------------------------------------------------------
INSERT INTO telemetry.points (org_id, parameter_id, ts, value, quality)
VALUES (:org_id, :parameter_id, :ts, :value, 'g')
ON CONFLICT (parameter_id, ts) DO UPDATE
SET value = EXCLUDED.value, quality = EXCLUDED.quality;

-- ------------------------------------------------------------
-- Пропуски (gaps): окно лагов между соседними точками.
-- Порог: 1.5 x ожидаемый интервал опроса станции.
-- ------------------------------------------------------------
SELECT ts, lag(ts) OVER (ORDER BY ts) AS prev_ts
FROM telemetry.points
WHERE parameter_id = :parameter_id
  AND ts BETWEEN :t_from AND :t_to;

-- ------------------------------------------------------------
-- EXPLAIN-планы всех четырёх запросов снимаются как
-- EXPLAIN (ANALYZE, BUFFERS) <запрос> и сохраняются в
-- stage3_benchmark.json -> explain_plans.
-- ------------------------------------------------------------
