from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.adapters import BaseAdapter, DispatchContext, DispatchResult, HeadlessCliAdapter
from backend.config import Settings
from backend.database import Database
from backend.main import create_app

from conftest import (
    BlockingAdapter,
    create_room,
    get_messages,
    get_room,
    open_hub,
    start_room,
    wait_for,
    wait_room,
)

FAKE_CLI = Path(__file__).with_name("fake_headless_cli.py")

ROOM_KEYS = {
    "id", "title", "room_type", "status", "task_mode", "permission_mode", "turn_timeout_sec", "max_turns", "turn_count",
    "burst_limit", "burst_remaining", "waiting_for_owner",
    "stop_criteria", "starter", "active_speaker", "active_speakers", "collab_mode", "collab_state", "next_speaker", "last_agent_sender",
    "auto_parallel_enabled",
    "expected_seq", "write_scope", "adapter_xiaoqi", "adapter_xiaoyu", "summary_path", "last_reason",
    "current_stage", "stage_start_seq", "stage_start_turn", "stage_turn_count",
    "paused_at_seq", "last_consumed_owner_seq", "owner_question", "owner_input_asker", "stages",
    "version", "created_at", "updated_at",
}
MESSAGE_KEYS = {
    "room_id", "seq", "msg_id", "sender", "mentions", "kind", "reply_to", "turn_no", "stage",
    "content", "refs", "created_at",
}
REPORT_KEYS = {
    "room_id", "final_status", "turn_count", "max_turns", "current_stage", "permission_mode",
    "ready_msg_id", "approved_msg_id", "deliverables", "open_risks", "stages", "summary_md_path", "generated_at",
}


def _room_row_from_db(settings: Settings, room_id: str) -> dict:
    con = sqlite3.connect(str(settings.db_path))
    con.row_factory = sqlite3.Row
    try:
        return dict(con.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone())
    finally:
        con.close()


def _dispatch_rows(settings: Settings, room_id: str) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM dispatches WHERE room_id=? ORDER BY created_at", (room_id,)).fetchall()]
    finally:
        con.close()


def test_health_auth_tokens_storage_and_room_create(hub_factory):
    with hub_factory(name="health") as (client, tokens, headers, settings):
        h = client.get("/api/health")
        assert h.status_code == 200
        body = h.json()
        assert body["status"] == "ok" and body["version"] == "1.1.0"
        assert set(body["adapters"]) >= {"xiaoqi", "xiaoyu", "xiaoqi_q1_ready", "xiaoyu_headless_ready"}
        assert isinstance(body["adapters"]["xiaoqi_q1_ready"], bool)
        assert isinstance(body["adapters"]["xiaoyu_headless_ready"], bool)
        assert set(body["paths"]) == {
            "project_root",
            "hub_root",
            "data_dir",
            "tasks_dir",
            "rooms_dir",
            "archive_root",
        }
        assert body["paths"]["project_root"] == str(settings.hub_dir.parent.resolve())
        assert body["paths"]["hub_root"] == str(settings.hub_dir.resolve())
        assert body["paths"]["data_dir"] == str(settings.data_dir.resolve())
        assert body["paths"]["tasks_dir"] == str(settings.tasks_dir.resolve())
        assert body["paths"]["rooms_dir"] == str(settings.rooms_dir.resolve())
        assert body["paths"]["archive_root"] == str((settings.archive_dir / "deleted_workspaces").resolve())
        for value in body["paths"].values():
            assert isinstance(value, str) and Path(value).is_absolute()
        assert client.get("/api/me", headers=headers["owner"]).json() == {"role": "owner"}
        assert client.get("/api/me", headers=headers["xiaoqi"]).json() == {"role": "xiaoqi"}
        assert client.get("/api/me", headers=headers["xiaoyu"]).json() == {"role": "xiaoyu"}
        assert client.get("/api/me").status_code == 401
        assert client.get("/api/rooms", headers={"Authorization": "Bearer wrong-token"}).status_code == 401

        # Plaintext tokens live only in tokens.local.json; SQLite stores hashes.
        assert settings.tokens_file.is_file()
        assert set(tokens) == {"owner", "xiaoqi", "xiaoyu"}
        for raw in tokens.values():
            assert len(raw) >= 32
            for db_file in [settings.db_path, Path(str(settings.db_path) + "-wal"), Path(str(settings.db_path) + "-shm")]:
                if db_file.exists():
                    assert raw.encode("utf-8") not in db_file.read_bytes()

        con = sqlite3.connect(str(settings.db_path))
        try:
            assert con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {"rooms", "messages", "dispatches", "audit_events", "approvals", "reports", "auth_tokens"} <= tables
            stored = [r[0] for r in con.execute("SELECT token_hash FROM auth_tokens")]
            assert all(len(x) == 64 for x in stored)
        finally:
            con.close()

        # Role checks + DRAFT creation contract shape.
        bad = client.post("/api/rooms", json={"title": "x", "initial_prompt": "y"}, headers=headers["xiaoqi"])
        assert bad.status_code == 403
        created = create_room(client, headers, title="契约测试房间", max_turns=5, starter="xiaoyu")
        assert set(created) == {"room", "initial_message"}
        room, initial = created["room"], created["initial_message"]
        assert set(room) == ROOM_KEYS
        assert set(initial) == MESSAGE_KEYS
        assert room["status"] == "DRAFT" and room["turn_count"] == 0 and room["expected_seq"] == 1
        assert room["room_type"] == "task" and room["burst_limit"] == 2 and room["burst_remaining"] == 0
        assert room["waiting_for_owner"] is False
        assert room["max_turns"] == 5 and room["active_speaker"] is None and room["next_speaker"] == "xiaoyu"
        assert room["turn_timeout_sec"] == 600
        assert initial["seq"] == 1 and initial["sender"] == "owner" and initial["kind"] == "owner_cmd"
        assert client.get("/api/rooms", headers=headers["xiaoqi"]).json()["rooms"][0]["id"] == room["id"]
        listing = client.get(f"/api/rooms/{room['id']}/messages?after_seq=0&limit=200", headers=headers["xiaoyu"])
        assert listing.status_code == 200 and [m["seq"] for m in listing.json()["messages"]] == [1]


