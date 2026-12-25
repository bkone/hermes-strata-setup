"""Secrets vault API: metadata out, ciphertext in. Plaintext is never returned."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select

from app.api_utils import audit, can_manage_project
from app.deps import get_session
from app.models import Project, Secret, User, utcnow
from app.rbac import require_perm
from app.schemas import SecretCreate, SecretRead
from app.vault import SecretVault

router = APIRouter(prefix="/projects/{project_id}/secrets", tags=["secrets"])


async def _project_or_404(session, project_id: int) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return project


@router.get("", response_model=list[SecretRead])
async def list_secrets(
    project_id: int,
    _user: User = Depends(require_perm("secret:read_meta")),
    session=Depends(get_session),
):
    await _project_or_404(session, project_id)
    rows = (
        await session.execute(
            select(Secret).where(Secret.project_id == project_id).order_by(Secret.name)
        )
    ).scalars().all()
    return rows  # metadata only: id, name, created_at — no value material


@router.post("", response_model=SecretRead, status_code=201)
async def create_secret(
    project_id: int,
    body: SecretCreate,
    request: Request,
    user: User = Depends(require_perm("secret:write")),
    session=Depends(get_session),
):
    project = await _project_or_404(session, project_id)
    if not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted for this project")
    existing = (
        await session.execute(
            select(Secret).where(
                Secret.project_id == project_id, Secret.name == body.name
            )
        )
    ).scalars().first()
    if existing:
        raise HTTPException(status_code=409, detail="secret already exists; use PUT")

    vault: SecretVault = request.app.state.vault
    nonce, ciphertext = vault.encrypt(
        SecretVault.aad(project_id, body.name), body.value.encode("utf-8")
    )
    secret = Secret(
        project_id=project_id, name=body.name, nonce=nonce, ciphertext=ciphertext,
        created_by=user.id, created_at=utcnow(),
    )
    session.add(secret)
    await audit(session, user.username, "secret.create", f"project:{project_id}/secret:{body.name}")
    await session.commit()
    await session.refresh(secret)
    return secret


@router.put("/{name}", response_model=SecretRead)
async def upsert_secret(
    project_id: int,
    name: str,
    body: SecretCreate,
    request: Request,
    user: User = Depends(require_perm("secret:write")),
    session=Depends(get_session),
):
    if name != body.name:
        raise HTTPException(status_code=400, detail="name in body must match path")
    project = await _project_or_404(session, project_id)
    if not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted for this project")
    vault: SecretVault = request.app.state.vault
    nonce, ciphertext = vault.encrypt(
        SecretVault.aad(project_id, name), body.value.encode("utf-8")
    )
    existing = (
        await session.execute(
            select(Secret).where(
                Secret.project_id == project_id, Secret.name == name
            )
        )
    ).scalars().first()
    if existing:
        existing.nonce = nonce
        existing.ciphertext = ciphertext
        await audit(session, user.username, "secret.update", f"project:{project_id}/secret:{name}")
        await session.commit()
        return existing
    secret = Secret(
        project_id=project_id, name=name, nonce=nonce, ciphertext=ciphertext,
        created_by=user.id, created_at=utcnow(),
    )
    session.add(secret)
    await audit(session, user.username, "secret.create", f"project:{project_id}/secret:{name}")
    await session.commit()
    await session.refresh(secret)
    return secret


@router.delete("/{name}", status_code=204)
async def delete_secret(
    project_id: int,
    name: str,
    user: User = Depends(require_perm("secret:write")),
    session=Depends(get_session),
):
    project = await _project_or_404(session, project_id)
    if not can_manage_project(user, project):
        raise HTTPException(status_code=403, detail="not permitted for this project")
    row = (
        await session.execute(
            select(Secret).where(
                Secret.project_id == project_id, Secret.name == name
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="secret not found")
    await session.delete(row)
    await audit(session, user.username, "secret.delete", f"project:{project_id}/secret:{name}")
    await session.commit()