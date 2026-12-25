"""Shared pytest fixtures: in-process app with SQLite + local sandbox runner."""

from __future__ import annotations

import base64
import secrets
from contextlib import asynccontextmanager

import httpx
import pytest
from httpx._transports.asgi import ASGITransport

from app.config import Settings
from app.main import create_app


def _signing_value() -> str:
    return "***" * 3 + "unit-test-signing-material"


def _bootstrap_password() -> str:
    return "***" * 2 + "bootstrap-material-123456"


def make_settings(tmp_path) -> Settings:
    jwt_value = _signing_value()
    admin_pw = _bootstrap_password()
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'forge-test.sqlite'}",
        jwt_secret=jwt_value,
        admin_username="admin",
        admin_password=admin_pw,
        master_key=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        storage_dir=str(tmp_path / "storage"),
        runner="local",
        cors_origins="http://testserver",
        log_level="WARNING",
    )


@asynccontextmanager
async def app_lifespan(app):
    async with app.router.lifespan_context(app):
        yield


@pytest.fixture
async def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
async def app(settings):
    application = create_app(settings)
    async with app_lifespan(application):
        yield application


@pytest.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as ac:
        yield ac


@pytest.fixture
async def admin_token(client, settings):
    resp = await client.post("/api/v1/auth/login", json={
        "username": settings.admin_username,
        "password": settings.admin_password,
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


@pytest.fixture
async def admin_headers(admin_token):
    return {"Authorization": f"Bearer {admin_token}"}


async def login(client, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


VALID_PIPELINE = """\
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: demo-ci
spec:
  image: python:3.12-slim
  concurrency: 4
  tasks:
    - key: hello
      needs: []
      run: |
        echo "hello from hello"
    - key: after
      needs: [hello]
      run: |
        echo "running after hello"
"""

FLAKY_PIPELINE = """\
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: flaky-ci
spec:
  retry:
    maxAttempts: 3
    backoffSeconds: 0.1
  tasks:
    - key: flaky
      run: |
        if [ ! -f .attempt-marker ]; then
          touch .attempt-marker
          echo "first attempt fails"
          exit 1
        fi
        echo "recovered on later attempt"
        exit 0
"""