def test_01_mock_dual_sign_completes_exports_report_and_ws(hub_factory):
    with hub_factory(name="dual") as (client, tokens, headers, settings):
        created = create_room(client, headers, title="Mock 双签结案", starter="xiaoyu", max_turns=6)
        room_id = created["room"]["id"]
        ws_url = f"/ws/rooms/{room_id}?token={tokens['owner']}"
        with client.websocket_connect(ws_url, headers={"origin": "http://127.0.0.1:5173"}) as ws:
            snap = ws.receive_json()
            assert snap["event"] == "room_snapshot"
            assert snap["room"]["status"] == "DRAFT" and len(snap["messages"]) == 1 and snap["latest_report"] is None
            started = client.post(f"/api/rooms/{room_id}/start", json={}, headers=headers["owner"])
            assert started.status_code == 200
            events = []
            while True:
                ev = ws.receive_json()
                events.append(ev)
                if ev["event"] == "report_ready":
                    break
            names = [e["event"] for e in events]
            assert "report_ready" in names and "message_created" in names
            assert any(e.get("event") == "dispatch_status" and e.get("status") in ("running", "completed") for e in events)
            report_ev = next(e for e in events if e["event"] == "report_ready")
            assert set(report_ev["report"]) == REPORT_KEYS
            assert report_ev["report"]["final_status"] == "COMPLETED"

        data = get_room(client, headers, room_id)
        room = data["room"]
        report = data["latest_report"]
        assert set(room) == ROOM_KEYS and set(report) == REPORT_KEYS
        assert room["status"] == "COMPLETED"
        assert room["turn_count"] == 4 and room["max_turns"] == 6
        assert room["last_agent_sender"] == "xiaoqi" and room["active_speaker"] is None and room["next_speaker"] is None
        msgs = get_messages(client, headers, room_id)
        assert all(set(m) == MESSAGE_KEYS for m in msgs)
        kinds = [m["kind"] for m in msgs]
        assert kinds == ["owner_cmd", "chat", "chat", "ready_to_finish", "approved_done"]
        ready = next(m for m in msgs if m["kind"] == "ready_to_finish")
        approved = next(m for m in msgs if m["kind"] == "approved_done")
        assert approved["reply_to"] == ready["msg_id"] and approved["sender"] != ready["sender"]
        assert report["final_status"] == "COMPLETED" and report["turn_count"] == 4 and report["max_turns"] == 6
        assert report["ready_msg_id"] == ready["msg_id"] and report["approved_msg_id"] == approved["msg_id"]
        assert report["deliverables"] == [] and report["open_risks"] == []
        summary = Path(report["summary_md_path"])
        assert summary == Path(room["summary_path"])
        assert summary.is_file() and summary.parent == settings.tasks_dir.resolve()
        text = summary.read_text(encoding="utf-8")
        assert room_id in text and ready["msg_id"] in text and approved["msg_id"] in text
        assert "Mock 双签结案" in text and "COMPLETED" in text
        assert msgs[-1]["kind"] == "approved_done" and not any(m["kind"] == "report" for m in msgs)
        assert room["expected_seq"] == msgs[-1]["seq"] and room["expected_seq"] == 5


