"""In-container WS probe: bypasses nginx, talks to uvicorn on 127.0.0.1:8000.
Stdlib-only for the REST part (httpx is not in the runtime image)."""

import asyncio
import json
import os
import urllib.request


def post_json(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


async def main():
    import websockets

    pair = post_json("http://127.0.0.1:8000/api/v1/auth/login", {
        "username": os.environ.get("FORGE_ADMIN_USERNAME", "admin"),
        "password": os.environ.get("FORGE_ADMIN_PASSWORD", ""),
    })
    token = pair["access_token"]
    runs = get_json("http://127.0.0.1:8000/api/v1/runs?limit=5", token)
    run = next((r for r in runs if r["status"] == "succeeded"), None)
    if run is None:
        print("no succeeded run found")
        return 1
    url = "ws://127.0.0.1:8000/ws/runs/" + str(run["id"]) + "?token=" + token
    try:
        async with websockets.connect(url) as ws:
            frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=8))
            print("direct WS OK:", frame.get("type"), "events:", len(frame.get("events", [])))
    except Exception as exc:
        print("direct WS FAILED:", type(exc).__name__, str(exc)[:200])
    return 0


asyncio.run(main())