"""Run lifecycle: trigger, list, detail, cancel, resume."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select

from app.api_utils import audit, can_manage_project
from app.deps import get_session, get_settings_dep
from app.models import Pipeline, Project, Run, Secret, TaskRun, User
from app.pipelines import PipelineError, build_graph, parse_pipeline
from app.rbac import require_perm
from app.schemas import RunCreate, RunRead, TaskRunRead

router = APIRouter(tags=["runs"])


async def _run_to_read(session, run: Run) -> RunRead:
    tasks = (
        await session.execute(
            select(TaskRun)
            .where(TaskRun.run_id == run.id)
            .order_by(TaskRun.task_key, TaskRun.attempt)
        )
    ).scalars().all()
    read = RunRead.model_validate(run)
    read.task_runs = [TaskRunRead.model_validate(t) for t in tasks]
    return read


@router.post("/pipelines/{pipeline_id}/runs", response_model=RunRead, status_code=201)
async def trigger_run(
    pipeline_id: int,
    request: Request,
    body: RunCreate | None = None,
    user: User = Depends(require_perm("run:trigger")),
    session=Depends(get_session),
):
    trigger = (body.trigger if body else None) or "manual"
    pipeline = await session.get(Pipeline, pipeline_id)
    if pipeline is None:
        raise HTTPException(status_code=404, detail="pipeline not found")
    project = await session.get(Project, pipeline.project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    if not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted for this project")

    # re-validate at trigger time (the stored YAML may have been edited elsewhere)
    try:
        spec = parse_pipeline(pipeline.yaml_def)
        build_graph(spec)
    except PipelineError as exc:
        raise HTTPException(status_code=400, detail={"errors": exc.errors})

    for name in spec.secrets:
        row = (
            await session.execute(
                select(Secret).where(
                    Secret.project_id == project.id, Secret.name == name
                )
            )
        ).scalars().first()
        if row is None:
            raise HTTPException(
                status_code=400,
                detail=f"secret {name!r} is referenced but not defined in the vault",
            )

    run = Run(
        pipeline_id=pipeline.id, status="queued", trigger=trigger,
        created_by=user.id,
    )
    session.add(run)
    await session.flush()  # assign run.id
    await audit(session, user.username, "run.trigger", f"run:{run.id}")
    await session.commit()

    await request.app.state.executor.trigger(run.id)
    return await _run_to_read(session, run)


@router.get("/runs", response_model=list[RunRead])
async def list_runs(
    project_id: int | None = None,
    run_status: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    _user: User = Depends(require_perm("run:read")),
    session=Depends(get_session),
):
    q = select(Run).order_by(Run.id.desc()).limit(limit)
    if project_id is not None:
        q = q.join(Pipeline, Run.pipeline_id == Pipeline.id).where(
            Pipeline.project_id == project_id
        )
    if run_status is not None:
        q = q.where(Run.status == run_status)
    rows = (await session.execute(q)).scalars().all()
    return [RunRead.model_validate(r) for r in rows]


@router.get("/runs/{run_id}", response_model=RunRead)
async def get_run(
    run_id: int,
    _user: User = Depends(require_perm("run:read")),
    session=Depends(get_session),
):
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return await _run_to_read(session, run)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(
    run_id: int,
    request: Request,
    user: User = Depends(require_perm("run:cancel")),
    session=Depends(get_session),
):
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status in ("succeeded", "failed", "cancelled"):
        raise HTTPException(status_code=409, detail=f"run already {run.status}")
    cancelled = await request.app.state.executor.cancel(run_id)
    if not cancelled:
        raise HTTPException(status_code=409, detail="run is not active in this process")
    await audit(session, user.username, "run.cancel", f"run:{run_id}")
    await session.commit()
    return {"message": f"cancel requested for run {run_id}"}


@router.post("/runs/{run_id}/resume", response_model=RunRead)
async def resume_run(
    run_id: int,
    request: Request,
    user: User = Depends(require_perm("run:trigger")),
    session=Depends(get_session),
):
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    pipeline = await session.get(Pipeline, run.pipeline_id)
    project = await session.get(Project, pipeline.project_id) if pipeline else None
    if project is not None and not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted for this project")
    if run.status == "succeeded":
        raise HTTPException(status_code=409, detail="run already succeeded")

    run.status = "queued"
    run.error = None
    run.finished_at = None
    await audit(session, user.username, "run.resume", f"run:{run_id}")
    await session.commit()

    resumed = await request.app.state.executor.resume(run.id)
    if not resumed:
        raise HTTPException(status_code=409, detail="run is still active")
    return await _run_to_read(session, run)