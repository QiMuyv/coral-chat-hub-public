"""Phase 3.2 controlled workspace write-grant & revoke fail-closed tests.

Covers:
  - Default read-only (no scope / no approval / empty intersection)
  - Valid room.write_scope ∩ newest owner approval.scope -> effective_write_scope + active_approval_id
  - Newest-approval-wins ordering (created_at DESC, id DESC; NOT union)
  - Owner-only revoke taking effect on the next turn
  - Fail-closed expiry (past UTC, naive timestamp without tz, malformed), non-owner DB row
  - Fail-closed path escapes (relative, '*', drive root, '..', cross-drive, outside workspace)
    and sensitive blacklist (.env, .git, tokens.local.json, q1_bridge.local.json, coral_hub.db, diaries)
  - Owner-only workspace_dir / effective_write_scope on GET /approvals (non-owner untouched)
  - Prompt switching in build_turn_prompt for both task and chat rooms (including Q1 soft-constraint notice)
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.adapters.base import BaseAdapter, DispatchContext, DispatchResult
from backend.tests.conftest import create_room, start_room, wait_room
from xiaoqi_adapter import build_turn_prompt


class _CapturingAdapter(BaseAdapter):
    name = "capturing"

    def __init__(self):
        self.contexts: list[DispatchContext] = []

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.contexts.append(ctx)
        return DispatchResult(
            kind="chat",
            content=f"captured effective={len(ctx.effective_write_scope)} approval={ctx.active_approval_id}",
            mentions=[ctx.other_agent],
            runtime_backend="capturing",
        )


def test_write_grant_lifecycle_intersection_newest_wins_and_revoke(hub_factory) -> None:
    cap_qi = _CapturingAdapter()
    with hub_factory(
        name="writegrant",
        overrides={("xiaoqi", "antigravity_q1"): cap_qi},
    ) as (client, tokens, headers, settings):
        created = create_room(
            client,
            headers,
            title="受控写权限联调",
            room_type="chat",
            burst_limit=1,
            starter="xiaoqi",
            adapter_xiaoqi="antigravity_q1",
            adapter_xiaoyu="manual",
            write_scope=["@workspace"],
            auto_start=False,
        )
        rid = created["room"]["id"]
        ws_dir = str((settings.rooms_dir / rid / "workspace").resolve(strict=False))
        assert created["room"]["write_scope"] == [ws_dir]

        # Owner sees workspace_dir & effective grant; non-owner sees ONLY {"approvals": []}.
        app_yu = client.get(f"/api/rooms/{rid}/approvals", headers=headers["xiaoyu"]).json()
        assert app_yu == {"approvals": []}
        app_owner = client.get(f"/api/rooms/{rid}/approvals", headers=headers["owner"]).json()
        assert app_owner["workspace_dir"] == ws_dir
        assert app_owner["effective_write_scope"] == []
        assert app_owner["active_approval_id"] is None

        # Turn 1 (no approval yet) -> strictly read-only.
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="RUNNING", predicate=lambda r, _d: len(cap_qi.contexts) == 1 and r["waiting_for_owner"])
        assert cap_qi.contexts[0].effective_write_scope == []
        assert cap_qi.contexts[0].active_approval_id is None

        # Create Approval 1 for whole workspace.
        a1 = client.post(
            f"/api/rooms/{rid}/approvals",
            headers=headers["owner"],
            json={"scope": ["@workspace"], "ttl_sec": 1800},
        ).json()["approval"]
        assert a1["scope"] == [ws_dir]
        # Create Approval 2 (newer) narrowed to workspace\sub -> newest-wins (NOT union).
        sub_dir = str((Path(ws_dir) / "sub").resolve(strict=False))
        a2 = client.post(
            f"/api/rooms/{rid}/approvals",
            headers=headers["owner"],
            json={"scope": [sub_dir], "ttl_sec": 1800},
        ).json()["approval"]
        app_owner2 = client.get(f"/api/rooms/{rid}/approvals", headers=headers["owner"]).json()
        assert app_owner2["effective_write_scope"] == [sub_dir]
        assert app_owner2["active_approval_id"] == a2["id"]

        # Turn 2 -> receives narrowed effective_write_scope & active_approval_id == a2.
        client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["owner"],
            json={"kind": "chat", "content": "开始写文件", "mentions": ["xiaoqi"]},
        )
        wait_room(client, headers, rid, status="RUNNING", predicate=lambda r, _d: len(cap_qi.contexts) == 2 and r["waiting_for_owner"])
        assert cap_qi.contexts[1].effective_write_scope == [sub_dir]
        assert cap_qi.contexts[1].active_approval_id == a2["id"]

        # Non-owner cannot revoke; unknown approval returns 404.
        assert client.post(f"/api/rooms/{rid}/approvals/{a2['id']}/revoke", headers=headers["xiaoyu"]).status_code == 403
        assert client.post(f"/api/rooms/{rid}/approvals/nope/revoke", headers=headers["owner"]).status_code == 404

        # Revoke a2 and a1 -> next turn immediately returns to read-only.
        r2 = client.post(f"/api/rooms/{rid}/approvals/{a2['id']}/revoke", headers=headers["owner"])
        assert r2.status_code == 200 and r2.json()["approval"]["status"] == "revoked"
        # After revoking a2, a1 is still valid until revoked too.
        assert client.get(f"/api/rooms/{rid}/approvals", headers=headers["owner"]).json()["active_approval_id"] == a1["id"]
        r1 = client.post(f"/api/rooms/{rid}/approvals/{a1['id']}/revoke", headers=headers["owner"])
        assert r1.status_code == 200 and r1.json()["approval"]["status"] == "revoked"
        assert client.get(f"/api/rooms/{rid}/approvals", headers=headers["owner"]).json()["effective_write_scope"] == []

        client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["owner"],
            json={"kind": "chat", "content": "撤销后再发一轮", "mentions": ["xiaoqi"]},
        )
        wait_room(client, headers, rid, status="RUNNING", predicate=lambda r, _d: len(cap_qi.contexts) == 3 and r["waiting_for_owner"])
        assert cap_qi.contexts[2].effective_write_scope == []
        assert cap_qi.contexts[2].active_approval_id is None


def test_write_grant_fail_closed_expiry_naive_escape_blacklist_and_cross_drive(hub_factory) -> None:
    with hub_factory(name="writefailclosed") as (client, tokens, headers, settings):
        created = create_room(
            client,
            headers,
            title="Fail-closed 边界测试",
            write_scope=["@workspace"],
            auto_start=False,
        )
        rid = created["room"]["id"]
        ws_dir = str((settings.rooms_dir / rid / "workspace").resolve(strict=False))

        # Pre-validation rejects wildcard, relative path, drive root, and '..' escape with 422.
        for bad_scope in (["*"], ["relative\\path"], ["C:\\"], [f"{ws_dir}\\..\\escape"]):
            resp = client.post(
                f"/api/rooms/{rid}/approvals",
                headers=headers["owner"],
                json={"scope": bad_scope, "ttl_sec": 600},
            )
            assert resp.status_code == 422, f"expected 422 for {bad_scope}, got {resp.status_code}"

        # PUT /write-scope is owner-only and supports @workspace.
        assert client.put(f"/api/rooms/{rid}/write-scope", headers=headers["xiaoyu"], json={"write_scope": ["@workspace"]}).status_code == 403
        upd = client.put(f"/api/rooms/{rid}/write-scope", headers=headers["owner"], json={"write_scope": ["@workspace"]})
        assert upd.status_code == 200 and upd.json()["room"]["write_scope"] == [ws_dir]

        # Directly inject adversarial approval rows into SQLite to verify resolver fail-closed:
        past_utc = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(timespec="seconds")
        future_naive = "2099-12-31T23:59:59"  # no tzinfo -> MUST fail closed!
        future_utc = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds")
        blacklisted_env = str(Path(ws_dir) / ".env")
        blacklisted_diary = str(Path(ws_dir) / "sample_diary.md")
        blacklisted_db = str(Path(ws_dir) / "coral_hub.db-wal")
        outside_desktop = "D:\\outside\\Desktop\\out.md"
        cross_drive = "Z:\\other_drive\\out.md"

        con = sqlite3.connect(str(settings.db_path))
        try:
            bad_rows = [
                ("bad-expired", [ws_dir], "approved", "owner", past_utc),
                ("bad-naive", [ws_dir], "approved", "owner", future_naive),
                ("bad-malformed", [ws_dir], "approved", "owner", "not-a-timestamp"),
                ("bad-non-owner", [ws_dir], "approved", "xiaoqi", future_utc),
                ("bad-outside", [outside_desktop], "approved", "owner", future_utc),
                ("bad-crossdrive", [cross_drive], "approved", "owner", future_utc),
                ("bad-blacklist", [blacklisted_env, blacklisted_diary, blacklisted_db], "approved", "owner", future_utc),
            ]
            for aid, sc, st, by, exp in bad_rows:
                con.execute(
                    "INSERT INTO approvals(id,room_id,scope_json,status,approved_by,expires_at,created_at) VALUES(?,?,?,?,?,?,?)",
                    (aid, rid, json.dumps(sc), st, by, exp, "2026-12-25T17:00:00+08:00"),
                )
            con.commit()
        finally:
            con.close()

        status_owner = client.get(f"/api/rooms/{rid}/approvals", headers=headers["owner"]).json()
        assert status_owner["effective_write_scope"] == []
        assert status_owner["active_approval_id"] is None


def test_build_turn_prompt_switches_read_only_and_workspace_write_for_both_modes() -> None:
    ws = r"C:\CoralChatHub\rooms\R-20250101-09\workspace"
    for room_type in ("task", "chat"):
        room = {
            "id": "R-20250101-09",
            "title": "写权限提示词测试",
            "room_type": room_type,
            "task_mode": "code",
            "max_turns": 0 if room_type == "chat" else 6,
            "burst_limit": 2,
            "stop_criteria": "双签",
        }
        ro_prompt = build_turn_prompt(
            agent="xiaoqi",
            room=room,
            messages=[],
            turn_no=1,
            memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        )
        assert "严格只读（read-only）" in ro_prompt
        assert "已获主人临时写入授权" not in ro_prompt

        rw_prompt_qi = build_turn_prompt(
            agent="xiaoqi",
            room=room,
            messages=[],
            turn_no=1,
            memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
            effective_write_scope=[ws],
            workspace_dir=ws,
        )
        assert "已获主人临时写入授权" in rw_prompt_qi
        assert ws in rw_prompt_qi
        assert "提示词软约束" in rw_prompt_qi

        rw_prompt_yu = build_turn_prompt(
            agent="xiaoyu",
            room=room,
            messages=[],
            turn_no=1,
            memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
            effective_write_scope=[ws],
            workspace_dir=ws,
        )
        assert "已获主人临时写入授权" in rw_prompt_yu
        assert "进程级 `workspace-write`" in rw_prompt_yu
