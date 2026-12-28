"""Live uvicorn + real WebSocket HTTP smoke test (no external model calls).

Usage (from C:\\CoralChatHub\\hub):
  .venv\\Scripts\\python.exe backend\\tests\\live_smoke.py
Uses a disposable temp data/tasks directory and an ephemeral local port.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import websockets

HUB_DIR = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def _run(port: int, env: dict, root: Path) -> dict:
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10.0, trust_env=False) as http:
        for _ in range(100):
            try:
                r = await http.get("/api/health")
                if r.status_code == 200:
                    break
            except Exception:
                await asyncio.sleep(0.1)
        else:
            raise RuntimeError("uvicorn did not become healthy")
        print("[smoke] health ok", file=sys.stderr, flush=True)
        tokens = json.loads((root / "data" / "tokens.local.json").read_text(encoding="utf-8"))
        owner = {"Authorization": f"Bearer {tokens['owner']}"}
        created = await http.post("/api/rooms", headers=owner, json={
            "title": "Live uvicorn smoke 房间",
            "initial_prompt": "验证真实 uvicorn + WebSocket 广播",
            "stop_criteria": "Mock 双签完成",
            "max_turns": 6,
            "starter": "xiaoyu",
            "adapter_xiaoqi": "mock",
            "adapter_xiaoyu": "mock",
            "auto_start": False,
        })
        created.raise_for_status()
        room_id = created.json()["room"]["id"]
        print(f"[smoke] room created: {room_id}", file=sys.stderr, flush=True)
        url = f"ws://127.0.0.1:{port}/ws/rooms/{room_id}?token={tokens['xiaoyu']}"
        events = []
        async with websockets.connect(url, origin="http://127.0.0.1:5173", open_timeout=5, proxy=None) as ws:
            snapshot = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            assert snapshot["event"] == "room_snapshot"
            print("[smoke] ws snapshot ok", file=sys.stderr, flush=True)
            started = await http.post(f"/api/rooms/{room_id}/start", headers=owner, json={})
            started.raise_for_status()
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                events.append(ev["event"])
                if ev["event"] == "report_ready":
                    report_ws = ev["report"]
                    break
        print(f"[smoke] ws events received: {len(events)}", file=sys.stderr, flush=True)
        final = await http.get(f"/api/rooms/{room_id}", headers=owner)
        final.raise_for_status()
        data = final.json()
        return {
            "room_id": room_id,
            "status": data["room"]["status"],
            "turn_count": data["room"]["turn_count"],
            "latest_report": data["latest_report"],
            "ws_event_types": sorted(set(events)),
            "ws_report_matches_http": report_ws == data["latest_report"],
        }


def main() -> int:
    port = _free_port()
    root = Path(tempfile.mkdtemp(prefix="coral_live_smoke_"))
    env = os.environ.copy()
    env.update({
        "CORAL_HUB_DATA_DIR": str(root / "data"),
        "CORAL_HUB_TASKS_DIR": str(root / "tasks"),
        "CORAL_HUB_ROOMS_DIR": str(root / "rooms"),
        "CORAL_DSH_HOME": str(root / "dsh_home"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
    })
    env.pop("DEEPSEEK_API_KEY", None)
    stdout_path = root / "uvicorn.stdout.log"
    stderr_path = root / "uvicorn.stderr.log"
    cmd = [
        sys.executable, "-m", "uvicorn", "backend.main:app",
        "--host", "127.0.0.1", "--port", str(port), "--workers", "1", "--no-access-log",
    ]
    with open(stdout_path, "w", encoding="utf-8") as out, open(stderr_path, "w", encoding="utf-8") as err:
        proc = subprocess.Popen(cmd, cwd=str(HUB_DIR), env=env, stdout=out, stderr=err)
        try:
            result = asyncio.run(_run(port, env, root))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    result["live_uvicorn_returncode"] = proc.returncode
    result["stderr_tail"] = stderr_path.read_text(encoding="utf-8", errors="replace")[-500:]
    result["temp_root"] = str(root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    assert result["status"] == "COMPLETED" and result["turn_count"] == 4
    assert result["latest_report"]["final_status"] == "COMPLETED"
    assert result["ws_report_matches_http"] is True
    assert result["ws_event_types"] and "report_ready" in result["ws_event_types"]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
