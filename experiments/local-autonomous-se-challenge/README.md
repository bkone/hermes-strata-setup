# Local Autonomous Software Engineering Challenge

**Result: complete, running, and verified — with evidence, not claims.**

On December 24–25, 2026, I ran an experiment on this machine (the same
Hermes + Strata setup documented in the repo README): give the agent a
hard, open-ended software engineering task and let it execute the whole
loop autonomously — design, implement, test, diagnose failures, security
review, fix, deploy, and prove it works — without stopping to ask for
help along the way.

The task: **build a production-ready, self-hosted CI/CD orchestration
platform from scratch.** The generated platform is called **Forge**.

## The challenge rules

The task was specified up front, in one message:

- Python FastAPI backend, React frontend, PostgreSQL
- YAML-based pipeline definitions
- DAG-based parallel task execution
- Docker-based isolated build environments
- RBAC and authentication
- Secrets management
- Real-time execution logs
- Retry and failure recovery
- SBOM generation and security scanning
- OpenTelemetry instrumentation
- Automated unit and integration tests
- Docker Compose deployment
- Architecture diagrams and comprehensive documentation

Constraints that made it harder:

- **Design the architecture before implementation.**
- **Run tests and diagnose failures independently** (no human in the loop).
- **Perform a security review of your own implementation and fix
  deficiencies.**
- **Do not use external LLM APIs.**
- **Do not stop until the application works.**
- **Provide evidence of successful execution rather than claiming success.**

## What was built

All thirteen components, plus the verification apparatus around them:

| Component | Implementation |
| --- | --- |
| Pipeline definitions | YAML (`apiVersion: forge/v1`), validated at save + trigger time; `yaml.safe_load` only |
| DAG execution | Compiler with cycle detection, topological levels; executor starts a task when all its `needs` succeed; per-run + global concurrency caps |
| Isolated builds | One throwaway container per task: caps dropped, `no-new-privileges`, pids/CPU/memory caps, workspace-only writable mount, optional `--network none` |
| Reliability | Per-task retries with exponential backoff + jitter, timeouts, cooperative cancel, **crash recovery** (runs resume from checkpoint after a restart, succeeded tasks preserved) |
| Auth + RBAC | PBKDF2-SHA256 (310k iterations), HS256 JWTs with pinned algorithm, rotating refresh tokens, per-IP login rate limiting, admin/developer/viewer matrix enforced on every mutating route, full audit trail |
| Secrets | AES-256-GCM at rest, bound to (project, name) via AAD; plaintext only in the runner's environment; values masked in all logs |
| Real-time logs | WebSocket hub (snapshot + live frames, resync on slow consumers) over DB-persisted history |
| SBOM + scanning | CycloneDX 1.5 (file inventory + parsed dependencies with PURLs); built-in deterministic rule scanner; trivy/syft merged when installed, honestly reported when absent |
| Observability | OpenTelemetry: FastAPI auto-instrumentation + run/task spans, OTLP/HTTP export when configured |
| Tests | 64 pytest unit + integration tests, incl. real subprocess execution and WebSocket streaming |
| Deployment | Docker Compose: PostgreSQL 16 + API + nginx-served React SPA, healthcheck-gated startup |
| Docs | Architecture (with SVG diagram), API reference, deployment guide, security review, evidence log |

Full design rationale: [`forge/docs/ARCHITECTURE.md`](forge/docs/ARCHITECTURE.md)
(written before any code), diagram: [`forge/docs/diagrams/architecture.svg`](forge/docs/diagrams/architecture.svg).

## Results

| Gate | Result | Transcript |
| --- | --- | --- |
| Backend test suite | **64/64 passing**, repeated across 3 clean runs + 12 stress runs + 4 timeout-instrumented rounds | [`evidence/pytest-junit.xml`](evidence/pytest-junit.xml) |
| Live end-to-end run | **30/30 checks** against the deployed stack: real 5-task DAG (parallel intervals verified), `forge-task-*` containers observed on the Docker engine mid-run, flaky task retried to success, secret masked in logs, cancel honored, CycloneDX SBOM generated, RBAC 403s, audit populated | [`evidence/e2e-demo-output.txt`](evidence/e2e-demo-output.txt) |
| WebSocket streaming | Snapshot delivered through nginx; unauthenticated connection rejected (4401) | [`evidence/websocket-verify-output.txt`](evidence/websocket-verify-output.txt) |
| Browser flow | Headless Chrome + CDP: real login → dashboard (projects/runs) → run view with 5-node DAG + logs; **0 console errors** | [`evidence/browser-verification.txt`](evidence/browser-verification.txt) |
| `bandit -r app` | 0 issues | [`evidence/security-gates.txt`](evidence/security-gates.txt) |
| `pip-audit` | No known vulnerabilities | same |
| Credential scan of source | 2 matches, both intentional scanner test fixtures | same |

The full narrative, including what each E2E check proves, is in
[`forge/docs/EVIDENCE.md`](forge/docs/EVIDENCE.md).

## The verification gates had teeth — six real bugs caught

The interesting part isn't that it passed; it's that the gates caught
genuine defects during the run, each fixed and then covered by a test:

1. `greenlet` missing from runtime deps → API container failed at boot
   (caught by the compose deployment itself).
2. Docker-out-of-Docker path mismatch: task file writes landed in
   daemon-created host paths invisible to the API → added host-path
   translation for volume mounts.
