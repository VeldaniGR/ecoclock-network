-- Limpieza beta tras la migración de confirmaciones.
-- Ejecutar DESPUÉS de `alembic upgrade head`, con copia de seguridad hecha:
--   docker compose exec -T db pg_dump -U ecoclock ecoclock > backup_antes_limpieza.sql
-- Uso:
--   docker compose exec -T db psql -U ecoclock -d ecoclock < reset_verification.sql
-- Termina en ROLLBACK: revisa los conteos y cambia la última línea a COMMIT.

BEGIN;

SELECT 'ANTES · resultados reales'    AS k, count(*) FROM results WHERE is_real
UNION ALL SELECT 'ANTES · resultados no reales', count(*) FROM results WHERE NOT is_real
UNION ALL SELECT 'ANTES · créditos',            count(*) FROM credits
UNION ALL SELECT 'ANTES · tareas',              count(*) FROM tasks;

-- 1. Créditos que no vienen de un resultado real (placeholder, fallback, tipos sin cálculo real)
DELETE FROM credits c
WHERE NOT EXISTS (
  SELECT 1 FROM results r
  WHERE r.task_id = c.task_id AND r.user_id = c.user_id AND r.is_real
);

-- 2. Tareas que no pueden dar un resultado real:
--    · biodiversidad sin bbox (siempre acaban en fallback)
--    · tareas ya hechas de tipos sin cálculo real (ndvi, posidonia, arctic sintéticas)
--    Se borran con sus resultados.
CREATE TEMP TABLE tasks_borrar AS
SELECT t.id
FROM tasks t
WHERE NOT EXISTS (SELECT 1 FROM results r WHERE r.task_id = t.id AND r.is_real)
  AND (
        (t.task_type = 'biodiversity' AND (t.payload::json->'bbox') IS NULL)
     OR (t.task_type IS DISTINCT FROM 'biodiversity' AND t.status = 'done')
  );

SELECT 'tareas a borrar' AS k, count(*) FROM tasks_borrar;

DELETE FROM credits  WHERE task_id IN (SELECT id FROM tasks_borrar);
DELETE FROM results  WHERE task_id IN (SELECT id FROM tasks_borrar);
DELETE FROM tasks    WHERE id      IN (SELECT id FROM tasks_borrar);

-- 3. Resultados no reales que quedan (biodiversidad con bbox): fuera, la tarea se repite
DELETE FROM results WHERE NOT is_real;

-- 4. Quien ya aportó un resultado real no puede repetir esa tarea
INSERT INTO task_assignments (task_id, user_id, assigned_at, submitted_at)
SELECT r.task_id, r.user_id, r.created_at, r.created_at
FROM results r
WHERE r.user_id IS NOT NULL
ON CONFLICT (task_id, user_id) DO NOTHING;

-- 5. Todas las tareas vuelven a la cola para reunir sus confirmaciones.
--    Los créditos que quedan siguen como 'provisional' (valor por defecto).
UPDATE tasks
SET status = 'pending', verification_status = 'open',
    verified_at = NULL, completed_at = NULL, user_id = NULL, assigned_at = NULL
WHERE status IN ('assigned', 'done');

SELECT 'DESPUÉS · resultados'          AS k, count(*) FROM results
UNION ALL SELECT 'DESPUÉS · créditos provisional', count(*) FROM credits WHERE state = 'provisional'
UNION ALL SELECT 'DESPUÉS · tareas pending',      count(*) FROM tasks WHERE status = 'pending'
UNION ALL SELECT 'DESPUÉS · asignaciones',        count(*) FROM task_assignments;

ROLLBACK;  -- <- cámbialo a COMMIT cuando los conteos te cuadren
