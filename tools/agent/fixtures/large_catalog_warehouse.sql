-- A PostgreSQL "warehouse" whose catalog is larger than one SQL statement can
-- bind (asyncpg/PostgreSQL: 32767 parameters), for the large delegated-catalog
-- feedback loop (docs/feedback-loops/large-delegated-catalog-bind-limit.md).
--
--   psql -v ON_ERROR_STOP=1 -v tables=45000 -f large_catalog_warehouse.sql   (as a superuser)
--
-- Two logins, both throwaway sandbox values:
--   wh_svc     owns everything; the agent's service login (shared catalog)
--   wh_analyst a member's own login: SELECT on every table, but only four of
--              sales_orders' five columns (no `margin`)
-- Tables are created with \gexec, one autocommit statement each: a single
-- DO block creating 45k tables runs out of lock slots.
\if :{?tables}
\else
  \set tables 45000
\endif
CREATE ROLE wh_svc LOGIN PASSWORD 'svc_pw';
CREATE ROLE wh_analyst LOGIN PASSWORD 'analyst_pw';
CREATE DATABASE warehouse OWNER wh_svc;
\c warehouse
SET ROLE wh_svc;
CREATE SCHEMA erp;
CREATE TABLE erp.sales_orders (order_id int PRIMARY KEY, region text, amount numeric(12,2),
                               ordered_at date, margin numeric(12,2));
INSERT INTO erp.sales_orders
SELECT g, (ARRAY['north','south','east','west'])[1 + g % 4], round((random() * 1000)::numeric, 2),
       date '2026-01-01' + (g % 300), round((random() * 100)::numeric, 2)
FROM generate_series(1, 5000) g;
SELECT format('CREATE TABLE erp.%I (id int, amount numeric, region text)', 'ledger_' || lpad(i::text, 5, '0'))
FROM generate_series(0, :tables - 1) i \gexec
RESET ROLE;
GRANT USAGE ON SCHEMA erp TO wh_analyst;
GRANT SELECT ON ALL TABLES IN SCHEMA erp TO wh_analyst;
REVOKE SELECT ON erp.sales_orders FROM wh_analyst;
GRANT SELECT (order_id, region, amount, ordered_at) ON erp.sales_orders TO wh_analyst;
SELECT count(*) AS erp_tables FROM pg_tables WHERE schemaname = 'erp';
