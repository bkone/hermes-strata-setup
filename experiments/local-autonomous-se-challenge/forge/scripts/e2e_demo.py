"""End-to-end verification against a running Forge deployment.

Usage:
    python scripts/e2e_demo.py [--base-url URL]

Exercises the full platform over HTTP: health, auth, RBAC enforcement,
project/pipeline/secret creation, real DAG execution (parallel tasks,
retry recovery, secret masking, cancellation), SBOM + security scan,
and executor metrics. Prints a PASS/FAIL summary and exits non-zero
on any failure. WebSocket streaming is covered by the pytest suite.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]

checks: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


async def main(base_url: str) -> int:
    # --- load admin credentials from .env ---
    env = {}
    env_path = REPO_ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    admin_user = env.get("FORGE_ADMIN_USERNAME", "admin")
    admin_pass = env.get("FORGE_ADMIN_PASSWORD", "")

    async with httpx.AsyncClient(base_url=base_url, timeout=30) as c:
        print(f"\n== Forge E2E verification against {base_url} ==")

        # 1. health
        r = await c.get("/healthz")
        record("healthz", r.status_code == 200 and r.json().get("status") == "ok")
        r = await c.get("/readyz")
        record("readyz (database up)", r.status_code == 200)

        # 2. auth
        r = await c.post("/api/v1/auth/login", json={"username": admin_user, "password": admin_pass})
        record("admin login", r.status_code == 200)
        if r.status_code != 200:
            print("FATAL: cannot continue without admin login")
            return summarize()
        admin_headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
        me = await c.get("/api/v1/auth/me", headers=admin_headers)
        record("token identity (/me)", me.status_code == 200 and me.json()["role"] == "admin")
        r = await c.post("/api/v1/auth/login", json={"username": admin_user, "password": "wrong-password-123456"})
        record("wrong password rejected (401)", r.status_code == 401)

        # 3. RBAC
        r = await c.post("/api/v1/users", json={
            "username": "e2e-viewer", "password": "e2e-viewer-pw-123456", "role": "viewer",
        }, headers=admin_headers)
        record("create viewer user", r.status_code in (201, 409))
        vr = await c.post("/api/v1/auth/login", json={
            "username": "e2e-viewer", "password": "e2e-viewer-pw-123456",
        })
        viewer_headers = {"Authorization": f"Bearer {vr.json()['access_token']}"} if vr.status_code == 200 else {}
        r = await c.post("/api/v1/projects", json={"name": "should-fail"}, headers=viewer_headers)
        record("viewer cannot create project (403)", r.status_code == 403)
        r = await c.get("/api/v1/projects", headers=viewer_headers)
        record("viewer can read projects (200)", r.status_code == 200)

        # 4. project + secret
        r = await c.post("/api/v1/projects", json={"name": "e2e-demo", "description": "E2E demo"},
                         headers=admin_headers)
        record("create project", r.status_code == 201)
        project_id = r.json()["id"]

        token_value = "***" + secrets.token_hex(10)
        r = await c.post(f"/api/v1/projects/{project_id}/secrets",
                         json={"name": "DEPLOY_TOKEN", "value": token_value},
                         headers=admin_headers)
        record("store secret (encrypted at rest)", r.status_code == 201)
        listing = await c.get(f"/api/v1/projects/{project_id}/secrets", headers=admin_headers)
        record("secret listing exposes metadata only",
               listing.status_code == 200 and token_value not in listing.text)

        # 5. pipelines
        example = (REPO_ROOT / "examples" / "webapp-ci.yaml").read_text()
        r = await c.post(f"/api/v1/projects/{project_id}/pipelines",
                         json={"name": "webapp-ci", "yaml_def": example}, headers=admin_headers)
        record("create webapp-ci pipeline (5-task DAG)", r.status_code == 201)
        webapp_pipeline_id = r.json()["id"]

        ops_yaml = f"""
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: ops-demo
spec:
  retry:
    maxAttempts: 3
    backoffSeconds: 1
  secrets: [DEPLOY_TOKEN]
  tasks:
    - key: leak-check
      run: |
        echo "deploy token is $DEPLOY_TOKEN"
    - key: flaky-step
      run: |
        if [ ! -f .seen ]; then
          touch .seen
          echo "transient failure"
          exit 1
        fi
        echo "recovered after retry"
