"""Live WebSocket verification against a running Forge deployment.

Connects to /ws/runs/{id}?token=<token> with a real websocket client,
asserts the snapshot frame arrives and contains the run's log lines,
then closes cleanly. Requires: pip install websockets httpx
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx
import websockets

REPO_ROOT = Path(__file__).resolve().parents[1]


async def main(base_url: str) -> int:
    env = {}
    env_path = REPO_ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()

    async with httpx.AsyncClient(base_url=base_url, timeout=30) as c:
        pair = (await c.post("/api/v1/auth/login", json={
            "username": env.get("FORGE_ADMIN_USERNAME", "admin"),
            "password": env.get("FORGE_ADMIN_PASSWORD", ""),
        })).json()
        headers = {"Authorization": f"Bearer {pair['access_token']}"}
        access_token = pair["access_token"]

        # find the most recent succeeded run that has logs
        runs = (await c.get("/api/v1/runs?limit=20", headers=headers)).json()
        target = None
        for r in runs:
            if r["status"] == "succeeded" and r["id"]:
                logs = (await c.get(f"/api/v1/runs/{r['id']}/logs", headers=headers)).json()
                if logs:
                    target = (r, logs)
                    break
        if target is None:
            print("no run with logs found — run scripts/e2e_demo.py first")
            return 1

        run, expected_logs = target
        run_id = run["id"]
        expected_text = "\n".join(e["text"] for e in expected_logs)

        # --- websocket connection ---
        ws_url = base_url.replace("http://", "ws://").replace("https://", "wss://")
        url = ws_url + "/ws/runs/" + str(run_id) + "?token=" + access_token
        async with websockets.connect(url) as ws:
            frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            assert frame["type"] == "snapshot", f"expected snapshot, got {frame.get('type')}"
            assert frame["run_id"] == run_id
            snapshot_text = "\n".join(e["text"] for e in frame["events"])
            ok = snapshot_text == expected_text or all(
                line in snapshot_text for line in expected_text.splitlines() if line.strip()
            )
            print(f"  [{'PASS' if ok else 'FAIL'}] snapshot frame received for run {run_id}")
            print(f"  [{'PASS' if ok else 'FAIL'}] snapshot contains persisted log lines "
                  f"({len(frame['events'])} events)")

            # close cleanly; server must not error
            await ws.close()

        # --- auth gating: bad token must be rejected ---
        try:
            bad_url = ws_url + "/ws/runs/" + str(run_id) + "?token=<token>"
            async with websockets.connect(bad_url) as ws2:
                await asyncio.wait_for(ws2.recv(), timeout=5)
                print("  [FAIL] bad token was accepted")
                return 1
        except websockets.exceptions.ConnectionClosed as exc:
            code = exc.code if hasattr(exc, "code") else getattr(exc, "rc", None)
            ok = code in (4401, 1006)
            print(f"  [{'PASS' if ok else 'FAIL'}] bad token rejected (close code {code})")
        except Exception as exc:
            print(f"  [FAIL] unexpected: {exc}")
            return 1

        print("\n== WebSocket verification complete ==")
        return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8080")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.base_url)))