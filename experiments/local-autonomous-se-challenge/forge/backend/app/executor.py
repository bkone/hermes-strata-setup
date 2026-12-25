"""DAG executor: parallel scheduling, retries with backoff, cancellation,
run-level timeouts, and crash recovery (resume from checkpoint).

Runs in-process with the API. The Runner interface is the seam a distributed
executor would replace.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select, update

from app.config import Settings
from app.database import Database
from app.loghub import LogHub
from app.models import LogEvent, Pipeline, Run, Secret, TaskRun, utcnow
from app.pipelines import PipelineError, build_graph, compute_backoff, parse_pipeline
from app.runners import BaseRunner, TaskRequest
from app.otel import get_tracer
from app.vault import SecretVault, VaultError

log = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class RunContext:
    run_id: int
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    per_run_sem: asyncio.Semaphore | None = None
    running_reqs: dict[str, TaskRequest] = field(default_factory=dict)
    handles: dict[asyncio.Task, str] = field(default_factory=dict)
    redact_values: list[str] = field(default_factory=list)


class Executor:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        vault: SecretVault,
        hub: LogHub,
        runner: BaseRunner,
    ) -> None:
        self._db = database
        self._settings = settings
        self._vault = vault
        self._hub = hub
        self._runner = runner
        self._global_sem = asyncio.Semaphore(settings.global_concurrency)
        self._active: dict[int, RunContext] = {}
        self._bg: dict[int, asyncio.Task] = {}
        self.metrics: dict[str, int] = {
            "runs_started": 0, "runs_succeeded": 0, "runs_failed": 0,
            "runs_cancelled": 0, "tasks_started": 0, "tasks_succeeded": 0,
            "tasks_failed": 0, "tasks_retries": 0,
        }
        self._tracer = get_tracer("forge.executor")

    # ------------------------------------------------------------------ API

    async def trigger(self, run_id: int) -> None:
        existing = self._bg.get(run_id)
        if existing and not existing.done():
            return  # already executing
        ctx = RunContext(run_id=run_id)
        self._active[run_id] = ctx
        self.metrics["runs_started"] += 1
        self._bg[run_id] = asyncio.create_task(self._execute_run(run_id, ctx))

    async def cancel(self, run_id: int) -> bool:
        ctx = self._active.get(run_id)
        if ctx is None:
            return False
        ctx.cancel_event.set()
        for req in list(ctx.running_reqs.values()):
            await self._runner.kill(req)
        for handle in list(ctx.handles):
            handle.cancel()
        return True

    async def recover_stale(self) -> int:
        """Resume runs left in queued/running by a previous process."""
        resumed = 0
        async with self._db.session() as session:
            rows = (await session.execute(
                select(Run).where(Run.status.in_(["queued", "running"]))
            )).scalars().all()
            for run in rows:
                await session.execute(
                    update(TaskRun)
                    .where(TaskRun.run_id == run.id, TaskRun.status == "running")
                    .values(status="failed", error="interrupted by server restart")
                )
                await session.commit()
                ctx = RunContext(run_id=run.id)
                self._active[run.id] = ctx
                self._bg[run.id] = asyncio.create_task(
                    self._execute_run(run.id, ctx, resume=True)
                )
                resumed += 1
        if resumed:
            log.warning("recovered %d stale run(s) after restart", resumed)
        return resumed

    async def resume(self, run_id: int) -> bool:
        """Re-execute a run from its checkpoint (recovery / manual resume).

        Succeeded tasks are preserved; unfinished/failed ones get fresh
        attempts. Returns False if the run is still actively executing.
        """
        existing = self._bg.get(run_id)
        if existing is not None and not existing.done():
            return False
        ctx = RunContext(run_id=run_id)
        self._active[run_id] = ctx
        self._bg[run_id] = asyncio.create_task(
            self._execute_run(run_id, ctx, resume=True)
        )
        return True

    def snapshot(self) -> dict:
        return {
            "metrics": dict(self.metrics),
            "active_runs": len(self._active),
            "runner": self._runner.name,
        }

    async def stop(self) -> None:
        for ctx in list(self._active.values()):
            ctx.cancel_event.set()
        for task in list(self._bg.values()):
            if not task.done():
                task.cancel()
        await asyncio.gather(*self._bg.values(), return_exceptions=True)
        self._bg.clear()
        self._active.clear()

    # ------------------------------------------------------------- internals

    def _workspace_root(self, run_id: int):
        return self._settings.storage_path / "runs" / str(run_id)

    async def _execute_run(self, run_id: int, ctx: RunContext, resume: bool = False) -> None:
        with self._tracer.start_as_current_span("pipeline.trigger") as span:
            span.set_attribute("forge.run.id", run_id)
            await self._run_inner(run_id, ctx, resume)

    async def _run_inner(self, run_id: int, ctx: RunContext, resume: bool) -> None:
        spec = None
        graph = None
        vault_map: dict[str, str] = {}
        seq_base: dict[str, int] = {}

        async with self._db.session() as session:
            run = await session.get(Run, run_id)
            if run is None:
                log.error("run %s vanished", run_id)
                return
            pipeline = await session.get(Pipeline, run.pipeline_id)
            if pipeline is None:
                run.status = "failed"
                run.error = "pipeline no longer exists"
                run.finished_at = _utcnow()
                await session.commit()
                return

            try:
                spec = parse_pipeline(pipeline.yaml_def)
                graph = build_graph(spec)
            except PipelineError as exc:
                run.status = "failed"
                run.error = f"invalid pipeline: {'; '.join(exc.errors)}"
                run.finished_at = _utcnow()
                await session.commit()
                self.metrics["runs_failed"] += 1
                return

            # resolve vault secrets (fail fast if missing/tampered)
            missing = []
            for name in spec.secrets:
                row = (await session.execute(
                    select(Secret).where(
                        Secret.project_id == pipeline.project_id,
                        Secret.name == name,
                    )
                )).scalars().first()
                if row is None:
                    missing.append(name)
                    continue
                try:
                    vault_map[name] = self._vault.decrypt(
                        SecretVault.aad(pipeline.project_id, name), row.nonce, row.ciphertext
                    ).decode("utf-8")
                except VaultError:
                    missing.append(name)
            if missing:
                run.status = "failed"
                run.error = f"missing or undecryptable secrets: {', '.join(missing)}"
                run.finished_at = _utcnow()
                await session.commit()
                self.metrics["runs_failed"] += 1
                return

            ctx.redact_values = list(vault_map.values())
            ctx.per_run_sem = asyncio.Semaphore(spec.concurrency)

            # task bookkeeping
            existing_rows = (await session.execute(
                select(TaskRun).where(TaskRun.run_id == run_id)
            )).scalars().all()
            by_key: dict[str, list[TaskRun]] = {}
            for row in existing_rows:
                by_key.setdefault(row.task_key, []).append(row)

            succeeded: set[str] = set()
            start_attempt: dict[str, int] = {}
            pending: set[str] = set()

            if resume:
                for key, rows in by_key.items():
                    if any(r.status == "succeeded" for r in rows):
                        succeeded.add(key)
                    else:
                        pending.add(key)
                        start_attempt[key] = max(r.attempt for r in rows) + 1
                for key in graph.tasks:
                    if key not in pending and key not in succeeded:
                        pending.add(key)
                        start_attempt[key] = 1
            else:
                for key in graph.tasks:
                    pending.add(key)
                    start_attempt[key] = 1
                    session.add(TaskRun(
                        run_id=run_id, task_key=key, attempt=1, status="pending",
                    ))

            # seq counters continue after existing logs
            max_seqs: dict[str, int] = {}
            for row in (await session.execute(
                select(LogEvent.task_key, LogEvent.seq).where(LogEvent.run_id == run_id)
            )).all():
                max_seqs[row[0]] = max(max_seqs.get(row[0], 0), row[1])
            seq_counters = {k: max_seqs.get(k, 0) for k in graph.tasks}

            if not resume or run.started_at is None:
                run.status = "running"
                run.started_at = _utcnow()
                run.error = None
            await session.commit()

        # ---- emit helper (masking + hub + persistence) ----
        async def emit(task_key: str, stream: str, text: str) -> None:
            masked = text
            for value in ctx.redact_values:
                if len(value) >= 8:
                    masked = masked.replace(value, "***redacted***")
            seq_counters[task_key] = seq_counters.get(task_key, 0) + 1
            self._hub.publish(run_id, {
                "type": "log", "run_id": run_id, "task_key": task_key,
                "seq": seq_counters[task_key], "stream": stream,
                "text": masked, "ts": _utcnow().isoformat(),
            })
            async with self._db.session() as session:
                session.add(LogEvent(
                    run_id=run_id, task_key=task_key,
                    seq=seq_counters[task_key], stream=stream,
                    text=masked[: self._settings.log_max_bytes],
                ))

        async def emit_system(task_key: str, text: str) -> None:
            await emit(task_key, "system", text)

        # ---- retry policy resolution ----
        def retry_policy(task) -> tuple[int, float]:
            if task.retry is not None:
                return task.retry.max_attempts, task.retry.backoff_seconds
            if spec.retry is not None:
                return spec.retry.max_attempts, spec.retry.backoff_seconds
            return 1, 2.0

        async def run_task(task_key: str) -> bool:
            task = graph.tasks[task_key]
            max_attempts, backoff_base = retry_policy(task)
            start = start_attempt.get(task_key, 1)
            attempts_range = range(start, max(start, max_attempts) + 1)
            timeout = task.timeout_seconds or spec.timeout_seconds or self._settings.task_timeout
            image = task.image or spec.image
            workspace = self._workspace_root(run_id) / "tasks" / task_key

            for attempt in attempts_range:
                if ctx.cancel_event.is_set():
                    return False
                async with self._db.session() as session:
                    # attempt 1 may already exist as a pre-created 'pending' row
                    row = (await session.execute(
                        select(TaskRun).where(
                            TaskRun.run_id == run_id,
                            TaskRun.task_key == task_key,
                            TaskRun.attempt == attempt,
                        )
                    )).scalars().first()
                    if row is None:
                        row = TaskRun(run_id=run_id, task_key=task_key,
                                      attempt=attempt, status="pending")
                        session.add(row)
                    row.status = "running"
                    row.started_at = _utcnow()
                self.metrics["tasks_started"] += 1
                await emit_system(task_key, f"[forge] task '{task_key}' attempt {attempt} starting")

                req = TaskRequest(
                    run_id=run_id, task_key=task_key, attempt=attempt,
                    image=image, script=task.run,
                    env={**spec.env, **vault_map,
                         "FORGE_RUN_ID": str(run_id),
                         "FORGE_TASK_KEY": task_key,
                         "FORGE_ATTEMPT": str(attempt)},
                    workspace=workspace, timeout_seconds=timeout,
                    network_isolation=task.network_isolation or spec.network_isolation,
                )
                ctx.running_reqs[task_key] = req
                t0 = time.monotonic()
                try:
                    result = await self._runner.execute(req, emit)
                except asyncio.CancelledError:
                    await self._runner.kill(req)
                    ctx.running_reqs.pop(task_key, None)
                    async with self._db.session() as session:
                        row = (await session.execute(
                            select(TaskRun).where(
                                TaskRun.run_id == run_id,
                                TaskRun.task_key == task_key,
                                TaskRun.attempt == attempt,
                            )
                        )).scalars().first()
                        if row:
                            row.status = "failed"
                            row.error = "cancelled"
                            row.finished_at = _utcnow()
                    return False
                ctx.running_reqs.pop(task_key, None)
                duration = round(time.monotonic() - t0, 3)

                async with self._db.session() as session:
                    row = (await session.execute(
                        select(TaskRun).where(
                            TaskRun.run_id == run_id,
                            TaskRun.task_key == task_key,
                            TaskRun.attempt == attempt,
                        )
                    )).scalars().first()
                    if row:
                        row.exit_code = result.exit_code
                        row.duration_s = int(duration)
                        row.finished_at = _utcnow()
                        row.status = "succeeded" if result.exit_code == 0 else "failed"
                        row.error = result.error

                await emit_system(task_key, f"[forge] exit={result.exit_code} in {duration}s")
                if result.exit_code == 0:
                    self.metrics["tasks_succeeded"] += 1
                    return True

                self.metrics["tasks_failed"] += 1
                if attempt < max(start, max_attempts) and not ctx.cancel_event.is_set():
                    self.metrics["tasks_retries"] += 1
                    delay = compute_backoff(backoff_base, attempt)
                    await emit_system(task_key, f"[forge] retrying in {delay:.1f}s")
                    await asyncio.sleep(delay)
            return False

        async def dispatch(task_key: str) -> bool:
            async with ctx.per_run_sem:
                async with self._global_sem:
                    return await run_task(task_key)

        # ---- scheduling loop ----
        running: dict[asyncio.Task, str] = {}  # handle -> task_key
        failed_keys: set[str] = set()
        deadline = (time.monotonic() + spec.timeout_seconds) if spec.timeout_seconds else None

        try:
            while True:
                if ctx.cancel_event.is_set():
                    break
                if deadline and time.monotonic() > deadline and (running or pending):
                    await self._force_cancel(ctx, "run timeout exceeded")
                    break

                ready = [
                    k for k in graph.order
                    if k in pending and all(n in succeeded for n in graph.edges[k])
                ]
                for key in ready:
                    pending.discard(key)
                    handle = asyncio.create_task(dispatch(key))
                    running[handle] = key
                    ctx.handles[handle] = key

                if running:
                    done, _pending_wait = await asyncio.wait(
                        list(running), timeout=None
                    )
                    for handle in done:
                        key = running.pop(handle)
                        ctx.handles.pop(handle, None)
                        try:
                            ok = handle.result()
                        except asyncio.CancelledError:
                            ok = False
                        except Exception:
                            log.exception("task wrapper crashed for %s", key)
                            ok = False
                        if ok:
                            succeeded.add(key)
                        else:
                            failed_keys.add(key)
                            # fail-fast: stop siblings on first final failure
                            if not ctx.cancel_event.is_set():
                                for req in list(ctx.running_reqs.values()):
                                    await self._runner.kill(req)
                                for h, k2 in list(running.items()):
                                    if k2 != key:
                                        h.cancel()
                elif pending:
                    # nothing running and nothing ready: remaining tasks depend
                    # on failed ones -> unreachable
                    break
                elif not pending:
                    break
        finally:
            # ---- finalize ----
            async with self._db.session() as session:
                run = await session.get(Run, run_id)
                if run:
                    if ctx.cancel_event.is_set():
                        run.status = "cancelled"
                        self.metrics["runs_cancelled"] += 1
                    elif failed_keys:
                        run.status = "failed"
                        run.error = f"task(s) failed: {', '.join(sorted(failed_keys))}"
                        run.finished_at = _utcnow()
                        self.metrics["runs_failed"] += 1
                        for key in pending:
                            await session.execute(
                                update(TaskRun)
                                .where(
                                    TaskRun.run_id == run_id,
                                    TaskRun.task_key == key,
                                    TaskRun.status == "pending",
                                )
                                .values(status="skipped")
                            )
                    elif not pending and not failed_keys:
                        run.status = "succeeded"
                        run.finished_at = _utcnow()
                        self.metrics["runs_succeeded"] += 1
                    await session.commit()
            # NOTE: run workspaces are intentionally retained for post-run
            # scans (POST /runs/{id}/scan); retention/cleanup policy is
            # documented as a future improvement.

    async def _force_cancel(self, ctx: RunContext, reason: str) -> None:
        ctx.cancel_event.set()
        for req in list(ctx.running_reqs.values()):
            await self._runner.kill(req)
        for handle in list(ctx.handles):
            handle.cancel()
        log.warning("run %s force-cancelled: %s", ctx.run_id, reason)