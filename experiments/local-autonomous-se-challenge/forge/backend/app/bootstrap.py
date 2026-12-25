"""Bootstrap: create the admin account on first start (if configured)."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app.config import Settings
from app.models import AuditEvent, User, utcnow
from app.security import hash_password

log = logging.getLogger(__name__)


async def ensure_admin(session, settings: Settings) -> None:
    if not settings.admin_username or not settings.admin_password:
        log.warning("no admin credentials configured; skipping bootstrap")
        return
    existing = (
        await session.execute(select(User).where(User.username == settings.admin_username))
    ).scalars().first()
    if existing:
        return
    session.add(User(
        username=settings.admin_username,
        password_hash=hash_password(settings.admin_password),
        role="admin",
        is_active=True,
        created_at=utcnow(),
    ))
    session.add(AuditEvent(
        actor="system", action="bootstrap.admin", target=settings.admin_username,
        outcome="ok", detail="admin account created",
    ))
    await session.commit()
    log.info("bootstrap: admin account '%s' created", settings.admin_username)