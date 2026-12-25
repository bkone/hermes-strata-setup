"""Shared FastAPI dependencies: DB session, current user, settings.

Settings come from app.state so tests can inject their own configuration.
"""

from __future__ import annotations

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import User
from app.security import AuthError, decode_access_token


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


async def get_session(request: Request):
    db = request.app.state.database
    async with db.session() as session:
        yield session


def extract_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return None


async def _resolve_user(request: Request, token: str) -> User:
    settings = request.app.state.settings
    try:
        payload = decode_access_token(token, settings.jwt_secret or "")
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    user_id = int(payload.get("sub", 0))
    async with request.app.state.database.session() as session:
        user = await session.get(User, user_id)
        if user is None or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="user unknown or disabled",
            )
        return user


async def get_current_user(request: Request) -> User:
    token = extract_token(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing access token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await _resolve_user(request, token)


async def get_user_by_token(request: Request, token: str) -> User:
    """Same resolution path, explicit token (WebSocket handshake)."""
    return await _resolve_user(request, token)