#!/usr/bin/env bash
# Creates one database and one login role per service, so each service can reach
# only its own data: database-per-service inside a single Postgres container
# (docs/adr/0002-single-postgres-database-per-service.md).
#
# Runs once. The official image executes /docker-entrypoint-initdb.d only when
# the data volume is empty; after changing this file, recreate the volume.
set -euo pipefail

create_service_db() {
  local name=$1 password=$2
  # psql variables quote for us: :"x" as an identifier, :'x' as a literal.
  # A password containing quotes therefore cannot break or inject into the SQL.
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    -v name="$name" -v role="${name}_svc" -v password="$password" <<'SQL'
CREATE ROLE :"role" LOGIN PASSWORD :'password';
CREATE DATABASE :"name" OWNER :"role";
-- New databases grant CONNECT and TEMP to PUBLIC (every role). Remove that so
-- one service's role cannot connect to another service's database.
REVOKE ALL ON DATABASE :"name" FROM PUBLIC;
SQL
}

create_service_db orders "$ORDERS_DB_PASSWORD"
create_service_db payments "$PAYMENTS_DB_PASSWORD"
create_service_db inventory "$INVENTORY_DB_PASSWORD"
create_service_db notifications "$NOTIFICATIONS_DB_PASSWORD"
create_service_db faultline "$FAULTLINE_DB_PASSWORD"

# pgvector backs runbook search (Phase 4). Creating an extension needs a
# superuser, so it happens here instead of in the service's own migrations.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname faultline \
  -c 'CREATE EXTENSION IF NOT EXISTS vector;'