def test_02_max_turns_paused_limit_then_extend_resumes_to_completion(hub_factory):
    with hub_factory(name="limit") as (client, tokens, headers, settings):
        created = create_room(client, headers, title="触顶与追加", starter="xiaoyu", max_turns=2)
        room_id = created["room"]["id"]
        start_room(client, headers, room_id)
        paused = wait_room(client, headers, room_id, status="PAUSED_LIMIT")
        room = paused["room"]
        assert room["turn_count"] == 2 and room["max_turns"] == 2
        assert room["active_speaker"] is None and room["next_speaker"] == "xiaoyu"
        report = paused["latest_report"]
        assert report["final_status"] == "PAUSED_LIMIT" and report["turn_count"] == 2 and report["max_turns"] == 2
        assert report["open_risks"] and "max_turns" in report["open_risks"][0]
        msgs = get_messages(client, headers, room_id)
        count_before = len(msgs)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "chat", "chat"]
        time.sleep(0.35)  # no runaway dispatch after PAUSED_LIMIT
        assert len(get_messages(client, headers, room_id)) == count_before
        assert get_room(client, headers, room_id)["room"]["status"] == "PAUSED_LIMIT"

        # Cannot resume PAUSED_LIMIT without extending quota.
        blocked = client.post(f"/api/rooms/{room_id}/start", json={}, headers=headers["owner"])
        assert blocked.status_code == 409
        # Non-owner cannot extend.
        denied = client.post(f"/api/rooms/{room_id}/extend", json={"add_turns": 2, "auto_resume": True}, headers=headers["xiaoyu"])
        assert denied.status_code == 403

        ext = client.post(f"/api/rooms/{room_id}/extend", json={"add_turns": 2, "auto_resume": True}, headers=headers["owner"])
        assert ext.status_code == 200, ext.text
        assert ext.json()["room"]["max_turns"] == 4
        done = wait_room(client, headers, room_id, status="COMPLETED")
        assert done["room"]["turn_count"] == 4 and done["room"]["max_turns"] == 4
        assert done["latest_report"]["final_status"] == "COMPLETED"
        kinds = [m["kind"] for m in get_messages(client, headers, room_id)]
        assert kinds == ["owner_cmd", "chat", "chat", "ready_to_finish", "approved_done"]
        assert not any(k == "report" for k in kinds)


