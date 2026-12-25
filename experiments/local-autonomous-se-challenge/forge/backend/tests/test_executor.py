"""Executor unit tests with a fake runner: parallelism, retries, cancel,
fail-fast skipping — no Docker, no DB contention."""

from __future__ import annotations

import asyncio
import time

import pytest

from conftest import make_settings  # noqa: F401  (same-dir import)

from app.config import Settings
from app.database import Database
from app.executor import Executor
from app.loghub import LogHub
from app.models import Pipeline, Run, TaskRun
from app.runners import BaseRunner, TaskRequest, TaskResult
from app.vault import SecretVault


class FakeRunner(BaseRunner):
    name = "fake"

    def __init__(self, delay: float = 0.0):
        self.delay = delay
        self.calls: list[tuple[str, int]] = []
        self.fail_plan: dict[str, int] = {}

    async def execute(self, req: TaskRequest, emit) -> TaskResult:
        self.calls.append((req.task_key, req.attempt))
        await emit(req.task_key, "stdout", f"ran {req.task_key}")
        await asyncio.sleep(self.delay)
        fails_left = self.fail_plan.get(req.task_key, 0)
        if fails_left > 0:
            self.fail_plan[req.task_key] -= 1
            await emit(req.task_key, "stderr", "simulated failure")
            return TaskResult(exit_code=1, duration_s=self.delay, error="simulated")
        return TaskResult(exit_code=0, duration_s=self.delay)

    async def kill(self, req: TaskRequest) -> None:
        pass


PIPELINE_3_PARALLEL = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: par
spec:
  tasks:
    - key: a
      run: echo a
    - key: b
      run: echo b
    - key: c
      run: echo c
"""

PIPELINE_RETRY = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: retry
spec:
  retry:
    maxAttempts: 3
    backoffSeconds: 0.05
  tasks:
    - key: flaky
      run: echo flaky
"""

PIPELINE_DEPS = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: deps
spec:
  tasks:
    - key: base
      run: echo base
    - key: top
      needs: [base]
      run: echo top
"""


async def _seed_run(database: Database, yaml_text: str) -> int:
    async with database.session() as session:
        pipeline = Pipeline(project_id=1, name="t", yaml_def=yaml_text,
                            version=1, created_by=1)
        session.add(pipeline)
        await session.flush()
        run = Run(pipeline_id=pipeline.id, status="queued", created_by=1)
        session.add(run)
        await session.flush()
        run_id = run.id
    return run_id


async def _wait_run(database: Database, run_id: int, timeout: float = 15) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        async with database.session() as session:
            run = await session.get(Run, run_id)
            if run and run.status in ("succeeded", "failed", "cancelled"):
                return run.status
        await asyncio.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish within {timeout}s")


@pytest.fixture
async def executor(tmp_path):
    settings = make_settings(tmp_path)
    database = Database(settings.database_url)
    await database.init()
    ex = Executor(database, settings, SecretVault.ephemeral(), LogHub(), FakeRunner())
    yield ex, database
    await ex.stop()
    await database.dispose()


async def test_parallel_tasks_run_concurrently(executor):
    ex, database = executor
    runner = ex._runner
    runner.delay = 0.25
    run_id = await _seed_run(database, PIPELINE_3_PARALLEL)
    t0 = time.monotonic()
    await ex.trigger(run_id)
    status = await _wait_run(database, run_id)
    elapsed = time.monotonic() - t0
    assert status == "succeeded"
    assert len(runner.calls) == 3
    # 3 tasks x 0.25s sequential would be >= 0.75s; parallel should be ~0.25s
    assert elapsed < 0.6, f"tasks did not run in parallel ({elapsed:.2f}s)"
    assert ex.metrics["tasks_succeeded"] == 3


async def test_retry_then_success(executor):
    ex, database = executor
    ex._runner.fail_plan = {"flaky": 2}
    run_id = await _seed_run(database, PIPELINE_RETRY)
    await ex.trigger(run_id)
    status = await _wait_run(database, run_id)
    assert status == "succeeded"
    assert len(ex._runner.calls) == 3
    assert ex.metrics["tasks_retries"] == 2
    async with database.session() as session:
        from sqlalchemy import select
        rows = (await session.execute(
            select(TaskRun).where(TaskRun.run_id == run_id)
        )).scalars().all()
        assert len(rows) == 3
        assert rows[0].status == "failed"
        assert rows[2].status == "succeeded"


async def test_failure_skips_dependents(executor):
    ex, database = executor
    ex._runner.fail_plan = {"base": 99}  # always fails; maxAttempts=1
    run_id = await _seed_run(database, PIPELINE_DEPS)
    await ex.trigger(run_id)
    status = await _wait_run(database, run_id)
    assert status == "failed"
    async with database.session() as session:
        from sqlalchemy import select
        rows = (await session.execute(
            select(TaskRun).where(TaskRun.run_id == run_id)
            .order_by(TaskRun.task_key)
        )).scalars().all()
        by_key = {r.task_key: r.status for r in rows}
        assert by_key["base"] == "failed"
        assert by_key["top"] == "skipped"


async def test_cancel_running_run(executor):
    ex, database = executor
    ex._runner.delay = 5.0
    yaml_doc = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: slow
spec:
  tasks:
    - key: slowy
      run: echo slow
"""
    run_id = await _seed_run(database, yaml_doc)
    await ex.trigger(run_id)
    await asyncio.sleep(0.2)  # let it start
    cancelled = await ex.cancel(run_id)
    assert cancelled
    status = await _wait_run(database, run_id)
    assert status == "cancelled"