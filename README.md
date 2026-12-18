# Address Information System (AIS)

AIS provides address verification, standardization, geocoding, and City data integration for Philadelphia.

See [docs/APIUSAGE.md](docs/APIUSAGE.md) for API endpoint documentation.

## Requirements

- **Python 3.14+**
- **PostgreSQL + PostGIS** (`postgis` and `pg_trgm` extensions)
- Access to the private `passyunk_automation` repository (`passyunk-private.key` + `ssh-config`) for building the container or installing locally

## Configuration

All secrets and database connection settings are unified under environment variables (auto-loaded from `.env` if present). See [.env.example](.env.example) for all available variables.

## Running the API (Docker / EKS)

Build the multi-stage Python 3.14 image (the private SSH key is used only in the builder stage and is never present in the runtime image):

```bash
docker build -t ais:latest .
```

Run against an RDS (or local) engine database:

```bash
export ENGINE_DB_HOST='ais-engine-dev.cfuoybzycpox.us-east-1.rds.amazonaws.com'
export ENGINE_DB_PASS='<password>'

docker run -itd --network host --name ais -p 8080:8080 \
  -e ENGINE_DB_HOST="$ENGINE_DB_HOST" \
  -e ENGINE_DB_PASS="$ENGINE_DB_PASS" \
  ais:latest

curl "http://localhost:8080/search/1234%20market"
```

Or using Docker Compose:

```bash
docker compose up --build -d
```

## Local Development

```bash
python3.14 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-engine.txt
pip install --no-deps -e .
cp .env.example .env  # fill in your values

gunicorn -c gunicorn.conf.py ais.api:app
```

## Building the Engine Database

The engine build pipeline is managed via the `ais engine` CLI:

```bash
# List all pipeline stages and steps
ais engine list

# Initialize PostGIS extensions and create all AIS tables on a fresh database
ais engine init-db

# Run the full build into local PostgreSQL (or pass --init-db to create tables first)
ais engine build --init-db

# Resume from a specific step or run a single stage/step
ais engine build --from make_address_summary
ais engine build --stage summaries
ais engine build --only make_service_area_summary
```

## Testing

```bash
# Unit tests (no DB required)
pytest ais/tests/api/test_paginator.py -v

# API integration tests (requires ENGINE_DB_HOST and ENGINE_DB_PASS)
pytest ais/tests/api -v

# Engine comparison tests (compares ENGINE_TO_TEST against ENGINE_TO_COMPARE)
ENGINE_TO_TEST=localhost ENGINE_TO_COMPARE=$BLUE_RDS_HOST pytest ais/tests/engine -v
```
