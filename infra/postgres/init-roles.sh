#!/usr/bin/env bash
# Runs once when the Postgres volume is first created. Creates the read-only role the MCP server uses for
# policy search. Flyway grants it SELECT on policy_chunks (V2 migration).
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE EXTENSION IF NOT EXISTS vector;
CREATE ROLE policy_reader LOGIN PASSWORD '${POLICY_READER_PASSWORD}';
SQL