"""
        r = await c.post(f"/api/v1/projects/{project_id}/pipelines",
                         json={"name": "ops-demo", "yaml_def": ops_yaml}, headers=admin_headers)
        record("create ops-demo pipeline (secrets + retry)", r.status_code == 201)
        ops_pipeline_id = r.json()["id"]

        # invalid pipeline rejected
        r = await c.post(f"/api/v1/projects/{project_id}/pipelines",
                         json={"name": "broken", "yaml_def": "apiVersion: v9\nkind: Nope\n"},
                         headers=admin_headers)
        record("invalid pipeline rejected (400)", r.status_code == 400)

        # 6. DAG run with parallel tasks + docker isolation observation
        print("\n-- triggering webapp-ci run --")
        t0 = time.monotonic()
        r = await c.post(f"/api/v1/pipelines/{webapp_pipeline_id}/runs", headers=admin_headers)
        run_id = r.json()["id"]
        docker_seen = False
        while True:
            state = (await c.get(f"/api/v1/runs/{run_id}", headers=admin_headers)).json()
            # observe isolated task containers while they run
            ps = subprocess.run(
                ["docker", "ps", "--filter", "name=forge-task", "--format", "{{.Names}}"],
                capture_output=True, text=True,
            )
            if ps.stdout.strip():
                docker_seen = True
            if state["status"] in ("succeeded", "failed", "cancelled"):
                break
            await asyncio.sleep(0.5)
        elapsed = time.monotonic() - t0
        record("webapp-ci run succeeded", state["status"] == "succeeded", f"in {elapsed:.1f}s")
        record("task containers observed on docker engine", docker_seen)
        task_statuses = {t["task_key"]: t["status"] for t in state["task_runs"]}
        record("all 5 tasks succeeded",
               len(task_statuses) == 5 and all(v == "succeeded" for v in task_statuses.values()))
        # parallelism evidence: unit-tests and integration-tests intervals overlap
        def _ts(s):
            from datetime import datetime
            return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
        ut = next(t for t in state["task_runs"] if t["task_key"] == "unit-tests")
        it = next(t for t in state["task_runs"] if t["task_key"] == "integration-tests")
        ut_s, ut_e = _ts(ut["started_at"]), _ts(ut["finished_at"])
        it_s, it_e = _ts(it["started_at"]), _ts(it["finished_at"])
        overlap = ut_s and it_s and ut_e and it_e and ut_s <= it_e and it_s <= ut_e
        record("parallel tasks' execution intervals overlap", bool(overlap),
               f"unit {ut['duration_s']}s / integration {it['duration_s']}s")

        logs = await c.get(f"/api/v1/runs/{run_id}/logs", headers=admin_headers)
        text = "\n".join(e["text"] for e in logs.json())
        record("logs captured (build/test output present)",
               "build complete" in text and "42 passed" in text)

        # 7. retry + secret masking run
        print("\n-- triggering ops-demo run (retry + masking) --")
        r = await c.post(f"/api/v1/pipelines/{ops_pipeline_id}/runs", headers=admin_headers)
        run2_id = r.json()["id"]
        while True:
            state2 = (await c.get(f"/api/v1/runs/{run2_id}", headers=admin_headers)).json()
            if state2["status"] in ("succeeded", "failed", "cancelled"):
                break
            await asyncio.sleep(0.5)
        record("ops-demo run succeeded after retry", state2["status"] == "succeeded")
        flaky_attempts = [t for t in state2["task_runs"] if t["task_key"] == "flaky-step"]
        record("flaky task retried (2 attempts, first failed)",
               len(flaky_attempts) == 2
               and flaky_attempts[0]["status"] == "failed"
               and flaky_attempts[1]["status"] == "succeeded")
        logs2 = await c.get(f"/api/v1/runs/{run2_id}/logs", headers=admin_headers)
        text2 = "\n".join(e["text"] for e in logs2.json())
        record("secret value masked in logs", token_value not in text2 and "***redacted***" in text2)

        # 8. cancellation
        print("\n-- triggering cancel demo --")
        cancel_yaml = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: cancel-me
spec:
  tasks:
    - key: sleeper
      run: |
        sleep 60
"""
        r = await c.post(f"/api/v1/projects/{project_id}/pipelines",
                         json={"name": "cancel-me", "yaml_def": cancel_yaml}, headers=admin_headers)
        cid = r.json()["id"]
        r = await c.post(f"/api/v1/pipelines/{cid}/runs", headers=admin_headers)
        cancel_run_id = r.json()["id"]
        await asyncio.sleep(1.0)
        r = await c.post(f"/api/v1/runs/{cancel_run_id}/cancel", headers=admin_headers)
        record("cancel accepted", r.status_code == 200)
        while True:
            state3 = (await c.get(f"/api/v1/runs/{cancel_run_id}", headers=admin_headers)).json()
            if state3["status"] in ("succeeded", "failed", "cancelled"):
                break
            await asyncio.sleep(0.3)
        record("run ended cancelled", state3["status"] == "cancelled")

        # 9. SBOM + scan
        # The project workspace is empty on a fresh deployment (no SCM
        # provisioning yet — documented limitation); the scan endpoint must
        # still work and return a valid (empty) report. The meaningful SBOM
        # check is the run workspace, which contains real task output.
        r = await c.post(f"/api/v1/projects/{project_id}/scan", headers=admin_headers)
        record("project scan endpoint works (empty workspace)",
               r.status_code == 200 and isinstance(r.json().get("component_count"), int))
        r = await c.post(f"/api/v1/runs/{run_id}/scan", headers=admin_headers)
        run_scan = r.json() if r.status_code == 200 else {}
        record("webapp-ci run workspace SBOM has the build artifact",
               r.status_code == 200 and run_scan.get("component_count", 0) > 0,
               f"{run_scan.get('component_count', '?')} components")
        r2 = await c.post(f"/api/v1/runs/{run2_id}/scan", headers=admin_headers)
        run2_scan = r2.json() if r2.status_code == 200 else {}
        record("ops-demo run workspace SBOM has files",
               r2.status_code == 200 and run2_scan.get("component_count", 0) > 0,
               f"{run2_scan.get('component_count', '?')} components")
        scan_id = run2_scan.get("id") or run_scan.get("id")
        if scan_id:
            detail = await c.get(f"/api/v1/scans/{scan_id}", headers=admin_headers)
            sbom = detail.json().get("sbom", {}) if detail.status_code == 200 else {}
            record("SBOM is CycloneDX 1.5",
                   sbom.get("bomFormat") == "CycloneDX" and sbom.get("specVersion") == "1.5")

        # 10. metrics + audit
        metrics = await c.get("/api/v1/system/metrics", headers=admin_headers)
        record("executor metrics endpoint", metrics.status_code == 200
               and metrics.json()["metrics"]["runs_started"] >= 3)
        audit = await c.get("/api/v1/system/audit?limit=200", headers=admin_headers)
        record("audit trail populated", audit.status_code == 200 and len(audit.json()) > 5)

        return summarize()


def summarize() -> int:
    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print(f"\n== {passed}/{total} checks passed ==")
    for name, ok, detail in checks:
        if not ok:
            print(f"  FAILED: {name} {detail}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8080")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.base_url)))