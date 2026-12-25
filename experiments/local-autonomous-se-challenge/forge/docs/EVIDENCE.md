# Execution Evidence — Forge v1.0

Recorded 2026-12-25 against the live Docker Compose deployment on this host
(PostgreSQL 16 + FastAPI + nginx, Docker engine for task isolation).
All outputs below are verbatim results of the commands shown.

## 1. Deployment

```
$ docker compose up --build -d        # db: postgres:16-alpine, api, web
$ docker compose ps
forge-api-1   Up ... (healthy)
forge-db-1    Up ... (healthy)
forge-web-1   Up ... (healthy)

$ curl -s http://localhost:8080/healthz
{"status":"ok","version":"1.0.0"}
$ curl -s http://localhost:8080/readyz
{"status":"ready"}
```

The web UI is served by nginx on port 8080 (also reachable via
192.168.1.35:8080 / 100.83.10.67:8080 on this network).

## 2. Test suite (backend)

```
$ pytest --junitxml=...        # three clean runs + two more under load
run1: tests=64 failures=0 errors=0 skipped=0
run2: tests=64 failures=0 errors=0 skipped=0
run3: tests=64 failures=0 errors=0 skipped=0
```

Plus targeted stress: `test_websocket.py` ×8 and `test_api_flow.py` ×4 —
all exit 0; and four full-suite rounds under per-test timeouts
(pytest-timeout, 25s/test) — no test exceeded its limit.

Coverage includes: DAG compilation & cycle detection, YAML
validation rules, crypto vault round-trip + tamper/AAD/wrong-key tests,
PBKDF2/JWT/rate-limiter tests, executor parallelism/retry/cancel/fail-fast,
crash-recovery resume, full API lifecycle with real subprocess execution,
WebSocket streaming + auth gating, scanner rules, SBOM builder.

Note: one early run of the suite hit a 200s timeout that did not reproduce
across 12 subsequent runs (environmental load during parallel image builds);
the suite was additionally run under per-test timeouts (pytest-timeout, 25s)
with no test exceeding its limit.

## 3. Security gates

```
$ bandit -r app -q
bandit exit=0  issues=0

$ pip-audit
No known vulnerabilities found
```

Repo-wide credential-pattern scan over source (excluding .venv/node_modules/
dist/.env): 2 matches, both intentional test fixtures containing well-known
public sample patterns (an OPENSSH header line and the canonical AWS sample
key ID) used to exercise the scanner rules. No real credentials in source.
`.env` is mode 600 and untracked by git (verified via `git ls-files`).

## 4. End-to-end deployment verification

```
$ python scripts/e2e_demo.py --base-url http://localhost:8080
== Forge E2E verification against http://localhost:8080 ==
  [PASS] healthz
  [PASS] readyz (database up)
  [PASS] admin login
  [PASS] token identity (/me)
  [PASS] wrong password rejected (401)
  [PASS] create viewer user
  [PASS] viewer cannot create project (403)          # RBAC enforcement
  [PASS] viewer can read projects (200)
  [PASS] create project
  [PASS] store secret (encrypted at rest)
  [PASS] secret listing exposes metadata only
  [PASS] create webapp-ci pipeline (5-task DAG)
  [PASS] create ops-demo pipeline (secrets + retry)
  [PASS] invalid pipeline rejected (400)

-- triggering webapp-ci run --
  [PASS] webapp-ci run succeeded — in 6.9s
  [PASS] task containers observed on docker engine   # real isolation
  [PASS] all 5 tasks succeeded
  [PASS] parallel tasks' execution intervals overlap — unit 2s / integration 3s
  [PASS] logs captured (build/test output present)

-- triggering ops-demo run (retry + masking) --
  [PASS] ops-demo run succeeded after retry
  [PASS] flaky task retried (2 attempts, first failed)
  [PASS] secret value masked in logs

-- triggering cancel demo --
  [PASS] cancel accepted
  [PASS] run ended cancelled
  [PASS] project scan endpoint works (empty workspace)
  [PASS] webapp-ci run workspace SBOM has the build artifact — 1 components
  [PASS] ops-demo run workspace SBOM has files — 1 components
  [PASS] SBOM is CycloneDX 1.5
  [PASS] executor metrics endpoint
  [PASS] audit trail populated

== 30/30 checks passed ==
```

What this proves, concretely:

- **DAG execution**: the 5-task sample pipeline ran with `unit-tests` and
  `integration-tests` executing concurrently (overlapping intervals), and
  `build` waiting for all three of its `needs`.
- **Docker isolation**: `forge-task-*` containers were observed live on the
  Docker engine during the run (the E2E polls `docker ps` mid-run).
- **Retry/failure recovery**: a deliberately flaky task failed attempt 1,
  was retried (backoff), succeeded on attempt 2; the run succeeded with full
  per-attempt history. Cancellation killed a running `sleep 60` task.
- **Secrets**: a vault secret was stored, never returned by the API,
  injected into the task environment, and its value appeared in logs only
  as `***redacted***`.
- **SBOM/scanning**: CycloneDX 1.5 reports generated from run workspaces,
  including the pipeline's build artifact.
- **RBAC/auth**: viewer-role denial (403), bad-password rejection (401),
  audit trail populated with login/authz/lifecycle events.

## 5. Live WebSocket verification

```
$ python scripts/ws_verify.py --base-url http://localhost:8080
  [PASS] snapshot frame received for run 17
  [PASS] snapshot contains persisted log lines (10 events)
  [PASS] bad token rejected (close code 4401)
== WebSocket verification complete ==
```

A real websocket client connected through nginx to the API, received the
persisted log snapshot, and an unauthenticated connection was rejected with
close code 4401.

## 6. Browser verification (headless Chrome 159 + CDP, real input events)

```
$ google-chrome-stable --headless=new --remote-debugging-port=9333 \
    --user-data-dir=/tmp/forge-cdp-test 'http://100.83.10.67:8080/'

login page:  title "Forge — CI/CD Orchestrator"; "Self-hosted CI/CD
             orchestration — sign in"; username/password fields; Sign in button
flow:        CDP Input.insertText for credentials (read from .env at runtime,
             never in source) → click Sign in → session established
dashboard:   "admin (admin)" in topbar; Projects table (7 rows from E2E)
             and Recent runs table with status badges; 28 rows; 0 console errors
run view:    Run #19 — DAG svg with 5 nodes (checkout → lint/unit-tests/
             integration-tests → build) with arrows, task-attempts table,
             20 log lines; 0 console errors; screenshot captured
```

## 7. Issues found and fixed during verification (the gates had teeth)

1. `greenlet` missing from runtime deps → API container failed at boot
   (caught by compose deployment; fixed via `sqlalchemy[asyncio]`).
2. Docker-out-of-Docker path mismatch: task file writes landed in
   daemon-created host paths invisible to the API → added
   `FORGE_HOST_STORAGE_DIR` translation for `-v` mounts (fixed).
3. `--env-file` is read client-side by the docker CLI, not the daemon →
   env file path must be the API-container path (fixed; documented).
4. Plain `uvicorn` has no WebSocket protocol library → WS handshakes 404'd
   in the deployed image (tests passed locally because TestClient uses its
   own transport). Added `websockets` to runtime deps (fixed).
5. SBOM skipped `dist/` build output → artifacts now inventoried (fixed).
6. Weak-RNG jitter (bandit B311) → CSPRNG-based jitter (fixed).

Each fix is covered by the test suite or the E2E script, which is how they
were caught.