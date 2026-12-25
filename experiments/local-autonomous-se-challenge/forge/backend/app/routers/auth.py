"""Auth routes: login (rate-limited), refresh (rotating), me, logout."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select

from app.deps import get_current_user, get_settings_dep
from app.models import AuditEvent, RefreshToken, User, ensure_utc, utcnow
from app.schemas import LoginRequest, RefreshRequest, TokenPair, UserRead
from app.security import (
    hash_token,
    issue_access_token,
    new_refresh_token,
    refresh_expiry,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenPair)
async def login(body: LoginRequest, request: Request, settings=Depends(get_settings_dep)):
    client_host = request.client.host if request.client else "unknown"
    limiter = request.app.state.limiter
    if not await limiter.allow(client_host):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many login attempts; slow down",
        )

    async with request.app.state.database.session() as session:
        user = (
            await session.execute(select(User).where(User.username == body.username))
        ).scalars().first()
        ok = user is not None and user.is_active and verify_password(body.password, user.password_hash)
        if not ok:
            session.add(AuditEvent(
                actor=body.username, action="auth.login", target=body.username,
                outcome="error", detail="unknown user or bad password",
            ))
            await session.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials"
            )
        token, expires_in = issue_access_token(
            user.id, user.role, settings.jwt_secret or "", settings.jwt_ttl_minutes
        )
        refresh = new_refresh_token()
        session.add(RefreshToken(
            token_hash=hash_token(refresh), user_id=user.id,
            expires_at=refresh_expiry(settings.refresh_ttl_days), created_at=utcnow(),
        ))
        session.add(AuditEvent(
            actor=user.username, action="auth.login", target=f"user:{user.id}",
            outcome="ok",
        ))
        await session.commit()

    await limiter.reset(client_host)
    return TokenPair(access_token=token, refresh_token=refresh, expires_in=expires_in)


@router.post("/refresh", response_model=TokenPair)
async def refresh(body: RefreshRequest, request: Request, settings=Depends(get_settings_dep)):
    token_hash = hash_token(body.refresh_token)
    async with request.app.state.database.session() as session:
        row = (
            await session.execute(
                select(RefreshToken).where(RefreshToken.token_hash == token_hash)
            )
        ).scalars().first()
        if row is None or row.used_at is not None or ensure_utc(row.expires_at) < utcnow():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="refresh token invalid, used, or expired",
            )
        user = await session.get(User, row.user_id)
        if user is None or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="user unknown or disabled",
            )
        row.used_at = utcnow()  # rotation: the old token dies here
        new_refresh = new_refresh_token()
        session.add(RefreshToken(
            token_hash=hash_token(new_refresh), user_id=user.id,
            expires_at=refresh_expiry(settings.refresh_ttl_days), created_at=utcnow(),
        ))
        await session.commit()

    token, expires_in = issue_access_token(
        user.id, user.role, settings.jwt_secret or "", settings.jwt_ttl_minutes
    )
    return TokenPair(access_token=token, refresh_token=new_refresh, expires_in=expires_in)


@router.get("/me", response_model=UserRead)
async def me(user: User = Depends(get_current_user)):
    return user


@router.post("/logout")
async def logout(request: Request):
    """Revoke the presented refresh token (best-effort)."""
    token = request.query_params.get("token", "")
    if token:
        async with request.app.state.database.session() as session:
            row = (
                await session.execute(
                    select(RefreshToken).where(
                        RefreshToken.token_hash == hash_token(token)
                    )
                )
            ).scalars().first()
            if row is not None and row.used_at is None:
                row.used_at = utcnow()
                await session.commit()
                return {"message": "refresh token revoked"}
    return {"message": "nothing to revoke"}