# Deployment Guide

## Topology

`docker compose up --build -d` starts three services:

| Service | Image | Role |
|---|---|---|
| `db` | `postgres:16-alpine` | system of record; healthcheck-gated startup |
| `api` | built from `backend/` (python:3.12-slim + docker-cli) | FastAPI + in-process DAG executor |
| `web` | built from `frontend/` (node build → nginx:alpine) | SPA; nginx proxies `/api`, `/ws`, health to `api` |

Volumes: `pgdata` (database), `forge-data` (task workspaces, `/var/lib/forge`).
The UI is published on `8080` by default (`FORGE_WEB_PORT` to change).

## Configuration

All configuration is environment-driven (see `.env.example`). The three
values marked required in `docker-compose.yml` must be set or the stack
refuses to interpolate them:

| Variable | Required | Notes |
|---|---|---|
| `FORGE_JWT_SECRET` | yes | ≥32 chars; signs HS256 access tokens. Generate: `python3 -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `FORGE_MASTER_KEY` | yes | base64 of 32 bytes; AES-256-GCM vault key. Generate: `python3 -c "import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip('='))"` |
| `FORGE_ADMIN_PASSWORD` | yes | bootstrap admin account (created on first start if missing). |
| `FORGE_DB_PASSWORD` | recommended | postgres password (default `forge` — change it). |
| `FORGE_RUNNER` | no | `docker` (default) or `local` (sandboxed subprocess; dev only). |
| `FORGE_DEFAULT_IMAGE` | no | base image for task containers. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | no | e.g. `http://otel-collector:4318`; empty = local-only spans. |

The API **refuses to start** with a missing/short JWT secret or an invalid
master key (fail-fast, logged clearly) — no silent ephemeral fallback in
the container deployment.

## Docker engine access (the important bit)

Task isolation uses the host Docker engine. The `api` service mounts
`/var/run/docker.sock` and runs as root **inside its container** — the
standard pattern for socket-controlling services (same tradeoff as Jenkins
agents or Docker-out-of-Docker CI runners).

Threat model and mitigations are documented in `docs/SECURITY.md`. In short:
task containers themselves are hardening-locked (caps dropped,
no-new-privileges, pids/CPU/memory caps, workspace-only writable mount,
optional `--network none`), and the blast radius of a compromised API
process is equivalent to the Docker API on that host — which is exactly
what a CI system needs anyway.

Alternatives:
- **Rootless / no socket**: set `FORGE_RUNNER=local`. Tasks run as
  subprocesses with a stripped environment. *Not a security boundary* —
  use only for development or trusted single-tenant setups.
- **DooD sidecar**: run a docker:dind sidecar and point the API at its
  socket via a volume (out of the box config; the compose file can be
  extended with a `dind` service).

## Operational notes

- **Startup order**: `db` must be healthy before `api` starts
  (`depends_on: condition: service_healthy`); `web` starts after `api`.
- **Healthchecks**: api `/healthz` (liveness) and `/readyz` (DB round-trip)
  are wired into compose healthchecks; nginx serves the SPA and proxies.
- **Crash recovery**: on startup the API sweeps runs left in
  `queued/running` by a previous process and resumes them from checkpoint
  (succeeded tasks preserved, interrupted ones retried with fresh attempts).
- **Upgrades**: rebuild images (`docker compose up --build -d`). Schema
  changes currently require manual migration (create_all is idempotent but
  does not ALTER); adopt Alembic before doing schema upgrades in prod.
- **Backups**: `pgdata` volume + `forge-data` (workspaces are regenerable;
  the database is the source of truth).
- **Logs**: `docker compose logs -f api`; application logs go to stdout
  (structured by level), request IDs in `X-Request-ID` headers.

## Local development (no Docker)

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
FORGE_RUNNER=local .venv/bin/uvicorn app.main:app --reload --port 8000
# dev fallback: ephemeral JWT/vault keys are generated with a loud
# warning; export FORGE_JWT_SECRET and FORGE_MASTER_KEY for realistic config
  .venv/bin/uvicorn app.main:app --reload --port 8000

cd ../frontend
npm install
npm run dev        # http://localhost:5173, proxies /api → :8000
```

Tests and gates:

```bash
cd backend && .venv/bin/pytest        # 49 tests
.venv/bin/bandit -r app               # static security scan
.venv/bin/pip-audit                   # dependency vulnerability scan
cd ../frontend && npm run build       # production build gate
```
