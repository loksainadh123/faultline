-- The MCP server's database role: it may read the deploy log and nothing else.
--
-- Applied by `make up-agent` (scripts/setup-mcp-reader.sh) on every start, so it
-- must be idempotent; the init scripts run only on an empty volume. Run as the
-- superuser against the faultline database, with MCP_DB_PASSWORD in psql's
-- environment and this directory as the working directory (\ir deploys.sql).
\set ON_ERROR_STOP on
\getenv password MCP_DB_PASSWORD
\if :{?password}
\else
  -- \quit would exit 0; an error makes psql fail (ON_ERROR_STOP).
  DO $$ BEGIN RAISE EXCEPTION 'MCP_DB_PASSWORD is not set'; END $$;
\endif

SELECT 'CREATE ROLE mcp_reader' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'mcp_reader')
\gexec
-- Every time, so a changed password in .env takes effect. NOINHERIT: it gets no
-- privileges from any role it might be made a member of.
ALTER ROLE mcp_reader WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD :'password';
-- Read-only even if a query tried to write, and never a long-running query.
ALTER ROLE mcp_reader SET default_transaction_read_only = on;
ALTER ROLE mcp_reader SET statement_timeout = '5s';

-- Each service database revokes CONNECT from PUBLIC; this one lets mcp_reader in.
GRANT CONNECT ON DATABASE faultline TO mcp_reader;
GRANT USAGE ON SCHEMA public TO mcp_reader;

-- The table may not exist yet (deploy.sh creates it on the first deploy). Create it
-- as its owner, so deploy.sh can still write to it, then grant the read.
SET ROLE faultline_svc;
\ir deploys.sql
GRANT SELECT ON deploys TO mcp_reader;
RESET ROLE;