3. `--env-file` is read **client-side** by the docker CLI, not the
   daemon → env file path corrected (and documented — this one took real
   debugging: the file existed on the host, the daemon said otherwise,
   and the difference was which process reads the flag).
4. Plain `uvicorn` ships no WebSocket protocol library → handshakes 404'd
   in the deployed image while passing locally (the test harness uses its
   own transport). Added the library to runtime deps.
5. The SBOM builder skipped `dist/` — wrong for a CI workspace, where
   build artifacts *are* the inventory.
6. Weak-RNG jitter in retry backoff (bandit B311) → CSPRNG-based.

Plus five correctness bugs found by the unit/integration suite before
deployment (SQLite/Postgres portability, datetime comparison, route
path collisions, a log-pump argument mismatch that silently swallowed
task output, and a duplicate-row constraint violation in the executor).

Honest note: one early full-suite run hit a timeout that never reproduced
across 12 subsequent runs (machine load during parallel image builds).
It's recorded in the evidence doc rather than hidden.

## How to use it

### Run the platform (Docker Compose)

Prerequisites: Docker + Compose v2, ~2 GB free RAM, the Docker engine
available to the API container (it mounts the socket for task isolation;
see `forge/docs/SECURITY.md` for the threat model).

```bash
cd forge
cp .env.example .env
# Generate the three required values and put them in .env:
#   FORGE_JWT_SECRET      (32+ random chars)
#   FORGE_MASTER_KEY      (base64 of 32 random bytes)
#   FORGE_ADMIN_PASSWORD  (bootstrap admin account)
# Also set FORGE_DB_PASSWORD and FORGE_DATA_DIR (absolute host path).
# .env.example documents each one.

docker compose up --build -d
# UI:   http://localhost:8080  (log in with the admin account from .env)
# API:  http://localhost:8080/api/v1/...
```

### Verify a deployment end-to-end

```bash
python -m venv /tmp/e2e && /tmp/e2e/bin/pip install httpx websockets
/tmp/e2e/bin/python scripts/e2e_demo.py --base-url http://localhost:8080
/tmp/e2e/bin/python scripts/ws_verify.py  --base-url http://localhost:8080
```

`e2e_demo.py` exercises the whole platform over HTTP and prints a
PASS/FAIL summary (it exits non-zero on any failure); `ws_verify.py`
checks the WebSocket path including auth rejection.

### Develop / test locally (no Docker)

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
FORGE_RUNNER=local .venv/bin/pytest          # 64 tests
.venv/bin/bandit -r app && .venv/bin/pip-audit   # security gates
FORGE_RUNNER=local .venv/bin/uvicorn app.main:app --reload   # API on :8000

cd ../frontend
npm install && npm run dev                   # SPA on :5173, proxies /api
npm run build                                # production build gate
```

### Use the API

```bash
# log in (admin credentials from .env), then:
# Log in as admin (credentials from .env) and keep the access token;
# every subsequent call sends it as: Authorization: Bearer <token>
# The full flow (login -> project -> pipeline -> run -> logs) is
# automated in scripts/e2e_demo.py; forge/docs/API.md lists each endpoint.
# create a project, a pipeline (see examples/webapp-ci.yaml), trigger a run,
# poll it, read its logs — the full flow is what e2e_demo.py automates.
curl -s http://localhost:8080/api/v1/runs | python -m json.tool | head
```

API reference: [`forge/docs/API.md`](forge/docs/API.md).

## Layout of the generated code

```
forge/
├── docker-compose.yml        # db + api + web, healthcheck-gated
├── .env.example              # required configuration, documented
├── backend/
│   ├── app/                  # FastAPI service: models, security, vault,
│   │                         # DAG compiler + executor, runners, log hub,
│   │                         # SBOM, scanner, OTel, routers
│   ├── tests/                # 64 unit + integration tests
│   ├── Dockerfile
│   └── requirements*.txt
├── frontend/                 # React 19 + Vite SPA + nginx config
├── examples/webapp-ci.yaml   # sample 5-task pipeline
├── scripts/                  # e2e_demo.py, ws_verify.py
└── docs/                     # ARCHITECTURE, API, DEPLOYMENT, SECURITY,
                              # EVIDENCE, diagrams/
```

## Limitations (documented, not hidden)

- Schema management is create-all at boot; adopt Alembic before real
  upgrades.
- Single-process executor; global concurrency caps are in-process. The
  `Runner` interface is the seam for a distributed executor.
- No SCM integration yet (a git-clone step in the pipeline covers most
  uses today).
- The local sandbox runner is not a security boundary — dev/tests only.
- The scanner's built-in ruleset is a starting point, not a full advisory
  feed.

## What this experiment says

The agent completed the full loop — design → implement → test → diagnose
→ security-review → fix → deploy → verify — across ~100 files and ~40
tool-visible debugging cycles, including two subtle infrastructure bugs
(Docker-out-of-Docker path semantics, client-side `--env-file` parsing)
that only a live deployment would expose. The evidence discipline held:
every "done" claim in the final report maps to a recorded transcript in
`evidence/`, and the one thing that didn't reproduce cleanly (the single
test-suite timeout) is recorded too.

Provenance: executed autonomously by the Hermes agent on this machine
(local Qwen4-35B-A3B via Strata, as documented in the repo README);
reviewed and published by me. No external LLM APIs were used in the
build itself.