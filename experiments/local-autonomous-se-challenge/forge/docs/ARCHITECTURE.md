# Forge — CI/CD Orchestration Platform: Architecture

Version: 1.0 · Status: implemented (this document is the design of record; implementation follows it)

Forge is a self-hosted CI/CD orchestration platform. Teams define pipelines as
YAML documents; Forge compiles them into a DAG, executes tasks in parallel
inside isolated Docker containers, streams logs in real time, and records
everything (runs, task attempts, logs, scans, audit events) in PostgreSQL.

---

## 1. Goals and non-goals

**Goals**

- Declarative, versioned pipelines (YAML, `apiVersion: forge/v1`).
- DAG execution with maximal parallelism, per-task retries with exponential
  backoff, timeouts, cancellation, and crash-recovery (resume after restart).
- Hard isolation of build workloads: one throwaway container per task,
  CPU/memory/pids limits, optional network isolation, read-only root where
  possible, workspace as the only writable mount.
- Multi-tenant-ish RBAC: `admin`, `developer`, `viewer` roles with an
  explicit permission matrix; JWT auth; audited authz decisions.
- Secrets vault: AES-256-GCM envelope encryption at rest; plaintext exists
  only in the runner's process environment, never in DB, logs, or API
  responses.
- Real-time execution logs over WebSocket with DB-persisted history.
- SBOM generation (CycloneDX 1.5) and security scanning of pipeline
  workspaces and pipeline definitions.
- OpenTelemetry tracing of the full execution path (API → run → task).
- Docker Compose one-command deployment (PostgreSQL + API + web frontend).

**Non-goals (v1)**

- Distributed executor across many machines (single-node scheduler with
  global concurrency caps; the executor interface is pluggable).
- Full git integration (pipelines operate on a workspace directory; wiring a
  SCM provider is a future adapter).
- Multi-region HA, horizontal API scaling beyond stateless replicas.

---

## 2. Component overview

```
                    ┌──────────────────────────────────────────────┐
                    │                React SPA (nginx)             │
                    │  login · projects · pipeline editor · runs   │
                    │  live logs (WebSocket) · secrets · users     │
                    └───────────────┬──────────────────────────────┘
                                    │ HTTPS (REST /api/v1, WS /ws)
                    ┌───────────────▼──────────────────────────────┐
                    │            FastAPI API service               │
                    │  auth/RBAC · projects · pipelines · runs     │
                    │  secrets vault · logs · SBOM/scan · metrics  │
                    │  ┌────────────────────────────────────────┐  │
                    │  │            DAG Executor                │  │
                    │  │ parse→validate→topo→parallel schedule  │  │
                    │  │ retries/backoff · timeouts · cancel    │  │
                    │  │ checkpoint + crash recovery            │  │
                    │  └───────────┬────────────────────────────┘  │
                    │  LogHub (pub/sub) ──▶ WebSocket + log_events │
                    └───────┬──────────────────────┬───────────────┘
                            │ SQL (async)          │ docker CLI / API
                    ┌───────▼────────┐   ┌─────────▼───────────────┐
                    │  PostgreSQL    │   │  Docker engine          │
                    │  users, runs,  │   │  one container per task │
                    │  task_runs,    │   │  isolated, resource-    │
                    │  logs, secrets │   │  limited, ephemeral     │
                    │  (ciphertext), │   └─────────────────────────┘
                    │  audit, scans  │
                    └────────────────┘
```

**Services**

| Service | Tech | Responsibility |
|---|---|---|
| `api` | Python 3.12+, FastAPI, SQLAlchemy 2 (async), asyncpg | All business logic, auth, scheduling, log fan-out |
| `db` | PostgreSQL 16 | System of record |
| `web` | React 19 + Vite, served by nginx | UI; nginx also reverse-proxies `/api` and `/ws` to `api` (no CORS in prod) |
| docker engine | host | Task isolation (containers) |

The executor runs **in-process** with the API (asyncio). This keeps v1
deployment simple while the `Runner` interface (`DockerRunner`,
`LocalSandboxRunner`) is the seam that a distributed executor would replace.

---

## 3. Data model

PostgreSQL, via SQLAlchemy 2.0 async. Schema is created idempotently at
startup (`Base.metadata.create_all`); production upgrades should adopt
Alembic (documented as a known limitation).

