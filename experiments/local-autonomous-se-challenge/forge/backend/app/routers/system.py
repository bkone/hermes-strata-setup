"""System endpoints: executor metrics and audit trail."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select

from app.deps import get_current_user, get_session
from app.models import AuditEvent, User
from app.rbac import require_perm

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/metrics")
async def metrics(request: Request, _user: User = Depends(get_current_user)):
    executor = request.app.state.executor
    return executor.snapshot()


@router.get("/audit")
async def audit_log(
    limit: int = Query(100, ge=1, le=500),
    _user: User = Depends(require_perm("audit:read")),
    session=Depends(get_session),
):
    rows = (
        await session.execute(
            select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
        )
    ).scalars().all()
    return rows