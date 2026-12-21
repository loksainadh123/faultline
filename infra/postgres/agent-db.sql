-- The incident agent's own database and role: agent, owned by agent_svc, which can
-- reach no other service's data (database per service, ADR 0002). The agent creates
-- its tables itself at startup.
--
-- Also executor_svc, the remediation executor's role (ADR 0017): it may connect to the
-- agent database, and the agent's schema grants it just what it needs on its tables.
--
-- Applied by `make up-agent` (scripts/setup-agent-db.sh) on every start, so it must
-- be idempotent: the init scripts run only on an empty volume, and this database
-- arrived after them. Run as the superuser against the postgres database, with
-- AGENT_DB_PASSWORD in psql's environment.
\set ON_ERROR_STOP on
\getenv password AGENT_DB_PASSWORD
\if :{?password}
\else
  -- \quit would exit 0; an error makes psql fail (ON_ERROR_STOP).
  DO $$ BEGIN RAISE EXCEPTION 'AGENT_DB_PASSWORD is not set'; END $$;
\endif
\getenv executor_password EXECUTOR_DB_PASSWORD
\if :{?executor_password}
\else
  DO $$ BEGIN RAISE EXCEPTION 'EXECUTOR_DB_PASSWORD is not set'; END $$;
\endif

SELECT 'CREATE ROLE agent_svc' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_svc')
\gexec
-- Every time, so a changed password in .env takes effect.
ALTER ROLE agent_svc WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'password';

-- CREATE DATABASE cannot run inside a DO block or a transaction, hence \gexec.
SELECT 'CREATE DATABASE agent OWNER agent_svc'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'agent')
\gexec
-- New databases grant CONNECT and TEMP to PUBLIC; only agent_svc may connect.
REVOKE ALL ON DATABASE agent FROM PUBLIC;

SELECT 'CREATE ROLE executor_svc' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'executor_svc')
\gexec
ALTER ROLE executor_svc WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'executor_password';
GRANT CONNECT ON DATABASE agent TO executor_svc;