```
users            (id, username UK, password_hash, role, is_active, created_at)
projects         (id, name, slug UK, description, owner_id→users)
pipelines        (id, project_id→projects, name, yaml_def, version,
                  created_by→users, updated_at)
runs             (id, pipeline_id→pipelines, status, trigger,
                  created_by→users, started_at, finished_at, error)
task_runs        (id, run_id→runs, task_key, status, attempt,
                  started_at, finished_at, exit_code, duration_s, error)
log_events       (id, run_id→runs, task_key, seq, stream, text, ts)
secrets          (id, project_id→projects, name, ciphertext BLOB,
                  nonce BLOB, aad, created_by→users, created_at)
scan_reports     (id, project_id, run_id?, kind, sbom_json, findings_json, created_at)
audit_events     (id, ts, actor, action, target, outcome, detail)
```

Key invariants:

- `secrets.ciphertext` stores `nonce ‖ AES-GCM(ciphertext)`; the AAD binds
  `(project_id, name)` so a row cannot be moved to another project/name
  without detection.
- `task_runs.attempt` records the retry attempt that succeeded or last
  failed; `(run_id, task_key, attempt)` is unique.
- `runs.status ∈ {queued, running, succeeded, failed, cancelled}`;
  `task_runs.status ∈ {pending, running, succeeded, failed, skipped}`.

---

## 4. Pipeline definition (YAML schema)

```yaml
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: webapp-ci
spec:
  image: python:3.12-slim        # base image for every task container
  concurrency: 4                 # max tasks in parallel within this run
  timeoutSeconds: 600            # whole-run cap
  retry:
    maxAttempts: 3               # per-task attempts (1 = no retry)
    backoffSeconds: 2            # base for exponential backoff + jitter
  env:                           # plain env injected into every task
    CI: "true"
  secrets: [NPM_TOKEN, DOCKER_AUTH]   # names resolved from the project vault
  tasks:
    - key: checkout              # unique, [a-z0-9-]+
      needs: []                  # list of task keys (DAG edges)
      image: python:3.12-slim    # optional per-task override
      timeoutSeconds: 120        # optional per-task override
      retry: {maxAttempts: 2}    # optional per-task override
      run: |                     # shell script executed inside the container
        echo "workspace ready"
```

**Validation rules** (reject at save time and at trigger time):

1. `apiVersion` must be `forge/v1`, `kind` must be `Pipeline`.
2. Task keys unique, match `^[a-z][a-z0-9-]{0,30}$`.
3. `needs` reference existing keys; no self-dependency; **no cycles**
   (detected with DFS before scheduling).
4. `run` non-empty; sizes bounded (yaml ≤ 256 KiB, script ≤ 64 KiB).
5. Parsed with `yaml.safe_load` only (no arbitrary object construction).
6. Secret names must exist in the project vault at trigger time (else the
   run fails fast with a clear error).

The compiler produces a `DagGraph`: nodes (TaskSpec) + edges, plus a
**level assignment** (longest-path depth) used to report progress and to
run all tasks of level 0 concurrently, etc. The executor does not strictly
wait per level — a task starts the moment all its `needs` succeed — levels
are informational.

---

## 5. Execution semantics

### 5.1 Scheduling

- Trigger creates a `run` row (`queued`) and hands off to the executor.
- Executor loads the graph, creates `task_runs` rows (`pending`), then
  loops: ready set = pending tasks whose needs are all `succeeded`.
- Ready tasks are dispatched under two semaphores: per-run
  `concurrency` and global `FORGE_GLOBAL_CONCURRENCY`.
