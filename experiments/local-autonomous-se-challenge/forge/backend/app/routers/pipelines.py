"""Pipeline CRUD + validation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from app.api_utils import audit, can_manage_project
from app.deps import get_current_user, get_session
from app.models import Pipeline, Project, User, utcnow
from app.pipelines import PipelineError, build_graph, validate_pipeline
from app.rbac import require_perm
from app.schemas import PipelineCreate, PipelineRead, ValidationResponse

router = APIRouter(prefix="", tags=["pipelines"])


async def _load_pipeline(session, pipeline_id: int) -> Pipeline:
    pipeline = await session.get(Pipeline, pipeline_id)
    if pipeline is None:
        raise HTTPException(status_code=404, detail="pipeline not found")
    return pipeline


async def _project_of(session, pipeline: Pipeline):
    project = await session.get(Project, pipeline.project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return project


@router.get("/projects/{project_id}/pipelines", response_model=list[PipelineRead])
async def list_pipelines(
    project_id: int,
    _user: User = Depends(require_perm("pipeline:read")),
    session=Depends(get_session),
):
    rows = (
        await session.execute(
            select(Pipeline).where(Pipeline.project_id == project_id).order_by(Pipeline.id)
        )
    ).scalars().all()
    return rows


@router.post("/projects/{project_id}/pipelines", response_model=PipelineRead,
             status_code=201)
async def create_pipeline(
    project_id: int,
    body: PipelineCreate,
    user: User = Depends(require_perm("pipeline:write")),
    session=Depends(get_session),
):
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    if not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted for this project")
    existing = (
        await session.execute(
            select(Pipeline).where(
                Pipeline.project_id == project_id, Pipeline.name == body.name
            )
        )
    ).scalars().first()
    if existing:
        raise HTTPException(status_code=409, detail="pipeline name already exists")
    ok, errors = validate_pipeline(body.yaml_def)
    if not ok:
        raise HTTPException(status_code=400, detail={"errors": errors})
    pipeline = Pipeline(
        project_id=project_id, name=body.name, yaml_def=body.yaml_def,
        version=1, created_by=user.id, updated_at=utcnow(),
    )
    session.add(pipeline)
    await audit(session, user.username, "pipeline.create", f"pipeline:{body.name}")
    await session.commit()
    await session.refresh(pipeline)
    return pipeline


@router.get("/pipelines/{pipeline_id}", response_model=PipelineRead)
async def get_pipeline(
    pipeline_id: int,
    _user: User = Depends(require_perm("pipeline:read")),
    session=Depends(get_session),
):
    return await _load_pipeline(session, pipeline_id)


@router.put("/pipelines/{pipeline_id}", response_model=PipelineRead)
async def update_pipeline(
    pipeline_id: int,
    body: PipelineCreate,
    user: User = Depends(require_perm("pipeline:write")),
    session=Depends(get_session),
):
    pipeline = await _load_pipeline(session, pipeline_id)
    project = await _project_of(session, pipeline)
    if not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted for this project")
    ok, errors = validate_pipeline(body.yaml_def)
    if not ok:
        raise HTTPException(status_code=400, detail={"errors": errors})
    pipeline.yaml_def = body.yaml_def
    if body.name != pipeline.name:
        pipeline.name = body.name
    pipeline.version += 1
    pipeline.updated_at = utcnow()
    await audit(session, user.username, "pipeline.update", f"pipeline:{pipeline.name}")
    await session.commit()
    return pipeline


@router.post("/pipelines/{pipeline_id}/validate", response_model=ValidationResponse)
async def validate_existing(
    pipeline_id: int,
    _user: User = Depends(require_perm("pipeline:read")),
    session=Depends(get_session),
):
    pipeline = await _load_pipeline(session, pipeline_id)
    ok, errors = validate_pipeline(pipeline.yaml_def)
    return ValidationResponse(ok=ok, errors=errors)


@router.delete("/pipelines/{pipeline_id}", status_code=204)
async def delete_pipeline(
    pipeline_id: int,
    user: User = Depends(require_perm("pipeline:write")),
    session=Depends(get_session),
):
    pipeline = await _load_pipeline(session, pipeline_id)
    project = await _project_of(session, pipeline)
    if not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted for this project")
    await session.delete(pipeline)
    await audit(session, user.username, "pipeline.delete", f"pipeline:{pipeline.name}")
    await session.commit()