def test_03_rejects_bad_auth_consecutive_stale_self_approval_and_forged_kinds(hub_factory):
    with hub_factory(name="reject") as (client, tokens, headers, settings):
        created = create_room(
            client, headers, title="拒绝用例", starter="xiaoqi", max_turns=6,
            adapter_xiaoqi="manual", adapter_xiaoyu="manual",
        )
        room_id = created["room"]["id"]
        start_room(client, headers, room_id)
        assert get_room(client, headers, room_id)["room"]["status"] == "RUNNING"
        base = f"/api/rooms/{room_id}/messages"

        # Wrong / missing tokens and role privileges.
        assert client.get(f"/api/rooms/{room_id}").status_code == 401
        assert client.get(f"/api/rooms/{room_id}", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert client.post(base, json={"kind": "chat", "content": "x"}, headers={"Authorization": "Bearer nope"}).status_code == 401
        assert client.post("/api/rooms", json={"title": "t", "initial_prompt": "p"}, headers=headers["xiaoyu"]).status_code == 403
        assert client.post(f"/api/rooms/{room_id}/pause", json={}, headers=headers["xiaoqi"]).status_code == 403

        # Forged system/report kinds and wrong owner kinds are rejected.
        assert client.post(base, json={"kind": "system", "content": "fake"}, headers=headers["owner"]).status_code in (400, 403)
        assert client.post(base, json={"kind": "report", "content": "fake"}, headers=headers["xiaoqi"]).status_code in (400, 403)
        assert client.post(base, json={"kind": "approved_done", "content": "owner approval", "reply_to": created["initial_message"]["msg_id"]}, headers=headers["owner"]).status_code == 403

        # Turn 1: xiaoqi chat.
        r1 = client.post(base, json={"kind": "chat", "content": "小雨你好，我先提出方案", "expected_seq": 1}, headers=headers["xiaoqi"])
        assert r1.status_code == 200, r1.text
        assert r1.json()["room"]["turn_count"] == 1 and r1.json()["room"]["last_agent_sender"] == "xiaoqi"
        assert r1.json()["room"]["next_speaker"] == "xiaoyu" and r1.json()["room"]["expected_seq"] == 2
        # Same agent consecutive (and not next_speaker) -> 4xx.
        r2 = client.post(base, json={"kind": "chat", "content": "我又说一句", "expected_seq": 2}, headers=headers["xiaoqi"])
        assert r2.status_code == 409 and "same agent" in r2.json()["detail"].lower()
        assert get_room(client, headers, room_id)["room"]["turn_count"] == 1

        # Stale / duplicate expected_seq -> 409, no message inserted.
        stale = client.post(base, json={"kind": "chat", "content": "旧序号", "expected_seq": 1}, headers=headers["xiaoyu"])
        assert stale.status_code == 409 and "expected_seq" in stale.json()["detail"]
        r3 = client.post(base, json={"kind": "chat", "content": "收到，我来复核", "expected_seq": 2}, headers=headers["xiaoyu"])
        assert r3.status_code == 200 and r3.json()["room"]["turn_count"] == 2
        assert r3.json()["room"]["next_speaker"] == "xiaoqi" and r3.json()["room"]["expected_seq"] == 3

        # Turn 3: xiaoqi ready_to_finish; then self-approval must fail explicitly.
        ready_resp = client.post(base, json={"kind": "ready_to_finish", "content": "交付完成，申请双签", "refs": ["deliverable.txt"], "expected_seq": 3}, headers=headers["xiaoqi"])
        assert ready_resp.status_code == 200, ready_resp.text
        ready_id = ready_resp.json()["message"]["msg_id"]
        assert ready_resp.json()["room"]["next_speaker"] == "xiaoyu" and ready_resp.json()["room"]["expected_seq"] == 4
        self_approve = client.post(base, json={"kind": "approved_done", "content": "我批准我自己", "reply_to": ready_id, "expected_seq": 4}, headers=headers["xiaoqi"])
        assert self_approve.status_code == 403 and "self-approval" in self_approve.json()["detail"].lower()
        assert get_room(client, headers, room_id)["room"]["status"] == "RUNNING"
        assert get_room(client, headers, room_id)["room"]["turn_count"] == 3

        # Invalid approved_done without reply_to / wrong target -> 4xx, still no completion.
        missing_reply = client.post(base, json={"kind": "approved_done", "content": "无引用", "expected_seq": 4}, headers=headers["xiaoyu"])
        assert missing_reply.status_code == 400
        wrong_target = client.post(base, json={"kind": "approved_done", "content": "引用错消息", "reply_to": created["initial_message"]["msg_id"], "expected_seq": 4}, headers=headers["xiaoyu"])
        assert wrong_target.status_code == 400
        # Valid approval by the other agent.
        ok = client.post(base, json={"kind": "approved_done", "content": "复核通过，双签结案", "reply_to": ready_id, "expected_seq": 4}, headers=headers["xiaoyu"])
        assert ok.status_code == 200, ok.text
        assert ok.json()["room"]["status"] == "COMPLETED" and ok.json()["room"]["turn_count"] == 4
        final = get_room(client, headers, room_id)["latest_report"]
        assert final["final_status"] == "COMPLETED" and final["ready_msg_id"] == ready_id
        msgs = get_messages(client, headers, room_id)
        assert len([m for m in msgs if m["kind"] == "approved_done"]) == 1
        assert msgs[-1]["kind"] == "approved_done" and not any(m["kind"] == "report" for m in msgs)


def test_04_timeout_marks_paused_error_counts_turn_and_cancels_adapter(hub_factory):
    slow = BlockingAdapter(delay=10.0)
    with hub_factory(name="timeout", overrides={("xiaoyu", "mock"): slow}) as (client, tokens, headers, settings):
        created = create_room(
            client, headers, title="超时熔断", starter="xiaoyu", max_turns=6, task_mode="discuss",
            turn_timeout_sec=1, adapter_xiaoqi="manual", adapter_xiaoyu="mock",
        )
        room_id = created["room"]["id"]
        start_room(client, headers, room_id)
        data = wait_room(client, headers, room_id, status="PAUSED_ERROR", timeout=6)
        room, report = data["room"], data["latest_report"]
        # T-20261225-08 §3.2: timed-out/failed dispatch commits no formal agent reply -> 0 turns consumed.
        assert room["turn_count"] == 0 and room["active_speaker"] is None
        assert report["final_status"] == "PAUSED_ERROR" and report["turn_count"] == 0
        assert report["open_risks"] and "timeout" in report["open_risks"][0].lower()
        dispatches = _dispatch_rows(settings, room_id)
        assert len(dispatches) == 1 and dispatches[0]["status"] == "failed"
        assert "ADAPTER_TIMEOUT" in (dispatches[0]["error"] or "")
        assert slow.started == 1 and slow.cancelled >= 1
        msgs = get_messages(client, headers, room_id)
        assert [m["kind"] for m in msgs] == ["owner_cmd"]
        assert all(m["sender"] != "xiaoyu" for m in msgs)
        time.sleep(0.3)
        assert len(get_messages(client, headers, room_id)) == 1  # no auto-retry / replay
        assert len([m for m in get_messages(client, headers, room_id) if m["sender"] == "xiaoyu"]) == 0


def test_04b_startup_recovery_marks_interrupted_pending_running_unknown(tmp_path):
    root = tmp_path / "recovery"
    settings = Settings.for_test(root, api_key="test-key")
    settings.data_dir.mkdir(parents=True)
    db = Database(settings.db_path)
    now = "2026-12-25T12:00:00+08:00"
    room_id = "R-20261225-01"
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO rooms(id,title,initial_prompt,status,task_mode,turn_timeout_sec,max_turns,turn_count,stop_criteria,
               starter,active_speaker,next_speaker,last_agent_sender,expected_seq,write_scope_json,adapter_xiaoqi,adapter_xiaoyu,
               summary_path,last_reason,adapter_state_json,version,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (room_id, "重启恢复", "测试重启", "RUNNING", "discuss", 600, 6, 1, "stop",
             "xiaoyu", "xiaoyu", "xiaoyu", None, 2, "[]", "manual", "mock", None, None, "{}", 4, now, now),
        )
        conn.execute(
            "INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,content,refs_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (room_id, 1, "m1", "owner", "[]", "owner_cmd", None, 0, "测试重启", "[]", now),
        )
        conn.execute(
            """INSERT INTO dispatches(id,room_id,turn_no,agent,adapter,trigger_session_id,expected_seq,idempotency_key,status,
               runtime_backend,started_at,finished_at,error,result_msg_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("disp-stale", room_id, 1, "xiaoyu", "mock", None, 1, "idem-1", "running", "mock", now, None, None, None, now),
        )
    db.close()

    with open_hub(root) as (client, tokens, headers, loaded_settings):
        data = get_room(client, headers, room_id)
        room, report = data["room"], data["latest_report"]
        assert room["status"] == "PAUSED_ERROR" and room["active_speaker"] is None
        # T-20261225-08 §3.2: SSOT derives turn_count from committed formal agent messages (0 here).
        assert report["final_status"] == "PAUSED_ERROR" and report["turn_count"] == 0
        assert "restart" in (report["open_risks"][0]).lower()
        dispatches = _dispatch_rows(loaded_settings, room_id)
        assert dispatches[0]["status"] == "unknown" and "outcome unknown" in dispatches[0]["error"]
        msgs = get_messages(client, headers, room_id)
        assert [m["kind"] for m in msgs] == ["owner_cmd"]
        assert Path(report["summary_md_path"]).is_file()
        time.sleep(0.25)
        assert len(get_messages(client, headers, room_id)) == 1 and len(_dispatch_rows(loaded_settings, room_id)) == 1


def test_05_pause_and_stop_cancel_inflight_discard_late_aborted(hub_factory):
    slow = BlockingAdapter(delay=30.0)
    with hub_factory(name="cancel", overrides={("xiaoyu", "mock"): slow}) as (client, tokens, headers, settings):
        # --- pause ---
        created = create_room(
            client, headers, title="暂停丢弃晚到响应", starter="xiaoyu", max_turns=6,
            adapter_xiaoqi="manual", adapter_xiaoyu="mock",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        wait_for(lambda: slow.started == 1, timeout=4, message="xiaoyu dispatch did not start")
        assert get_room(client, headers, rid)["room"]["active_speaker"] == "xiaoyu"
        paused = client.post(f"/api/rooms/{rid}/pause", json={}, headers=headers["owner"])
        assert paused.status_code == 200, paused.text
        assert paused.json()["room"]["status"] == "PAUSED_BY_OWNER" and paused.json()["room"]["active_speaker"] is None
        assert slow.cancelled >= 1
        data = get_room(client, headers, rid)
        assert data["latest_report"]["final_status"] == "PAUSED_BY_OWNER"
        d = _dispatch_rows(settings, rid)[0]
        assert d["status"] == "aborted" and d["error"] == "owner_pause"
        time.sleep(0.35)  # late response window: must stay discarded
        msgs = get_messages(client, headers, rid)
        assert all(m["sender"] != "xiaoyu" for m in msgs)
        assert [m["kind"] for m in msgs] == ["owner_cmd"]
        # T-20261225-08 §3.2: aborted in-flight dispatch burns 0 formal turns.
        assert data["room"]["turn_count"] == 0

        # --- stop ---
        slow2 = BlockingAdapter(delay=30.0)
        client.app.state.service._adapters[("xiaoyu", "mock")] = slow2
        created2 = create_room(
            client, headers, title="急停杀进程", starter="xiaoyu", max_turns=6,
            adapter_xiaoqi="manual", adapter_xiaoyu="mock",
        )
        rid2 = created2["room"]["id"]
        start_room(client, headers, rid2)
        wait_for(lambda: slow2.started == 1, timeout=4, message="second dispatch did not start")
        stopped = client.post(f"/api/rooms/{rid2}/stop", json={"reason": "主人一键急停测试"}, headers=headers["owner"])
        assert stopped.status_code == 200, stopped.text
        body = stopped.json()
        assert set(body) == {"room", "report"}
        assert body["room"]["status"] == "PAUSED_BY_OWNER" and body["room"]["active_speaker"] is None
        assert body["report"]["final_status"] == "PAUSED_BY_OWNER"
        assert "主人一键急停测试" in " ".join(body["report"]["open_risks"])
        assert slow2.cancelled >= 1
        d2 = _dispatch_rows(settings, rid2)[0]
        assert d2["status"] == "aborted" and d2["error"] == "owner_stop"
        time.sleep(0.3)
        msgs2 = get_messages(client, headers, rid2)
        assert all(m["sender"] != "xiaoyu" for m in msgs2)
        assert [m["kind"] for m in msgs2] == ["owner_cmd"]
        assert Path(body["report"]["summary_md_path"]).is_file()


def test_05b_invalid_owner_message_never_interrupts_and_last_turn_interjection_pauses_limit(hub_factory):
    slow = BlockingAdapter(delay=30.0)
    with hub_factory(name="interject", overrides={("xiaoyu", "mock"): slow}) as (client, tokens, headers, settings):
        created = create_room(
            client, headers, title="主人插话边界", starter="xiaoyu", max_turns=1,
            adapter_xiaoqi="manual", adapter_xiaoyu="mock",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        wait_for(lambda: slow.started == 1, timeout=4, message="dispatch did not start")
        assert get_room(client, headers, rid)["room"]["active_speaker"] == "xiaoyu"
        base = f"/api/rooms/{rid}/messages"

        # Stale expected_seq / wrong kind are rejected BEFORE any interruption.
        stale = client.post(base, json={"kind": "chat", "content": "旧序号插话", "expected_seq": 99}, headers=headers["owner"])
        assert stale.status_code == 409 and "expected_seq" in stale.json()["detail"]
        forbidden = client.post(base, json={"kind": "approved_done", "content": "主人伪造双签", "expected_seq": 1}, headers=headers["owner"])
        assert forbidden.status_code == 403
        assert slow.cancelled == 0
        still = get_room(client, headers, rid)["room"]
        assert still["status"] == "RUNNING" and still["active_speaker"] == "xiaoyu"
        assert _dispatch_rows(settings, rid)[0]["status"] == "running"

        # T-20261225-08 §3.2: a valid owner interjection cancels the in-flight dispatch
        # without burning a formal turn (turn_count stays 0 < max_turns=1), keeping the
        # room RUNNING with the owner's guidance preserved.
        ok = client.post(base, json={"kind": "chat", "content": "主人纠偏：这轮先停，换方案", "expected_seq": 1}, headers=headers["owner"])
        assert ok.status_code == 200, ok.text
        assert ok.json()["room"]["status"] == "RUNNING" and ok.json()["room"]["turn_count"] == 0
        assert slow.cancelled >= 1
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "chat"]
        assert all(m["sender"] != "xiaoyu" for m in msgs)


def test_06_missing_key_fail_closed_and_redacts_secrets(tmp_path):
    root = tmp_path / "nokey"
    settings = Settings.for_test(root, api_key="")
    root.mkdir(parents=True)
    args_log = tmp_path / "args_nokey.jsonl"
    adapter = HeadlessCliAdapter(
        api_key="", dsh_home=settings.dsh_home, rooms_dir=settings.rooms_dir,
        command=[sys.executable, str(FAKE_CLI)],
        extra_env={"FAKE_DSH_ARGS_LOG": str(args_log)},
    )
    app = create_app(settings, adapter_overrides={("xiaoyu", "headless"): adapter})
    with TestClient(app) as client:
        tokens = json.loads(settings.tokens_file.read_text(encoding="utf-8"))
        headers = {role: {"Authorization": f"Bearer {tok}"} for role, tok in tokens.items()}
        created = create_room(
            client, headers, title="缺 Key fail-closed", starter="xiaoyu", task_mode="code",
            turn_timeout_sec=1200, adapter_xiaoqi="manual", adapter_xiaoyu="headless",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        data = wait_room(client, headers, rid, status="PAUSED_ERROR", timeout=5)
        room, report = data["room"], data["latest_report"]
        # T-20261225-08 §3.2: missing-key fail-closed dispatch commits no formal reply -> 0 turns.
        assert room["turn_count"] == 0 and room["active_speaker"] is None
        assert "DEEPSEEK_API_KEY" in " ".join(report["open_risks"])
        assert report["final_status"] == "PAUSED_ERROR"
        # The headless adapter must not spawn anything without a key.
        assert not args_log.exists()
        dispatches = _dispatch_rows(settings, rid)
        assert dispatches[0]["status"] == "failed" and "ADAPTER_UNAVAILABLE" in dispatches[0]["error"]
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd"]
        for raw in tokens.values():
            assert raw not in " ".join(report["open_risks"])
            assert raw not in json.dumps(data, ensure_ascii=False)
        assert "sk-" not in " ".join(report["open_risks"])


def test_06b_fake_headless_cli_app_integration_and_session_resume(tmp_path):
    root = tmp_path / "fakecli"
    settings = Settings.for_test(root, api_key="test-headless-key")
    root.mkdir(parents=True)
    args_log = tmp_path / "args_fake.jsonl"
    adapter = HeadlessCliAdapter(
        api_key="test-headless-key", dsh_home=settings.dsh_home, rooms_dir=settings.rooms_dir,
        command=[sys.executable, str(FAKE_CLI)],
        extra_env={"FAKE_DSH_ARGS_LOG": str(args_log), "FAKE_DSH_SESSION_ID": "session-fake-app-001"},
    )
    app = create_app(settings, adapter_overrides={("xiaoyu", "headless"): adapter})
    with TestClient(app) as client:
        tokens = json.loads(settings.tokens_file.read_text(encoding="utf-8"))
        headers = {role: {"Authorization": f"Bearer {tok}"} for role, tok in tokens.items()}
        created = create_room(
            client, headers, title="Headless 子进程联调", starter="xiaoyu", max_turns=6,
            adapter_xiaoqi="manual", adapter_xiaoyu="headless", auto_start=True,
        )
        rid = created["room"]["id"]
        data = wait_for(
            lambda: (lambda d: d if any(m["sender"] == "xiaoyu" for m in get_messages(client, headers, rid)) and d["room"]["active_speaker"] is None else None)(get_room(client, headers, rid)),
            timeout=8, message="fake headless reply did not arrive",
        )
        room = data["room"]
        assert room["status"] == "RUNNING" and room["turn_count"] == 1 and room["last_agent_sender"] == "xiaoyu"
        assert room["next_speaker"] == "xiaoqi" and room["active_speaker"] is None
        msgs = get_messages(client, headers, rid)
        xy = [m for m in msgs if m["sender"] == "xiaoyu"]
        assert len(xy) == 1 and xy[0]["kind"] == "chat" and "session-fake-app-001" in xy[0]["content"]
        disp = _dispatch_rows(settings, rid)[0]
        assert disp["status"] == "completed" and disp["runtime_backend"] == "dsh-headless-cli"
        first_args = json.loads(args_log.read_text(encoding="utf-8").splitlines()[0])
        argv = first_args["argv"]
        for token in ("--profile", "headless", "--json", "--permission-mode", "read-only", "--approval-policy", "never"):
            assert token in argv
        assert "--session-id" not in argv  # first turn creates a new headless session
        assert "workspace-write" not in argv and "danger-full-access" not in argv
        assert first_args["has_api_key"] is True
        assert first_args["dsh_home"] == str(settings.dsh_home)
        assert "test-headless-key" not in json.dumps(first_args)
        assert "sk-" not in json.dumps(first_args)

        # Xiaoqi (manual) replies -> xiaoyu headless resumes the same persisted session.
        seq_now = room["expected_seq"]
        reply = client.post(
            f"/api/rooms/{rid}/messages",
            json={"kind": "chat", "content": "收到，请继续补充", "expected_seq": seq_now},
            headers=headers["xiaoqi"],
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["message"]["turn_no"] == 2
        assert reply.json()["room"]["turn_count"] in (2, 3) and reply.json()["room"]["next_speaker"] == "xiaoyu"
        wait_for(
            lambda: get_room(client, headers, rid)["room"]["turn_count"] == 3 and get_room(client, headers, rid)["room"]["active_speaker"] is None,
            timeout=8, message="resumed fake headless reply did not arrive",
        )
        lines = args_log.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        second_argv = json.loads(lines[1])["argv"]
        idx = second_argv.index("--session-id")
        assert second_argv[idx + 1] == "session-fake-app-001"
        xy2 = [m for m in get_messages(client, headers, rid) if m["sender"] == "xiaoyu"]
        assert len(xy2) == 2 and "session-fake-app-001" in xy2[1]["content"]


def test_07_legacy_archive_files_untouched_and_only_new_summary_exported(tmp_path):
    root = tmp_path / "legacy"
    (root / "tasks").mkdir(parents=True)
    (root / "inbox").mkdir(parents=True)
    legacy_notes = root / "LEGACY_NOTES.md"
    legacy_task = root / "tasks" / "T-OLD_legacy.md"
    legacy_letter = root / "inbox" / "old_letter.md"
    legacy_notes.write_text("# legacy notes\n", encoding="utf-8")
    legacy_task.write_text("# old task\n", encoding="utf-8")
    legacy_letter.write_text("# old letter\n", encoding="utf-8")
    before = {p: p.read_bytes() for p in (legacy_notes, legacy_task, legacy_letter)}

    with open_hub(root) as (client, tokens, headers, settings):
        created = create_room(client, headers, title="归档不碰旧文件", starter="xiaoyu", max_turns=6)
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        done = wait_room(client, headers, rid, status="COMPLETED")
        summary = Path(done["latest_report"]["summary_md_path"])
        assert summary.name == f"{rid}_summary.md" and summary.is_file()
        assert summary.parent == settings.tasks_dir.resolve()
        exported = sorted(p.name for p in settings.tasks_dir.iterdir() if p.is_file())
        assert exported == sorted(["T-OLD_legacy.md", f"{rid}_summary.md"])
        for p, data in before.items():
            assert p.read_bytes() == data
        assert sorted(p.name for p in (root / "inbox").iterdir()) == ["old_letter.md"]
        assert legacy_letter.read_text(encoding="utf-8") == "# old letter\n"
        # SQLite truth source is under data/, tokens file restricted to data/.
        assert settings.db_path.is_file() and settings.tokens_file.is_file()
        assert Path(settings.db_path).parent == settings.data_dir


def test_ws_snapshot_and_rejects_bad_token_or_origin(hub_factory):
    with hub_factory(name="ws") as (client, tokens, headers, settings):
        created = create_room(client, headers, title="WS 测试", starter="xiaoyu")
        rid = created["room"]["id"]
        with client.websocket_connect(f"/ws/rooms/{rid}?token={tokens['owner']}", headers={"origin": "http://127.0.0.1:5173"}) as ws:
            snap = ws.receive_json()
            assert snap["event"] == "room_snapshot" and snap["room"]["id"] == rid
            assert len(snap["messages"]) == 1 and snap["latest_report"] is None
        with pytest.raises(Exception):
            with client.websocket_connect(f"/ws/rooms/{rid}?token=bad-token") as ws:
                ws.receive_json()
        with pytest.raises(Exception):
            with client.websocket_connect(f"/ws/rooms/{rid}?token={tokens['owner']}", headers={"origin": "https://evil.example"}) as ws:
                ws.receive_json()