- Each dispatch spawns an asyncio task; results are folded back into the
  run state machine. A run finishes when all tasks are terminal; it fails
  fast on first task failure (after that task's retries are exhausted),
  marking remaining pending tasks `skipped`.

### 5.2 Retries and failure recovery

- Per task: up to `maxAttempts`. Between attempts: `backoff * 2^(attempt-1)`
  capped at 30 s, plus ±20% jitter. Each attempt gets a fresh `task_runs`
  row (attempt n) — full audit trail, no lost evidence.
- **Crash recovery**: on API startup, any run stuck in `queued/running`
  (previous process died) is swept: completed task_runs are preserved,
  unfinished ones are re-queued and the run is resumed from checkpoint.
  The run record keeps its identity; task history shows the gap.
- **Cancel**: cooperative — the executor sets a cancel flag, kills running
  containers (`docker stop`, SIGKILL after grace), marks run `cancelled`.

### 5.3 Task isolation (DockerRunner)

Each task executes as:

```
docker run --rm --name forge-task-<run>-<task>-<attempt>
  --network=<default|none>            # none when spec.networkIsolation: true
  --cpus=<cpu> --memory=<mem> --pids-limit=256
  --cap-drop=ALL --security-opt=no-new-privileges
  -v <workspace>:/work:rw             # only writable mount
  -w /work -e <injected env> <image> sh -c "<script>"
```

- Workspace: `<storage>/runs/<run_id>/task/<task_key>/` — created fresh per
  run, removed after retention window.
- Env injection order: spec `env` → resolved vault secrets → Forge metadata
  (`FORGE_RUN_ID`, `FORGE_TASK_KEY`, ...). Secret values are never echoed:
  the log reducer masks any occurrence of a resolved secret value in output.
- `LocalSandboxRunner` (dev/tests only): subprocess with `ulimit`-based
  limits and a stripped env; same interface, so the executor is identical.
  Selected via `FORGE_RUNNER=local`.

### 5.4 Real-time logs

- Runner captures stdout/stderr as line-delimited events.
- `LogHub` (in-process pub/sub keyed by run id) fans out to WebSocket
  subscribers (`/ws/runs/{run_id}`, auth-required) and persists batches to
  `log_events` (seq monotonic per task).
- Clients can also poll `GET /runs/{id}/logs?task=&since_seq=&limit=` for
  replay; WebSocket delivers `{run_id, task_key, seq, stream, text, ts}`.
- Backpressure: per-connection queue (bounded); slow clients get a
  `resync` hint and fall back to polling.

---

## 6. Security architecture

### 6.1 Authentication

- Passwords: PBKDF2-HMAC-SHA256, 310k iterations, per-user 16-byte salt,
  constant-time compare (stdlib only; no native dep on py3.14).
- Sessions: HS256 JWT access tokens (15 min TTL) with `sub`, `role`,
  `jti`, `exp`; algorithm is pinned (reject `none`/RS256 confusion);
  refresh tokens are opaque 256-bit strings stored hashed in DB with 7-day
  TTL and rotation on use.
- Login is rate-limited (per-IP token bucket) and every auth decision is
  written to `audit_events`.

### 6.2 RBAC

Permission matrix enforced by a `require_perm(...)` dependency on every
mutating route:

| Permission | admin | developer | viewer |
|---|---|---|---|
| user:manage | ✓ | | |
| project:write | ✓ | ✓ | |
| pipeline:write | ✓ | ✓ | |
| run:trigger | ✓ | ✓ | |
| run:cancel | ✓ | ✓ | ✓ |
| secret:write | ✓ | ✓ | |
| secret:read_meta | ✓ | ✓ | ✓ |
| scan:run | ✓ | ✓ | ✓ |
| pipeline:read / project:read / run:read | ✓ | ✓ | ✓ |

Object-level check: developers may only write projects they own (or that
are flagged shared); admin bypasses. Denials → 403 + audit event.

### 6.3 Secrets vault

- Master key: 32 bytes from `FORGE_MASTER_KEY` (env/secret file), never
  logged. `SecretVault.encrypt/decrypt` uses AES-256-GCM via `cryptography`,
  random 12-byte nonce per write, AAD = `f"{project_id}:{name}"`.
- API `GET` returns metadata only (name, created_at, length hint class);
  `PUT` accepts plaintext over TLS and stores only ciphertext.
- At run time, values are decrypted into the runner env and the log
  reducer masks them. Tampered ciphertext fails GCM auth → 500-class error,
  audit-logged.

### 6.4 API hardening

- Pydantic validation on every body/query; bounded page sizes; strict CORS
  allowlist; security headers (nosniff, frame-deny) middleware; request-id
  propagation; errors return structured JSON without stack traces.
- YAML parsed with `safe_load`; all SQL via SQLAlchemy Core/ORM (no string
  interpolation of user input); container names/keys validated before use
  in docker argv (no shell interpolation — argv list form only).

### 6.5 Scanning & SBOM

- **SBOM**: CycloneDX 1.5 JSON built from the project workspace — component
  inventory (path, sha256, size), dependencies parsed from
  `requirements.txt` / `package.json` / lockfiles, with PURLs where
  resolvable. Stored in `scan_reports.sbom_json`.
- **Scanner** (built-in ruleset, deterministic, no external service):
  secret patterns in scripts/defs (high-entropy tokens, private keys),
  dangerous pipeline constructs (`privileged`, `docker.sock` mounts,
  `curl | sh`), insecure deps version pins against a bundled advisory
  sample, YAML schema violations. External engines (trivy/syft/grype) are
  used when present on the host and merged into the report; absence is
  reported honestly, not faked.

---

## 7. Observability (OpenTelemetry)

- `opentelemetry-sdk` + `FastAPIInstrumentor`; when
  `OTEL_EXPORTER_OTLP_ENDPOINT` is set, traces export via OTLP/HTTP,
  otherwise the SDK runs in no-op-ish local mode (spans recorded, not
  exported) — zero-cost in dev.
- Custom spans: `pipeline.trigger`, `dag.schedule`, `task.execute`
  (attributes: run id, task key, attempt, image), `vault.decrypt`,
  `scan.run`. Trace context propagates run→task so a single trace covers
  one pipeline execution end-to-end.
- `/api/v1/system/metrics` exposes run/task counters and executor gauge
  state for dashboards without a Prometheus dependency.

---

## 8. Frontend

React 19 + Vite, no UI framework dependency (hand-rolled CSS with theme
tokens), hash-free client router (small, dependency-free):

- **Login** → stores JWT in memory (not localStorage), auto-refresh.
- **Dashboard**: projects, recent runs, statuses, system health.
- **Pipeline editor**: YAML textarea with client-side structural hints,
  server-side validation on save (`POST /pipelines/{id}/validate`).
- **Run view**: DAG rendered as an SVG graph (nodes colored by status),
  live log tail over WebSocket with stream tabs per task, cancel/resume/
  retry controls, attempt history.
- **Secrets**: list/create/update; plaintext accepted once, never shown
  again.
- **Users** (admin): create, role change, disable.
- nginx serves the built bundle and proxies `/api` + `/ws` to the API.

---

## 9. Deployment

`docker compose up --build` starts: `db` (postgres:16-alpine, healthcheck
gated), `api` (uvicorn, healthcheck `/healthz`, depends_on db healthy),
`web` (nginx:alpine + built SPA, port 8080). Configuration entirely via
`.env` (see `.env.example`). Volumes: `pgdata`, `forge-data` (workspaces).
The API container needs the Docker engine for `DockerRunner`; in
rootless/single-host setups mount the socket read-write and run the api
container with the `docker` group, or set `FORGE_RUNNER=local` for
sandboxed-subprocess mode (documented tradeoff).

---

## 10. Testing strategy

- **Unit** (pytest, no DB/network): DAG compile + cycle detection, YAML
  validation rules, retry backoff math, crypto vault round-trip + tamper
  detection, PBKDF2/JWT helpers, RBAC matrix, scanner rules, SBOM builder.
- **Integration** (pytest + httpx ASGITransport, SQLite via `aiosqlite`,
  `LocalSandboxRunner`): bootstrap admin → full lifecycle — create user,
  login, project, pipeline, validate, trigger, poll logs to success,
  flaky-task retry path, cancel, crash-recovery resume, RBAC denials,
  secrets CRUD + masking, SBOM/scan.
- Coverage gate: every executor state transition and every 4xx path has a
  test. `pytest -q` is the CI gate; `bandit -r app` and `pip-audit` are
  security gates (see `docs/SECURITY.md`).

---

## 11. Known limitations (honest list)

1. No Alembic migrations yet (create_all at boot; fine for v1 single node).
2. Executor is single-process; global concurrency cap is in-process only.
3. No SCM integration; workspaces are provisioned manually or by future
   adapters.
4. `LocalSandboxRunner` is *not* a security boundary — dev/tests only.
5. Bundled advisory list in the scanner is a sample, not a full feed;
   wire trivy/grype for real coverage.