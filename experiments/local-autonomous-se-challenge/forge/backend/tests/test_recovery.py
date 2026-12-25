"""Crash-recovery: a run interrupted by restart resumes from its checkpoint,
preserving already-succeeded tasks."""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.database import Database
from app.models import Pipeline, Run, TaskRun
from app.vault import SecretVault

from conftest import make_settings  # noqa: F401

from app.executor import Executor
from app.loghub import LogHub
from app.runners import LocalSandboxRunner

RECOVERY_PIPELINE = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: recovery
spec:
  tasks:
    - key: done-first
      run: echo "already done"
    - key: interrupted
      run: echo "resumed work"
"""


async def test_recover_stale_run(tmp_path):
    settings = make_settings(tmp_path)
    database = Database(settings.database_url)
    await database.init()

    # Simulate the state left behind by a crashed process:
    # run "running", one task succeeded, one task mid-flight.
    async with database.session() as session:
        pipeline = Pipeline(project_id=1, name="rec", yaml_def=RECOVERY_PIPELINE,
                            version=1, created_by=1)
        session.add(pipeline)
        await session.flush()
        run = Run(pipeline_id=pipeline.id, status="running", created_by=1)
        session.add(run)
        await session.flush()
        run_id = run.id
        session.add(TaskRun(run_id=run_id, task_key="done-first", attempt=1,
                            status="succeeded", exit_code=0))
        session.add(TaskRun(run_id=run_id, task_key="interrupted", attempt=1,
                            status="running"))
    await database.dispose()  # "crashed" process is gone; rows persist on disk

    database2 = Database(settings.database_url)  # same file, "new process"
    await database2.init()
    ex = Executor(database2, settings, SecretVault.ephemeral(), LogHub(),
                  LocalSandboxRunner(settings))

    resumed = await ex.recover_stale()
    assert resumed == 1

    # wait for the resumed run to finish
    deadline = asyncio.get_event_loop().time() + 15
    status = None
    while asyncio.get_event_loop().time() < deadline:
        async with database2.session() as session:
            run = await session.get(Run, run_id)
            if run.status in ("succeeded", "failed", "cancelled"):
                status = run.status
                break
        await asyncio.sleep(0.05)
    assert status == "succeeded"

    async with database2.session() as session:
        rows = (await session.execute(
            select(TaskRun).where(TaskRun.run_id == run_id)
            .order_by(TaskRun.task_key, TaskRun.attempt)
        )).scalars().all()
        by_key: dict[str, list[TaskRun]] = {}
        for r in rows:
            by_key.setdefault(r.task_key, []).append(r)
        # succeeded task was NOT re-executed
        assert len(by_key["done-first"]) == 1
        assert by_key["done-first"][0].status == "succeeded"
        # interrupted task: attempt 1 marked failed (interrupted), attempt 2 ran
        assert len(by_key["interrupted"]) == 2
        assert by_key["interrupted"][0].status == "failed"
        assert by_key["interrupted"][1].status == "succeeded"

    await ex.stop()
    await database2.dispose()