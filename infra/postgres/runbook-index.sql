-- Runbook search: the runbook_chunks table, the role that writes it and the read grant.
--
-- The one-shot indexer (make index-runbooks) writes it as runbook_indexer; the MCP
-- server reads it as mcp_reader, so apply mcp-reader.sql first. Applied by
-- `make up-agent` (scripts/setup-agent-db.sh) on every start, so it must be
-- idempotent. Run as the superuser against the faultline database, with
-- RUNBOOK_DB_PASSWORD in psql's environment.
\set ON_ERROR_STOP on
\getenv password RUNBOOK_DB_PASSWORD
\if :{?password}
\else
  DO $$ BEGIN RAISE EXCEPTION 'RUNBOOK_DB_PASSWORD is not set'; END $$;
\endif

-- pgvector is installed in the image; enabling it in a database needs the superuser.
CREATE EXTENSION IF NOT EXISTS vector;

SELECT 'CREATE ROLE runbook_indexer' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'runbook_indexer')
\gexec
ALTER ROLE runbook_indexer WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD :'password';
ALTER ROLE runbook_indexer SET statement_timeout = '30s';
GRANT CONNECT ON DATABASE faultline TO runbook_indexer;
GRANT USAGE ON SCHEMA public TO runbook_indexer;

-- Owned by the database owner, like deploys: the indexer may change rows, not the table.
SET ROLE faultline_svc;
CREATE TABLE IF NOT EXISTS runbook_chunks (
    -- Which embedder made the vector ("gemini-embedding-2/768", "hashing-v1/768").
    -- Vectors of different models can't be compared, so a search filters on it.
    model       TEXT        NOT NULL,
    runbook     TEXT        NOT NULL, -- runbooks/<runbook>.md: the failure category
    section     TEXT        NOT NULL,
    title       TEXT        NOT NULL,
    content     TEXT        NOT NULL,
    -- sha256 of content: the indexer re-embeds a section only when it changed.
    content_sha TEXT        NOT NULL,
    embedding   vector(768) NOT NULL,
    indexed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (model, runbook, section)
);
-- No vector index (HNSW, IVFFlat): with about 70 rows per model an exact scan is fast, and an
-- index would make results approximate for no gain. Revisit past ~10,000 rows.
GRANT SELECT, INSERT, UPDATE, DELETE ON runbook_chunks TO runbook_indexer;
GRANT SELECT ON runbook_chunks TO mcp_reader;
RESET ROLE;
