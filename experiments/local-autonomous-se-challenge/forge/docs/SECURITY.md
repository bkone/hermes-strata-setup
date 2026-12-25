# Security Review — Forge v1.0

Scope: full self-review of the implementation (backend, frontend,
deployment), performed after the test suite went green. Method: automated
tooling (bandit, pip-audit) + manual audit against the checklist below.
Every finding was fixed or explicitly accepted; fixes are noted inline.

## Automated gates

| Tool | Result |
|---|---|
| `bandit -r app` | **0 issues** (initially 1 Low: weak-RNG jitter → fixed) |
| `pip-audit` | **No known vulnerabilities** across the dependency tree |
| `pytest` (49 tests) | all passing, incl. crypto tamper tests and RBAC denial tests |

## Findings and fixes

### F1 — Weak RNG in retry jitter (bandit B311, Low) — FIXED
`compute_backoff` used `random.uniform` for jitter. Replaced with a
`secrets`-based CSPRNG draw (0.80–1.20 in 1% steps). Jitter only needs
dispersion; using the CSPRNG removes the finding and any side-channel
concern around timing predictability.

### F2 — Silent log-pump failures (observability gap) — FIXED
The subprocess log pump used `gather(..., return_exceptions=True)` and
discarded exceptions — this silently swallowed a real bug during
development (task stdout never reached the log stream). Pump exceptions
are now logged as warnings. (The underlying argument-mismatch bug was
fixed and is covered by integration tests asserting log content.)

### F3 — Missing greenlet in runtime deps (availability) — FIXED
`sqlalchemy` async requires `greenlet`; the container image failed at
boot. requirements.txt now uses `sqlalchemy[asyncio]`. Found by the
compose deployment itself — evidence that the E2E gate has teeth.

### F4 — SQLite/Postgres datetime comparison (correctness) — FIXED
Naive datetimes read back from SQLite compared against aware UTC raised
`TypeError` on refresh-token expiry checks. Added `ensure_utc()`
normalization; covered by tests.

### F5 — BigInteger autoincrement on SQLite — FIXED (portability)
`BigInteger` primary keys do not autoincrement on SQLite (not a rowid
alias), breaking all test writes. IDs are now `Integer` (adequate to
2.1B rows; works identically on PostgreSQL).

## Manual audit checklist

### Authentication & sessions
- [x] Passwords: PBKDF2-HMAC-SHA256, **310k iterations**, 16-byte random
      salt per user, `hmac.compare_digest` verification. Unknown/legacy
      schemes rejected. (No native `bcrypt` dependency — deliberate, for
      py3.14 wheel safety; PBKDF2-310k is the OWASP-recommended baseline.)
- [x] JWT: **HS256 algorithm pinned** at decode (`algorithms=["HS256"]`);
      `none`/RS256 confusion impossible. `sub`, `role`, `jti`, `iat`, `exp`;
      15-min TTL. Expired/tampered/wrong-key tokens → 401 (tested).
- [x] Refresh tokens: 256-bit random, stored **SHA-256 hashed**, single-use
      with rotation on refresh, expiry enforced (tested: reuse after
      rotation → 401).
- [x] Login rate limiting: per-IP fixed window, 10/min, 429 on excess
      (tested); limiter resets on success.
- [x] User enumeration: login returns an identical 401 for unknown user
      and wrong password (same code path, same message).

### Authorization (RBAC)
- [x] Permission matrix enforced by dependency on **every** mutating route;
      denials → 403 **and** an `audit_events` row (tested for viewer
      creating projects/users).
