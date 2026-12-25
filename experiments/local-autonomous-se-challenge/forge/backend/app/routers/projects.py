"""Project CRUD with ownership + RBAC."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, delete

from app.api_utils import audit, can_manage_project, slugify
from app.deps import get_current_user, get_session
from app.models import Pipeline, Project, Run, Secret, TaskRun, User, utcnow
from app.rbac import require_perm
from app.schemas import ProjectCreate, ProjectUpdate, ProjectRead

router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("", response_model=list[ProjectRead])
async def list_projects(
    _user: User = Depends(get_current_user),
    session=Depends(get_session),
):
    rows = (await session.execute(select(Project).order_by(Project.id))).scalars().all()
    return rows


@router.post("", response_model=ProjectRead, status_code=201)
async def create_project(
    body: ProjectCreate,
    user: User = Depends(require_perm("project:write")),
    session=Depends(get_session),
):
    slug = slugify(body.name)
    # ensure uniqueness
    suffix = 2
    while (
        await session.execute(select(Project).where(Project.slug == slug))
    ).scalars().first():
        slug = f"{slugify(body.name)}-{suffix}"
        suffix += 1
    project = Project(
        name=body.name, slug=slug, description=body.description,
        owner_id=user.id, created_at=utcnow(),
    )
    session.add(project)
    await audit(session, user.username, "project.create", f"project:{slug}")
    await session.commit()
    await session.refresh(project)
    return project


@router.get("/{project_id}", response_model=ProjectRead)
async def get_project(
    project_id: int,
    _user: User = Depends(get_current_user),
    session=Depends(get_session),
):
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return project


@router.patch("/{project_id}", response_model=ProjectRead)
async def update_project(
    project_id: int,
    body: ProjectUpdate,
    user: User = Depends(require_perm("project:write")),
    session=Depends(get_session),
):
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    if not can_manage_project(user, project):
        await audit(session, user.username, "project.update",
                    f"project:{project.slug}", outcome="denied",
                    detail="not owner and not admin")
        raise HTTPException(status_code=403, detail="not permitted to modify this project")
    if body.name is not None:
        project.name = body.name
    if body.description is not None:
        project.description = body.description
    await audit(session, user.username, "project.update", f"project:{project.slug}")
    await session.commit()
    return project


@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: int,
    user: User = Depends(require_perm("project:write")),
    session=Depends(get_session),
):
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    if not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted to delete this project")
    pipelines = (
        await session.execute(select(Pipeline).where(Pipeline.project_id == project_id))
    ).scalars().all()
    pipeline_ids = [p.id for p in pipelines]
    run_ids = (
        await session.execute(select(Run.id).where(Run.pipeline_id.in_(pipeline_ids or [0])))
    ).scalars().all()
    await session.execute(delete(TaskRun).where(TaskRun.run_id.in_(run_ids or [0])))
    await session.execute(delete(Run).where(Run.id.in_(run_ids or [0])))
    await session.execute(delete(Pipeline).where(Pipeline.id.in_(pipeline_ids or [0])))
    await session.execute(delete(Secret).where(Secret.project_id == project_id))
    await session.delete(project)
    await audit(session, user.username, "project.delete", f"project:{project.slug}")
    await session.commit()