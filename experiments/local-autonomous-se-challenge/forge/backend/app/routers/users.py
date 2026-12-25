"""User management (admin only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select, func

from app.api_utils import audit
from app.deps import get_current_user, get_session, get_settings_dep
from app.models import User, utcnow
from app.rbac import require_perm
from app.schemas import UserCreate, UserUpdate, UserRead
from app.security import hash_password

router = APIRouter(prefix="/users", tags=["users"])


@router.get("", response_model=list[UserRead])
async def list_users(
    _user: User = Depends(require_perm("user:manage")),
    session=Depends(get_session),
):
    rows = (await session.execute(select(User).order_by(User.id))).scalars().all()
    return rows


@router.post("", response_model=UserRead, status_code=201)
async def create_user(
    body: UserCreate,
    current: User = Depends(require_perm("user:manage")),
    session=Depends(get_session),
):
    existing = (
        await session.execute(select(User).where(User.username == body.username))
    ).scalars().first()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="username already exists")
    user = User(
        username=body.username,
        password_hash=hash_password(body.password),
        role=body.role,
        is_active=True,
        created_at=utcnow(),
    )
    session.add(user)
    await audit(session, current.username, "user.create", f"user:{body.username}")
    await session.commit()
    await session.refresh(user)
    return user


@router.patch("/{user_id}", response_model=UserRead)
async def update_user(
    user_id: int,
    body: UserUpdate,
    current: User = Depends(require_perm("user:manage")),
    session=Depends(get_session),
):
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="user not found")

    # safety rails: no self-disable, no removal of the last admin
    if body.is_active is False and target.id == current.id:
        raise HTTPException(status_code=400, detail="cannot disable your own account")
    if body.is_active is False or (body.role is not None and body.role != "admin"):
        if target.role == "admin":
            admin_count = (
                await session.execute(
                    select(func.count()).select_from(User)
                    .where(User.role == "admin", User.is_active.is_(True))
                )
            ).scalar_one()
            if admin_count <= 1:
                raise HTTPException(status_code=400,
                                    detail="refusing to remove the last admin")

    if body.role is not None:
        target.role = body.role
    if body.is_active is not None:
        target.is_active = body.is_active
    await audit(session, current.username, "user.update", f"user:{user_id}",
                detail=f"role={target.role} active={target.is_active}")
    await session.commit()
    return target


@router.delete("/{user_id}", response_model=UserRead)
async def disable_user(
    user_id: int,
    current: User = Depends(require_perm("user:manage")),
    session=Depends(get_session),
):
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="user not found")
    if target.id == current.id:
        raise HTTPException(status_code=400, detail="cannot disable your own account")
    if target.role == "admin":
        admin_count = (
            await session.execute(
                select(func.count()).select_from(User)
                .where(User.role == "admin", User.is_active.is_(True))
            )
        ).scalar_one()
        if admin_count <= 1:
            raise HTTPException(status_code=400,
                                detail="refusing to remove the last admin")
    target.is_active = False
    await audit(session, current.username, "user.disable", f"user:{user_id}")
    await session.commit()
    return target