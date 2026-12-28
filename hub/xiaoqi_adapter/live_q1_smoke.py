"""Live 1-turn smoke test for Xiao Qi's AntigravityQ1Adapter (reuses Google AI Pro).

Usage (from hub directory):
  .venv\\Scripts\\python.exe xiaoqi_adapter\\live_q1_smoke.py

Requires <data_dir>\\q1_bridge.local.json (synced via sync_q1_bridge.py) or
ANTIGRAVITY_LS_ADDRESS + ANTIGRAVITY_CSRF_TOKEN in environment.
Never prints csrf_token.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Mapping

HUB_DIR = Path(__file__).resolve().parents[1]
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from backend.adapters.base import DispatchContext
from backend.config import Settings
from xiaoqi_adapter import AntigravityQ1Adapter


def resolve_bridge_file(env: Mapping[str, str] | None = None) -> Path:
    """Resolve `q1_bridge.local.json` from Settings (loads .env) or isolated env mapping."""
    if env is None:
        return Settings.from_env().data_dir / "q1_bridge.local.json"
    hub_dir = Path(env.get("CORAL_HUB_DIR") or str(HUB_DIR)).resolve()
    data_dir = Path(env.get("CORAL_HUB_DATA_DIR") or str(hub_dir / "data"))
    return data_dir / "q1_bridge.local.json"


async def _run() -> dict:
    bridge_file = resolve_bridge_file()
    adapter = AntigravityQ1Adapter(bridge_file=bridge_file, poll_interval_sec=0.8)
    ping = await adapter.ping()
    if not ping.get("reachable"):
        raise RuntimeError(f"Q1 bridge not reachable: {ping}")

    ctx = DispatchContext(
        dispatch_id="live-q1-smoke-1",
        room_id="R-SMOKE-Q1",
        room={
            "id": "R-SMOKE-Q1",
            "title": "Q1 结构化双签活体联调",
            "task_mode": "discuss",
            "max_turns": 6,
            "stop_criteria": "确认小七 Q1 适配器能输出合法 coral-control 尾部块",
        },
        messages=[
            {
                "seq": 1,
                "msg_id": "owner-cmd-1",
                "sender": "owner",
                "kind": "owner_cmd",
                "content": "请用一句不超过30字的中文回复确认小七 Q1 通道就绪，不要调用任何工具，并在末尾附带合法 coral-control 块（kind 填 proposal）。",
            }
        ],
        agent="xiaoqi",
        other_agent="xiaoyu",
        turn_no=1,
        timeout_sec=90.0,
        trigger_session_id=None,
        workspace_dir=Path(tempfile.gettempdir()) / "coral_q1_smoke",
        write_scope=[],
    )
    res = await adapter.dispatch(ctx)
    return {
        "ping": ping,
        "kind": res.kind,
        "content": res.content,
        "mentions": res.mentions,
        "reply_to": res.reply_to,
        "refs": res.refs,
        "runtime_backend": res.runtime_backend,
        "backend_note": res.backend_note,
    }


def main() -> int:
    out = asyncio.run(_run())
    print(json.dumps(out, ensure_ascii=False, indent=2))
    assert out["content"]
    assert "control_parsed=True" in out["backend_note"]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
