#!/usr/bin/env bash
# Recreate the disposable apex_load database: drop, migrate, seed reference + demo data.
# Local embedded Postgres only (uses the unix socket in env.sh). Never point this at a real DB.
set -euo pipefail
cd "$(dirname "$0")/../.."
. evals/load/env.sh
case "$DATABASE_URL" in *apex_load*) ;; *) echo "refusing: DATABASE_URL is not apex_load"; exit 1;; esac
.venv/bin/python - <<PY
import psycopg
c = psycopg.connect("host=$PG_SOCKET user=postgres dbname=postgres", autocommit=True)
c.execute("DROP DATABASE IF EXISTS apex_load WITH (FORCE)")
c.execute("CREATE DATABASE apex_load")
PY
.venv/bin/alembic upgrade head
.venv/bin/python -m scripts.seed --demo
