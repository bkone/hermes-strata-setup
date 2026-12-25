# Forge API Reference (v1)

Base path: `/api/v1` (proxied by nginx in the compose deployment).
All responses are JSON. Errors use `{"detail": ...}` (validation errors for
pipelines add `"errors": [...]`). Auth: `Authorization: Bearer <access-token>`
(HS256 JWT, 15 min TTL); WebSocket log streams use `?token=<token>

## Health (unauthenticated)

| Method | Path | Notes |
|---|---|---|
| GET | `/healthz` | liveness |
| GET | `/readyz` | readiness (database check) |

## Auth

| Method | Path | Notes |
|---|---|---|
| POST | `/api/v1/auth/login` | `{username, password}` → `{access_token, refresh_token, expires_in}`. Rate-limited per IP (10/min). 429 on excess. |
| POST | `/api/v1/auth/refresh` | `{refresh_token}` → new pair; refresh tokens rotate (old one dies on use). |
| GET | `/api/v1/auth/me` | current user. |
| POST | `/api/v1/auth/logout?token=<refresh-token>` | revokes a refresh token. |

## Users (permission `user:manage` — admin only)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/users` | list. |
| POST | `/api/v1/users` | `{username, password (≥10 chars), role}`. |
| PATCH | `/api/v1/users/{id}` | `{role?, is_active?}`; refuses self-disable and removal of the last admin. |
| DELETE | `/api/v1/users/{id}` | soft-disable. |

## Projects (`project:read` any authenticated; `project:write` admin/owner)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/projects` | list. |
| POST | `/api/v1/projects` | `{name, description?}`; slug auto-generated + deduped. |
| GET | `/api/v1/projects/{id}` | detail. |
| PATCH | `/api/v1/projects/{id}` | owner/admin only. |
| DELETE | `/api/v1/projects/{id}` | cascades pipelines/runs/secrets. |

## Pipelines (`pipeline:read`; `pipeline:write` admin/owner)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/projects/{pid}/pipelines` | list. |
| POST | `/api/v1/projects/{pid}/pipelines` | `{name, yaml_def}`; 400 with `errors[]` if invalid. |
| GET | `/api/v1/pipelines/{id}` | detail (includes `yaml_def`). |
| PUT | `/api/v1/pipelines/{id}` | revalidates; bumps `version`. |
| POST | `/api/v1/pipelines/{id}/validate` | validates stored YAML → `{ok, errors}`. |
| DELETE | `/api/v1/pipelines/{id}` | |

## Runs (`run:trigger` admin/owner; `run:read` any; `run:cancel` any role)

| Method | Path | Notes |
|---|---|---|
| POST | `/api/v1/pipelines/{id}/runs` | trigger; revalidates YAML, checks vault secrets exist. Body optional (`{trigger?}`). |
| GET | `/api/v1/runs` | filters: `project_id`, `status`, `limit` (≤200). |
| GET | `/api/v1/runs/{id}` | run + all `task_runs` (per attempt). |
| POST | `/api/v1/runs/{id}/cancel` | cooperative cancel; kills running containers. 409 if already terminal. |
| POST | `/api/v1/runs/{id}/resume` | failure recovery: re-executes from checkpoint, preserving succeeded tasks. |

## Logs

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/runs/{id}/logs` | `task_key?`, `since_seq?`, `limit` (≤2000). Ordered by task, seq. |
| WS | `/ws/runs/{id}?token=<token>` | sends `{"type":"snapshot","events":[...]}` (last 200 lines) then live `{"type":"log",...}` frames; `{"type":"resync"}` if the consumer falls behind. Close codes: 4401 bad token, 4403 no permission, 4404 no such run. |

Log event shape: `{task_key, seq, stream (stdout|stderr|system), text, ts}`.
Secret values appearing in output are replaced with `***redacted***`.

## Secrets vault (`secret:read_meta` any; `secret:write` admin/owner)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/projects/{pid}/secrets` | metadata only — never value material. |
| POST | `/api/v1/projects/{pid}/secrets` | `{name (UPPER_SNAKE), value}`; stored AES-256-GCM, AAD-bound. |
| PUT | `/api/v1/projects/{pid}/secrets/{name}` | upsert (path name must match body). |
| DELETE | `/api/v1/projects/{pid}/secrets/{name}` | |

## Scanning & SBOM (`scan:run`)

| Method | Path | Notes |
|---|---|---|
| POST | `/api/v1/projects/{pid}/scan` | builds CycloneDX 1.5 SBOM of the project workspace + runs the scanner; returns component/finding counts + engine status. |
| POST | `/api/v1/runs/{id}/scan` | same, against the retained run workspace. |
| GET | `/api/v1/projects/{pid}/scans` | report list. |
| GET | `/api/v1/scans/{id}` | full SBOM JSON + findings. |

## System

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/system/metrics` | executor counters + active runs + runner name (any authenticated). |
| GET | `/api/v1/system/audit` | audit trail (permission `audit:read` — admin). |

## Pipeline YAML schema (validation rules)

- `apiVersion: forge/v1`, `kind: Pipeline`, `metadata.name` (≤64 chars).
- `spec.image` (default `python:3.12-slim`), `spec.concurrency` (1–64),
  `spec.timeoutSeconds` (>0), `spec.retry {maxAttempts ≥1, backoffSeconds}`,
  `spec.env` (string map), `spec.secrets` (`^[A-Z][A-Z0-9_]{0,62}$`),
  `spec.networkIsolation` (bool).
- `spec.tasks[]`: unique `key` matching `^[a-z][a-z0-9-]{0,30}$`, non-empty
  `run` (≤64 KiB), `needs: [existing keys]` (no self-refs, **no cycles**),
  optional per-task `image`/`timeoutSeconds`/`retry`/`networkIsolation`.
- Whole document ≤256 KiB; parsed with `yaml.safe_load` only.

## Run/task state machines

- run: `queued → running → succeeded | failed | cancelled`
- task: `pending → running → succeeded | failed | skipped`
- each attempt gets its own `task_runs` row (`(run_id, task_key, attempt)`
  unique); retries append rows, never overwrite.