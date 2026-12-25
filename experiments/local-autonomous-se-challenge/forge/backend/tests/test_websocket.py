"""WebSocket log streaming: auth gating + snapshot delivery (sync TestClient)."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import make_settings  # noqa: F401

from app.main import create_app

WS_PIPELINE = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: ws-demo
spec:
  tasks:
    - key: chirp
      run: |
        echo "websocket chatter line"
"""


def test_websocket_requires_valid_token(settings):
    app = create_app(settings)
    with TestClient(app) as tc:
        # bootstrap admin exists; log in
        pair = tc.post("/api/v1/auth/login", json={
            "username": settings.admin_username,
            "password": settings.admin_password,
        }).json()
        token = pair["access_token"]

        # bad token -> server closes with 4401
        bad_url = "/ws/runs/1?token=" + "garbage"
        with tc.websocket_connect(bad_url) as ws:
            try:
                ws.receive_json()
                raise AssertionError("expected close")
            except WebSocketDisconnect as exc:
                assert exc.code == 4401

        # missing run -> 4404
        missing_url = "/ws/runs/9999?token=" + token
        with tc.websocket_connect(missing_url) as ws:
            try:
                ws.receive_json()
                raise AssertionError("expected close")
            except WebSocketDisconnect as exc:
                assert exc.code == 4404


def test_websocket_streams_run_logs(settings):
    app = create_app(settings)
    with TestClient(app) as tc:
        pair = tc.post("/api/v1/auth/login", json={
            "username": settings.admin_username,
            "password": settings.admin_password,
        }).json()
        headers = {"Authorization": f"Bearer {pair['access_token']}"}

        project = tc.post("/api/v1/projects", json={"name": "ws-proj"}, headers=headers).json()
        pipeline = tc.post(
            f"/api/v1/projects/{project['id']}/pipelines",
            json={"name": "ws-demo", "yaml_def": WS_PIPELINE}, headers=headers,
        ).json()
        run = tc.post(f"/api/v1/pipelines/{pipeline['id']}/runs", headers=headers).json()
        run_id = run["id"]

        # wait for completion through the REST API
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = tc.get(f"/api/v1/runs/{run_id}", headers=headers).json()
            if state["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.1)
        assert state["status"] == "succeeded"

        ws_url = "/ws/runs/" + str(run_id) + "?token=" + pair["access_token"]
        with tc.websocket_connect(ws_url) as ws:
            hello = ws.receive_json()
            assert hello["type"] == "snapshot"
            texts = "\n".join(e["text"] for e in hello["events"])
            assert "websocket chatter line" in texts