#!/usr/bin/env bash
set -euo pipefail

cd /ais

if [[ -z "${ENGINE_DB_HOST:-}" ]]; then
    echo "ERROR: ENGINE_DB_HOST environment variable is not set." >&2
    exit 1
fi

if [[ -z "${ENGINE_DB_PASS:-}" ]]; then
    echo "ERROR: ENGINE_DB_PASS environment variable is not set." >&2
    exit 1
fi

if [[ "${SKIP_DB_PREFLIGHT:-false}" != "true" ]]; then
    echo "Checking database connectivity to ${ENGINE_DB_HOST}:${ENGINE_DB_PORT:-5432}/${ENGINE_DB_NAME:-ais_engine}..."
    python - <<'PY'
import os, sys, psycopg2

host = os.environ["ENGINE_DB_HOST"]
port = int(os.environ.get("ENGINE_DB_PORT", "5432"))
user = os.environ.get("ENGINE_DB_USER", "ais_engine")
dbname = os.environ.get("ENGINE_DB_NAME", "ais_engine")
password = os.environ["ENGINE_DB_PASS"]
timeout = int(os.environ.get("ENGINE_DB_CONNECT_TIMEOUT", "5"))

try:
    conn = psycopg2.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        dbname=dbname,
        connect_timeout=timeout,
    )
    with conn.cursor() as cur:
        cur.execute("SELECT 1")
        cur.fetchone()
    conn.close()
    print(f"Database check passed ({user}@{host}:{port}/{dbname}).")
except psycopg2.OperationalError as exc:
    # psycopg2 error messages never include the password
    msg = str(exc).strip().splitlines()[0]
    print(
        f"ERROR: Database preflight check failed for {user}@{host}:{port}/{dbname} "
        f"(timeout={timeout}s): {msg}",
        file=sys.stderr,
    )
    sys.exit(1)
PY
fi

echo "Starting AIS API against ${ENGINE_DB_HOST}..."
exec gunicorn -c /ais/gunicorn.conf.py ais.api:app
