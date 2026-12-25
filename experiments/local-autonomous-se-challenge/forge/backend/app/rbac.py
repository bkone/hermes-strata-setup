"""RBAC: role → permission matrix and FastAPI enforcement dependency."""

from __future__ import annotations

from fastapi import Depends, HTTPException, status
from sqlalchemy import select

from app.deps import get_current_user, get_session
from app.models import AuditEvent, User

ALL_PERMISSIONS = {
    "user:manage",
    "project:write",
    "project:read",
    "pipeline:write",
    "pipeline:read",
    "run:trigger",
    "run:cancel",
    "run:read",
    "secret:write",
    "secret:read_meta",
    "scan:run",
    "audit:read",
}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "admin": set(ALL_PERMISSIONS),
    "developer": {
        "project:write",
        "project:read",
        "pipeline:write",
        "pipeline:read",
        "run:trigger",
        "run:cancel",
        "run:read",
        "secret:write",
        "secret:read_meta",
        "scan:run",
    },
    "viewer": {
        "project:read",
        "pipeline:read",
        "run:read",
        "run:cancel",
        "secret:read_meta",
        "scan:run",
    },
}


def has_perm(role: str, perm: str) -> bool:
    return role in ROLE_PERMISSIONS and perm in ROLE_PERMISSIONS[role]


def require_perm(perm: str):
    """Dependency factory: 403 unless the caller's role grants `perm`."""

    async def _check(
        user: User = Depends(get_current_user),
        session=Depends(get_session),
    ) -> User:
        if has_perm(user.role, perm):
            return user
        session.add(
            AuditEvent(
                actor=user.username,
                action=f"authz.{perm}",
                target=f"user:{user.id}",
                outcome="denied",
                detail=f"role {user.role!r} lacks {perm!r}",
            )
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"role {user.role!r} is not permitted to {perm}",
        )

    return _check