- [x] Object-level checks: developers may only write projects they own
      (admin bypasses); tested (developer PATCHing admin's project → 403).
- [x] Safety rails: cannot disable own account; cannot remove the last
      active admin (tested → 400).
- [x] WebSocket endpoints authenticate via the same JWT path and check
      `run:read` (close codes 4401/4403 tested).

### Secrets vault
- [x] AES-256-GCM via `cryptography`; random 12-byte nonce per write.
- [x] **AAD binds (project_id, name)** — moving or renaming a row fails
      decryption (tested). Tampered ciphertext fails GCM auth (tested).
      Wrong master key fails (tested).
- [x] API never returns value material: listing exposes id/name/created_at
      only (tested: plaintext absent from response bytes).
- [x] Plaintext exists only in the runner's process env; passed via
      `--env-file` (not argv — keeps values out of `docker inspect`/`ps`);
      env file chmod 600 and deleted after the run.
- [x] **Log masking**: any occurrence of a resolved secret value (≥8 chars)
      in task output is replaced with `***redacted***` before hub publish
      and DB persistence (tested end-to-end).
- [x] Startup fail-fast: the container deployment refuses to boot without
      a valid master key / JWT secret (no silent ephemeral fallback in
      compose; dev-only ephemeral fallback logs a loud warning).

### Injection & input handling
- [x] SQL: 100% SQLAlchemy Core/ORM parameterization; no string-built
      queries anywhere (grep-verified).
- [x] YAML: `yaml.safe_load` only; arbitrary object construction
      (`!!python/...`) rejected (tested).
- [x] Docker argv: **list form** (`create_subprocess_exec`), never
      `shell=True`; task keys are regex-validated before appearing in
      container names; no user input reaches a shell on the host.
- [x] Path handling: workspaces are derived from integer IDs and
      validated task keys; no user-supplied paths.
- [x] Pydantic validation + size bounds on every request body/query;
      pagination capped (≤2000 logs, ≤200 runs, ≤50 scans).
- [x] Error responses never include stack traces or internal paths
      (generic 500 handler; PipelineError/VaultError handled explicitly).

### Container isolation (task execution)
- [x] `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`,
      `--pids-limit=512`, `--cpus`, `--memory` caps.
- [x] Workspace is the **only** writable mount; `-w /work`.
- [x] Optional `--network none` per task/run (`networkIsolation`).
- [x] No `--privileged`, no host namespaces (scanner flags pipelines that
      attempt them: `dangerous.privileged`, `dangerous.host-namespace`,
      `dangerous.docker-sock` rules).
- [x] Containers are `--rm` and named `forge-task-<run>-<task>-<attempt>`;
      cancellation stops them (`docker stop -t 5`) and the local runner
      terminates its subprocess.
- [x] Accepted risk (documented): the API container mounts the Docker
      socket and runs as root *inside the container*. This is the standard
      Docker-out-of-Docker CI pattern; the alternative (`FORGE_RUNNER=local`)
      is documented as non-isolating. See DEPLOYMENT.md.

### Transport & headers
- [x] Security headers middleware: `X-Content-Type-Options: nosniff`,
      `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, plus
      `X-Request-ID` propagation. nginx repeats nosniff/frame-deny for the
      SPA.
- [x] CORS: explicit origin allowlist from config (no wildcard); prod uses
      the nginx same-origin proxy, so CORS is not even exercised.
- [x] TLS termination is delegated to the deployer (nginx config shown;
      reverse-proxy/TLS is environment-specific — documented).

### Frontend
- [x] Tokens kept **in memory only** (no localStorage); auto-refresh on 401
      with rotation; logout clears state.
- [x] No `dangerouslySetInnerHTML`, no eval; pipeline YAML is rendered as
      text in a textarea; log lines rendered as text nodes (no HTML
      injection from task output).
- [x] No secrets in frontend code or build artifacts.

### Audit & observability
- [x] Every auth decision, authz denial, and lifecycle mutation (user,
      project, pipeline, run trigger/cancel/resume, secret create/update/
      delete, bootstrap) writes an `audit_events` row; admin-only read
      endpoint.
- [x] OTel spans for trigger/schedule/task execution; trace context
      propagates run→task.

## Residual risks (accepted, documented)

1. **Docker socket mount** in the api container (see above). Mitigation
   options documented; for high-assurance environments, run tasks on
   dedicated worker nodes via a future distributed executor.
2. **Bundled scanner ruleset** is indicative, not a comprehensive advisory
   feed. trivy/syft integration is implemented and merged when present;
   absence is reported honestly in scan results.
3. **No Alembic migrations** yet — schema upgrades need manual care.
4. **Single-process executor** — global concurrency caps are in-process;
   horizontal API scaling would need an external queue (interface-ready).
5. PBKDF2 (not argon2id/bcrypt) chosen for dependency-safety on the
   target runtime; iteration count meets the OWASP baseline. Revisit if
   the runtime constraint disappears.

## Verification evidence

- `bandit -r app` → 0 issues (post-fix).
- `pip-audit` → "No known vulnerabilities found".
- `pytest` → 49/49 passing (includes tamper, RBAC, masking, recovery tests).
- `scripts/e2e_demo.py` against the live compose deployment → see
  `docs/EVIDENCE.md` for the recorded run.