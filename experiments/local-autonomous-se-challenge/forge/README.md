# Forge — Self-Hosted CI/CD Orchestration Platform

Forge is a production-shaped, self-hosted CI/CD orchestration platform:
teams define pipelines as YAML documents, Forge compiles them into a DAG,
executes tasks **in parallel inside isolated Docker containers**, streams
logs in real time over WebSocket, and records everything (runs, task
attempts, logs, SBOMs, scan findings, audit events) in PostgreSQL.

```
React SPA (nginx)  ──REST/WS──▶  FastAPI API  ──SQL──▶  PostgreSQL 16
                                   │    │
                                   │    └──▶ Docker engine: one throwaway,
                                   │         resource-capped container per task
                                   ▼
                          DAG executor (in-process)
                          retries · backoff · cancel · crash recovery
                          secrets vault (AES-256-GCM) · log hub · OTel
```

## Features

- **Declarative pipelines** — `apiVersion: forge/v1` YAML; validated at save
  and trigger time (unique keys, known `needs`, cycle detection, size caps;
  `yaml.safe_load` only).
- **DAG execution** — tasks start the moment all their `needs` succeed;
  maximal parallelism under per-run and global concurrency caps.
- **Reliability** — per-task retries with exponential backoff + jitter,
  per-task/run timeouts, cooperative cancellation, and **crash recovery**:
  runs interrupted by a restart resume from their checkpoint with succeeded
  tasks preserved.
- **Isolation** — each task runs in a throwaway container: capabilities
  dropped, `no-new-privileges`, pids/CPU/memory caps, workspace-only
  writable mount, optional `--network none`. Env (incl. secrets) is passed
  via `--env-file`, never argv; secret values are masked in all logs.
- **Auth & RBAC** — PBKDF2-SHA256 password hashing, HS256 JWTs (algorithm
  pinned), rotating refresh tokens, per-IP login rate limiting, and an
  enforced role matrix (admin / developer / viewer) with audit logging.
- **Secrets vault** — AES-256-GCM at rest, AAD-bound to (project, name);
  plaintext exists only in the runner's process environment.
- **Real-time logs** — WebSocket fan-out with DB-persisted history,
  bounded queues, resync-on-slow-consumer, REST replay.
- **SBOM & scanning** — CycloneDX 1.5 generation (file inventory + parsed
  dependencies with PURLs) and a built-in deterministic scanner; trivy/syft
  are merged when installed, honestly reported when not.
- **Observability** — OpenTelemetry tracing (API auto-instrumentation +
  `pipeline.trigger`/`task.execute` spans), OTLP/HTTP export when an
  endpoint is configured; executor metrics endpoint.
- **Tests** — 49 pytest unit + integration tests (DAG compilation, YAML
  validation, crypto, RBAC, executor semantics, crash recovery, full API
  lifecycle incl. real subprocess execution and WebSocket streaming).

## Quick start (Docker Compose)

```bash
cp .env.example .env
# fill in .env (or generate the required values):
# Fill in .env — each required variable has a generate command in its
# comment. Quick generators:
#   FORGE_JWT_SECRET      python3 -c "import secrets; print(secrets.token_urlsafe(48))"
#   FORGE_MASTER_KEY      python3 -c "import secrets,base64; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip('='))"
#   FORGE_ADMIN_PASSWORD  python3 -c "import secrets; print(secrets.token_urlsafe(16))"

docker compose up --build -d
# UI:  http://localhost:8080   (log in with the admin account from .env)
# API: http://localhost:8080/api/v1/...   (nginx proxies to the backend)
```

Verify the deployment end-to-end:

```bash
python3 -m venv /tmp/forge-e2e && /tmp/forge-e2e/bin/pip install httpx
/tmp/forge-e2e/bin/python scripts/e2e_demo.py --base-url http://localhost:8080
```

Local development without Docker (SQLite + sandboxed subprocess runner):

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
FORGE_RUNNER=local .venv/bin/uvicorn app.main:app --reload   # API on :8000
cd ../frontend && npm install && npm run dev                 # SPA on :5173 (proxies /api)
.venv/bin/pytest                                             # from backend/
```

## Repository layout

```
forge/
├── docker-compose.yml          # db (postgres 16) + api + web (nginx)
├── .env.example                # required configuration
├── backend/
│   ├── app/                    # FastAPI service
│   │   ├── main.py             # app factory, middleware, error handling
│   │   ├── config.py           # settings (env-driven)
│   │   ├── models.py           # SQLAlchemy 2.0 schema
│   │   ├── security.py         # PBKDF2, JWT, rate limiting
│   │   ├── rbac.py             # role→permission matrix + enforcement
│   │   ├── vault.py            # AES-256-GCM secrets vault
│   │   ├── pipelines.py        # YAML parse/validate, DAG compile
│   │   ├── executor.py         # scheduling, retries, cancel, recovery
│   │   ├── runners.py          # DockerRunner / LocalSandboxRunner
│   │   ├── loghub.py           # WebSocket pub/sub
│   │   ├── sbom.py             # CycloneDX 1.5 builder
│   │   ├── scanner.py          # built-in ruleset + external engine merge
│   │   ├── otel.py             # OpenTelemetry setup
│   │   └── routers/            # auth, users, projects, pipelines,
│   │                           # runs, secrets, logs(+WS), scans, system
│   ├── tests/                  # 49 unit/integration tests
│   ├── Dockerfile
│   └── requirements*.txt
├── frontend/                   # React 19 + Vite SPA
│   ├── src/                    # login, dashboard, project view,
│   │                           # pipeline editor, run view (DAG + live
│   │                           # logs), secrets, users
│   ├── nginx.conf              # prod serving + /api, /ws proxying
│   └── Dockerfile
├── examples/webapp-ci.yaml     # sample 5-task pipeline
├── scripts/e2e_demo.py         # deployment verification script
└── docs/                       # ARCHITECTURE, API, DEPLOYMENT, SECURITY
```

## Pipeline definition (cheat sheet)

```yaml
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: webapp-ci
spec:
  image: python:3.12-slim      # base image for tasks
  concurrency: 4               # max parallel tasks in this run
  timeoutSeconds: 600          # whole-run cap
  retry: {maxAttempts: 3, backoffSeconds: 2}
  env: {CI: "true"}
  secrets: [NPM_TOKEN]         # resolved from the project vault, masked in logs
  tasks:
    - key: checkout            # unique, ^[a-z][a-z0-9-]{0,30}$
      needs: []
      run: |
        echo "hello"
    - key: test
      needs: [checkout]
      run: |
        echo "testing"
```

A task starts when every task in `needs` has succeeded. The run succeeds
when all tasks succeed; the first final task failure fails the run and
skips the rest.

## Known limitations (honest list)

1. Schema management is `create_all` at boot — adopt Alembic for upgrades.
2. The executor is single-process; global concurrency caps are in-process.
   The `Runner` interface is the seam for a distributed executor.
3. No SCM integration yet; task workspaces are provisioned outside Forge
   (a git-clone step in the pipeline covers most uses today).
4. `LocalSandboxRunner` is **not** a security boundary — dev/tests only.
5. The built-in scanner's ruleset is a starting point, not a full advisory
   feed; wire trivy/grype for real coverage.
6. The API container mounts the Docker socket (standard for socket-
   controlling services); see `docs/SECURITY.md` for the threat model and
   the `FORGE_RUNNER=local` alternative.
