-- Bootstrap opcional de DirtBag Data en Supabase.
--
-- IMPORTANTE: la fuente de verdad del esquema son las migraciones Alembic
-- (migrations/versions/0001_initial_schema.py). NO crear tablas a mano en el
-- SQL Editor: usar el workflow "Supabase migrate" (o,
-- en local, `DIRTBAG_DATABASE_URL=... uv run alembic upgrade head`).
-- La migración ya ejecuta `CREATE EXTENSION IF NOT EXISTS postgis`.
--
-- Este script solo habilita/verifica PostGIS y RLS de spatial_ref_sys.
-- Es idempotente: se puede correr más de una vez.

-- 1. PostGIS (requerido: NFR-007, índices GIST, ST_DWithin)
create extension if not exists postgis;

-- 2. Verificaciones rápidas
select extname from pg_extension where extname = 'postgis';
select postgis_version();

-- 3. Tras ejecutar "Supabase migrate" deben existir estas tablas públicas:
--    alembic_version, countries, crawl_runs, pitches, routes, sectors,
--    source_observations, sources, states, zones
--    Comprobación:
--      select table_name from information_schema.tables
--      where table_schema = 'public' order by table_name;

-- 4. Conexión desde GitHub Actions:
--    * Secret `SUPABASE_DB_URL` = connection string del Transaction pooler
--      (host `aws-...pooler.supabase.com`, puerto 6543, usuario `postgres.<ref>`).
--    * No usar el host directo `db.<ref>.supabase.co:5432` en Actions: es
--      IPv6-only y falla con "Network is unreachable" en runners IPv4.
--    * Si la contraseña tiene caracteres especiales, percent-encode en la URI.

-- 5. Roles de seguridad (Fase 2, vista pública; RLS se implementará en una
--    migración posterior):
--    - anon key  -> solo vistas de solo lectura (routes_public, ...) vía RLS
--    - service role key -> SOLO el crawler/CI, nunca en el navegador

-- 6. Lint de Supabase "RLS Disabled in Public": spatial_ref_sys es una tabla
--    de referencia de PostGIS (no datos propios). RLS activo sin policies =
--    PostgREST deja de exponerla; el rol postgres no se ve afectado.
--    Idempotente.
alter table if exists public.spatial_ref_sys enable row level security;
