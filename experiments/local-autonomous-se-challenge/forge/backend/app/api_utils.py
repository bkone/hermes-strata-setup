"""Small shared helpers for routers."""

from __future__ import annotations

import re

from app.models import AuditEvent, Project, User

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    slug = _SLUG_RE.sub("-", name.lower()).strip("-")[:64]
    return slug or "project"


def can_manage_project(user: User, project: Project) -> bool:
    return user.role == "admin" or project.owner_id == user.id


async def audit(session, actor: str, action: str, target: str,
                outcome: str = "ok", detail: str = "") -> None:
    session.add(AuditEvent(
        actor=actor, action=action, target=target, outcome=outcome, detail=detail,
    ))