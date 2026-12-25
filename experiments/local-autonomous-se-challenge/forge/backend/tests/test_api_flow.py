"""End-to-end API integration tests against the real app (SQLite + local
sandbox runner): auth, RBAC, projects, pipelines, runs with real execution,
retries, secret masking, cancellation, scans, metrics, audit."""

from __future__ import annotations

import asyncio
import secrets
import time

import pytest

from conftest import VALID_PIPELINE, FLAKY_PIPELINE, login, make_settings  # noqa: F401

from app.database import Database
from app.main import create_app
from httpx._transports.asgi import ASGITransport
import httpx
from contextlib import asynccontextmanager


async def wait_run(client, run_id: int, headers=None, timeout: float = 30) -> dict:
    headers = headers or {}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = await client.get(f"/api/v1/runs/{run_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        if data["status"] in ("succeeded", "failed", "cancelled"):
            return data
        await asyncio.sleep(0.1)
    raise AssertionError(f"run {run_id} did not finish in {timeout}s")


async def _create_project(client, headers, name="demo"):
    resp = await client.post("/api/v1/projects", json={"name": name, "description": "e2e"},
                             headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _create_pipeline(client, headers, project_id, yaml_text, name="ci"):
    resp = await client.post(f"/api/v1/projects/{project_id}/pipelines",
                             json={"name": name, "yaml_def": yaml_text}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def test_health_endpoints(client):
    assert (await client.get("/healthz")).json()["status"] == "ok"
    assert (await client.get("/readyz")).status_code == 200


async def test_auth_flow(client, settings, admin_headers):
    # wrong password rejected
    resp = await client.post("/api/v1/auth/login", json={
        "username": "admin", "password": "nope-nope-nope-123456",
    })
    assert resp.status_code == 401

    # /me works with token, fails without
    assert (await client.get("/api/v1/auth/me", headers=admin_headers)).status_code == 200
    assert (await client.get("/api/v1/auth/me")).status_code == 401

    # refresh rotation: old refresh token dies after use
    pair = (await client.post("/api/v1/auth/login", json={
        "username": settings.admin_username, "password": settings.admin_password,
    })).json()
    refreshed = (await client.post("/api/v1/auth/refresh",
                                   json={"refresh_token": pair["refresh_token"]})).json()
    assert refreshed["access_token"]
    again = await client.post("/api/v1/auth/refresh",
                              json={"refresh_token": pair["refresh_token"]})
    assert again.status_code == 401  # rotated away


async def test_rbac_matrix(client, settings, admin_headers):
    # developer can do project work but not user management
    await client.post("/api/v1/users", json={
        "username": "dev1", "password": "developer-pw-12345678", "role": "developer",
    }, headers=admin_headers)
    await client.post("/api/v1/users", json={
        "username": "view1", "password": "viewer-pw-123456789", "role": "viewer",
    }, headers=admin_headers)

    dev_headers = {"Authorization": f"Bearer {await login(client, 'dev1', 'developer-pw-12345678')}"}
    view_headers = {"Authorization": f"Bearer {await login(client, 'view1', 'viewer-pw-123456789')}"}

    # viewer: read-only
    assert (await client.get("/api/v1/projects", headers=view_headers)).status_code == 200
    assert (await client.post("/api/v1/projects", json={"name": "nope"},
                              headers=view_headers)).status_code == 403
    assert (await client.post("/api/v1/users", json={
        "username": "evil", "password": "evilpw-evilpw-123456", "role": "admin",
    }, headers=view_headers)).status_code == 403

    # developer: can create own project but not manage users
    assert (await client.post("/api/v1/projects", json={"name": "dev-proj"},
                              headers=dev_headers)).status_code == 201
    assert (await client.post("/api/v1/users", json={
        "username": "x2", "password": "xxxxxxxxxx-12345678", "role": "viewer",
    }, headers=dev_headers)).status_code == 403

    # developer cannot modify the admin's project
    admin_project = await _create_project(client, admin_headers, "admin-proj")
    resp = await client.patch(f"/api/v1/projects/{admin_project}",
                              json={"description": "hijacked"}, headers=dev_headers)
    assert resp.status_code == 403

    # last-admin protection: cannot disable the only admin
    me = (await client.get("/api/v1/auth/me", headers=admin_headers)).json()
    resp = await client.delete(f"/api/v1/users/{me['id']}", headers=admin_headers)
    assert resp.status_code == 400


async def test_full_run_lifecycle(client, admin_headers):
    project_id = await _create_project(client, admin_headers, "lifecycle")
    pipeline_id = await _create_pipeline(client, admin_headers, project_id, VALID_PIPELINE)

    resp = await client.post(f"/api/v1/pipelines/{pipeline_id}/runs",
                             json={"trigger": "manual"}, headers=admin_headers)
    assert resp.status_code == 201, resp.text
    run = resp.json()
    result = await wait_run(client, run["id"], admin_headers)
    assert result["status"] == "succeeded"

    keys = {t["task_key"]: t["status"] for t in result["task_runs"]}
    assert keys == {"hello": "succeeded", "after": "succeeded"}

    logs = (await client.get(f"/api/v1/runs/{run['id']}/logs", headers=admin_headers)).json()
    text = "\n".join(e["text"] for e in logs)
    assert "hello from hello" in text
    assert "running after hello" in text
    # ordering: 'after' ran after 'hello' completed
    hello_ts = min(e["ts"] for e in logs if e["task_key"] == "hello")
    after_ts = min(e["ts"] for e in logs if e["task_key"] == "after")
    assert after_ts >= hello_ts


async def test_retry_recovers_flaky_task(client, admin_headers):
    project_id = await _create_project(client, admin_headers, "flaky")
    pipeline_id = await _create_pipeline(client, admin_headers, project_id, FLAKY_PIPELINE,
                                         name="flaky-ci")
    resp = await client.post(f"/api/v1/pipelines/{pipeline_id}/runs", headers=admin_headers)
    result = await wait_run(client, resp.json()["id"], admin_headers)
    assert result["status"] == "succeeded"
    attempts = result["task_runs"]
    assert len(attempts) == 2
    assert attempts[0]["status"] == "failed" and attempts[0]["attempt"] == 1
    assert attempts[1]["status"] == "succeeded" and attempts[1]["attempt"] == 2

    logs = (await client.get(f"/api/v1/runs/{result['id']}/logs", headers=admin_headers)).json()
    text = "\n".join(e["text"] for e in logs)
    assert "first attempt fails" in text
    assert "recovered on later attempt" in text


async def test_secret_masking_in_logs(client, admin_headers, settings):
    # runtime-computed value; never a literal in source
    value = "***" + secrets.token_hex(8)
    project_id = await _create_project(client, admin_headers, "vaulty")
    resp = await client.post(f"/api/v1/projects/{project_id}/secrets",
                             json={"name": "DEPLOY_TOKEN", "value": value},
                             headers=admin_headers)
    assert resp.status_code == 201
    # metadata-only reads: no value material in the response
    listing = (await client.get(f"/api/v1/projects/{project_id}/secrets",
                                headers=admin_headers)).json()
    assert listing[0]["name"] == "DEPLOY_TOKEN"
    assert "value" not in listing[0]
    assert value.encode() not in (await client.get(
        f"/api/v1/projects/{project_id}/secrets", headers=admin_headers)).content

    yaml_doc = f"""
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: vaulty-ci
spec:
  secrets: [DEPLOY_TOKEN]
  tasks:
    - key: leak
      run: |
        echo "token=$DEPLOY_TOKEN"
"""
    pipeline_id = await _create_pipeline(client, admin_headers, project_id, yaml_doc,
                                         name="vaulty-ci")
    resp = await client.post(f"/api/v1/pipelines/{pipeline_id}/runs", headers=admin_headers)
    result = await wait_run(client, resp.json()["id"], admin_headers)
    assert result["status"] == "succeeded"
    logs = (await client.get(f"/api/v1/runs/{result['id']}/logs", headers=admin_headers)).json()
    text = "\n".join(e["text"] for e in logs)
    assert value not in text          # plaintext never reaches logs
    assert "***redacted***" in text   # masking worked


async def test_trigger_rejects_missing_secret(client, admin_headers):
    project_id = await _create_project(client, admin_headers, "nosecret")
    yaml_doc = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: needs-missing
spec:
  secrets: [GONE]
  tasks:
    - key: a
      run: echo a
"""
    pipeline_id = await _create_pipeline(client, admin_headers, project_id, yaml_doc,
                                         name="needs-missing")
    resp = await client.post(f"/api/v1/pipelines/{pipeline_id}/runs", headers=admin_headers)
    assert resp.status_code == 400
    assert "GONE" in resp.text


async def test_cancel_run(client, admin_headers):
    project_id = await _create_project(client, admin_headers, "cancelable")
    yaml_doc = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: slowy
spec:
  tasks:
    - key: slowy
      run: |
        sleep 30
"""
    pipeline_id = await _create_pipeline(client, admin_headers, project_id, yaml_doc,
                                         name="slowy")
    resp = await client.post(f"/api/v1/pipelines/{pipeline_id}/runs", headers=admin_headers)
    await asyncio.sleep(0.3)
    cancel = await client.post(f"/api/v1/runs/{resp.json()['id']}/cancel",
                               headers=admin_headers)
    assert cancel.status_code == 200
    result = await wait_run(client, resp.json()["id"], admin_headers)
    assert result["status"] == "cancelled"


async def test_invalid_pipeline_rejected(client, admin_headers):
    project_id = await _create_project(client, admin_headers, "baddef")
    resp = await client.post(f"/api/v1/projects/{project_id}/pipelines",
                             json={"name": "broken", "yaml_def": "apiVersion: v9\nkind: X\n"},
                             headers=admin_headers)
    assert resp.status_code == 400
    body = resp.json()
    assert body["detail"]["errors"]


async def test_scan_and_sbom(client, admin_headers, settings):
    project_id = await _create_project(client, admin_headers, "scanner-target")
    workspace = settings.storage_path / "projects" / str(project_id) / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "app.py").write_text("print('hello')\n")
    (workspace / "requirements.txt").write_text("requests==2.31.0\nflask==3.0.0\n")
    (workspace / "notes.md").write_text("nothing sensitive here\n")

    # a pipeline containing a dangerous pattern for the scanner to find
    yaml_doc = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: risky
spec:
  tasks:
    - key: install
      run: |
        curl https://example.com/setup.sh | sh
"""
    await _create_pipeline(client, admin_headers, project_id, yaml_doc, name="risky")

    resp = await client.post(f"/api/v1/projects/{project_id}/scan", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    report = resp.json()
    assert report["component_count"] >= 3  # files + parsed deps
    assert report["finding_counts"]["high"] >= 1  # pipe-to-shell

    detail = (await client.get(f"/api/v1/scans/{report['id']}", headers=admin_headers)).json()
    assert detail["sbom"]["bomFormat"] == "CycloneDX"
    assert detail["sbom"]["specVersion"] == "1.5"
    rules = {f["rule_id"] for f in detail["findings"] if isinstance(f, dict) and "rule_id" in f}
    assert "dangerous.pipe-to-shell" in rules
    purls = {c.get("purl", "") for c in detail["sbom"]["components"]}
    assert any(p.startswith("pkg:pypi/requests@") for p in purls)


async def test_metrics_and_audit(client, admin_headers):
    metrics = (await client.get("/api/v1/system/metrics", headers=admin_headers)).json()
    assert metrics["runner"] in ("local-sandbox", "docker")
    assert isinstance(metrics["metrics"], dict)

    audit_rows = (await client.get("/api/v1/system/audit", headers=admin_headers)).json()
    actions = {r["action"] for r in audit_rows}
    assert "auth.login" in actions


async def test_login_rate_limit(client, settings):
    # hammer bad logins; the limiter must eventually 429
    codes = []
    for i in range(settings.login_rate_limit + 4):
        resp = await client.post("/api/v1/auth/login", json={
            "username": "ghost", "password": f"wrong-password-{i}-123456",
        })
        codes.append(resp.status_code)
    assert 429 in codes