"""Log retrieval (REST) and live streaming (WebSocket)."""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import select

from app.deps import get_session, get_user_by_token
from app.models import LogEvent, Run, User
from app.rbac import has_perm, require_perm
from app.schemas import RunRead

router = APIRouter(tags=["logs"])
ws_router = APIRouter(tags=["logs"])


@router.get("/runs/{run_id}/logs")
async def get_logs(
    run_id: int,
    task_key: str | None = None,
    since_seq: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=2000),
    _user: User = Depends(require_perm("run:read")),
    session=Depends(get_session),
):
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    q = select(LogEvent).where(LogEvent.run_id == run_id)
    if task_key:
        q = q.where(LogEvent.task_key == task_key)
    if since_seq:
        q = q.where(LogEvent.seq > since_seq)
    q = q.order_by(LogEvent.task_key, LogEvent.seq).limit(limit)
    rows = (await session.execute(q)).scalars().all()
    return [
        {
            "task_key": r.task_key,
            "seq": r.seq,
            "stream": r.stream,
            "text": r.text,
            "ts": r.ts.isoformat() if r.ts else None,
        }
        for r in rows
    ]


@ws_router.websocket("/ws/runs/{run_id}")
async def stream_logs(websocket: WebSocket, run_id: int, token: str = Query(...)):
    await websocket.accept()
    app = websocket.app
    try:
        user = await get_user_by_token(websocket, token)
    except HTTPException:
        await websocket.close(code=4401)
        return
    if not has_perm(user.role, "run:read"):
        await websocket.close(code=4403)
        return

    async with app.state.database.session() as session:
        run = await session.get(Run, run_id)
        if run is None:
            await websocket.close(code=4404)
            return
        recent = (
            await session.execute(
                select(LogEvent)
                .where(LogEvent.run_id == run_id)
                .order_by(LogEvent.id.desc())
                .limit(200)
            )
        ).scalars().all()
        snapshot = [
            {
                "task_key": e.task_key, "seq": e.seq, "stream": e.stream,
                "text": e.text, "ts": e.ts.isoformat() if e.ts else None,
            }
            for e in reversed(recent)
        ]
    await websocket.send_json({"type": "snapshot", "run_id": run_id, "events": snapshot})

    async def _stream_events():
        async with app.state.hub.stream(run_id) as stream:
            async for event in stream:
                await websocket.send_json(event)

    async def _watch_disconnect():
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                return

    streamer = asyncio.create_task(_stream_events())
    watcher = asyncio.create_task(_watch_disconnect())
    try:
        # whichever finishes first (client disconnect or stream end) wins
        await asyncio.wait({streamer, watcher}, timeout=None)
    finally:
        streamer.cancel()
        watcher.cancel()
        await asyncio.gather(streamer, watcher, return_exceptions=True)