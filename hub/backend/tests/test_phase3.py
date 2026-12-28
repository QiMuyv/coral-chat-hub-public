from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from backend.adapters import BaseAdapter, DispatchContext, DispatchResult
from backend.database import Database
from conftest import (
    BlockingAdapter,
    create_room,
    get_messages,
    get_room,
    start_room,
    wait_for,
    wait_room,
)


def _rows(settings, table: str, room_id: str) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path))
    con.row_factory = sqlite3.Row
    try:
        key = "id" if table == "rooms" else "room_id"
        return [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE {key}=?", (room_id,)).fetchall()]
    finally:
        con.close()


def _audit_events(settings, room_id: str) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM audit_events WHERE room_id=? ORDER BY id", (room_id,)).fetchall()]
    finally:
        con.close()


def _create_chat(client, headers, **overrides):
    payload = {
        "room_type": "chat",
        "max_turns": 0,
        "burst_limit": 2,
        "stop_criteria": "",
        "adapter_xiaoqi": "mock",
        "adapter_xiaoyu": "mock",
        "starter": "xiaoyu",
        "auto_start": False,
    }
    payload.update(overrides)
    return create_room(client, headers, **payload)


class FixedKindAdapter(BaseAdapter):
    """Ignores protocol normalization on purpose to test the Hub's second guard."""

    def __init__(self, kind: str, reply_to: str | None = None):
        self.kind = kind
        self.reply_to = reply_to
        self.calls = 0

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.calls += 1
        return DispatchResult(
            kind=self.kind,
            content=f"fixed-kind-{self.kind}-{self.calls}",
            mentions=["owner"],
            reply_to=self.reply_to,
            runtime_backend="fixed-test",
        )


def test_chat_auto_waves_alternate_cap_and_wait_for_owner(hub_factory):
    with hub_factory(name="chat_waves") as (client, tokens, headers, settings):
        created = _create_chat(
            client, headers, burst_limit=2, auto_start=True, title="自由聊天波次",
            initial_prompt="大家好呀，先聊两句今天最开心的事。",
        )
        rid = created["room"]["id"]
        assert created["room"]["room_type"] == "chat" and created["room"]["max_turns"] == 0
        assert created["room"]["burst_limit"] == 2

        # auto_start with no @ -> alternate xiaoyu then xiaoqi, then silently wait for owner.
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] == 2,
        )
        room = data["room"]
        assert room["status"] == "RUNNING" and room["active_speaker"] is None and room["next_speaker"] is None
        assert room["burst_remaining"] == 0 and room["last_agent_sender"] == "xiaoqi"
        assert room["max_turns"] == 0 and data["latest_report"] is None
        msgs = get_messages(client, headers, rid)
        assert [m["sender"] for m in msgs] == ["owner", "xiaoyu", "xiaoqi"]
        assert [m["kind"] for m in msgs] == ["owner_cmd", "chat", "chat"]
        # MockAdapter would emit approved_done/ready_to_finish later; chat must downgrade.
        time.sleep(0.2)
        assert len(get_messages(client, headers, rid)) == 3

        # Explicit single @ on the same agent who just spoke is allowed, gets exactly one reply.
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"], json={
                "kind": "chat", "content": "@小七 再补充一句", "mentions": ["xiaoqi"],
                "expected_seq": data["room"]["expected_seq"],
            },
        )
        assert r.status_code == 200, r.text
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] == 3,
        )
        assert data["room"]["last_agent_sender"] == "xiaoqi" and data["room"]["burst_remaining"] == 0
        assert [m["sender"] for m in get_messages(client, headers, rid)] == ["owner", "xiaoyu", "xiaoqi", "owner", "xiaoqi"]
        assert [m["kind"] for m in get_messages(client, headers, rid)] == ["owner_cmd", "chat", "chat", "chat", "chat"]

        # Mentioning both behaves like no @: budget = burst_limit, starts with the OTHER agent.
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"], json={
                "kind": "chat", "content": "@小七 @小雨 一起聊聊", "mentions": ["xiaoqi", "xiaoyu"],
                "expected_seq": data["room"]["expected_seq"],
            },
        )
        assert r.status_code == 200, r.text
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] == 5,
        )
        senders = [m["sender"] for m in get_messages(client, headers, rid)]
        assert senders[-3:] == ["owner", "xiaoyu", "xiaoqi"]
        assert data["room"]["last_agent_sender"] == "xiaoqi" and data["room"]["burst_limit"] == 2

        # No mention also alternates up to burst_limit and stops (never loops forever).
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"], json={
                "kind": "owner_cmd", "content": "继续聊呀", "mentions": [],
                "expected_seq": data["room"]["expected_seq"],
            },
        )
        assert r.status_code == 200, r.text
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] == 7,
        )
        assert data["room"]["status"] == "RUNNING"
        assert [m["kind"] for m in get_messages(client, headers, rid)][-2:] == ["chat", "chat"]

        # Chat forbids next_speaker override and /extend.
        before = get_messages(client, headers, rid)
        bad = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"], json={
                "kind": "chat", "content": "指定下一位", "mentions": [], "next_speaker": "xiaoqi",
                "expected_seq": data["room"]["expected_seq"],
            },
        )
        assert bad.status_code == 400 and "next_speaker" in bad.json()["detail"]
        assert len(get_messages(client, headers, rid)) == len(before)
        ext = client.post(f"/api/rooms/{rid}/extend", headers=headers["owner"], json={"add_turns": 2, "auto_resume": True})
        assert ext.status_code == 409


def test_chat_start_initial_single_mention_and_restart_wave(hub_factory):
    with hub_factory(name="chat_start") as (client, tokens, headers, settings):
        created = _create_chat(
            client, headers, burst_limit=3, starter="xiaoyu", auto_start=False,
            stop_criteria="", initial_prompt="初始任务", mentions=["xiaoqi"],
        )
        rid = created["room"]["id"]
        assert created["room"]["status"] == "DRAFT" and created["room"]["max_turns"] == 0
        started = start_room(client, headers, rid)
        # DRAFT start honors the initial owner message's single mention -> exactly 1 reply.
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] == 1,
        )
        assert data["room"]["last_agent_sender"] == "xiaoqi" and data["room"]["burst_remaining"] == 0
        assert [m["sender"] for m in get_messages(client, headers, rid)] == ["owner", "xiaoqi"]

        # /start while waiting for owner opens a fresh generic wave with burst_limit replies.
        started = start_room(client, headers, rid, starter="xiaoyu")
        assert started["room"]["status"] == "RUNNING"
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] == 4,
        )
        msgs = get_messages(client, headers, rid)
        assert [m["sender"] for m in msgs] == ["owner", "xiaoqi", "xiaoyu", "xiaoqi", "xiaoyu"]
        assert data["room"]["waiting_for_owner"] is True and data["room"]["turn_count"] == 4

        # Pause/stop work for chat and produce a report; resume starts another wave.
        paused = client.post(f"/api/rooms/{rid}/pause", headers=headers["owner"], json={})
        assert paused.status_code == 200 and paused.json()["room"]["status"] == "PAUSED_BY_OWNER"
        report = get_room(client, headers, rid)["latest_report"]
        assert report["final_status"] == "PAUSED_BY_OWNER" and report["max_turns"] == 0
        start_room(client, headers, rid)
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] == 7,
        )
        assert data["room"]["last_agent_sender"] == "xiaoqi"


def test_chat_manual_replies_consume_burst_relax_same_agent_and_never_complete(hub_factory):
    with hub_factory(name="chat_manual") as (client, tokens, headers, settings):
        created = _create_chat(
            client, headers, burst_limit=3, starter="xiaoyu",
            adapter_xiaoqi="manual", adapter_xiaoyu="manual", initial_prompt="自由聊聊",
        )
        rid = created["room"]["id"]
        room = start_room(client, headers, rid)["room"]
        assert room["status"] == "RUNNING" and room["next_speaker"] == "xiaoyu" and room["burst_remaining"] == 3

        def post(sender, **body):
            return client.post(f"/api/rooms/{rid}/messages", headers=headers[sender], json=body)

        r1 = post("xiaoyu", kind="chat", content="小雨第一句", expected_seq=room["expected_seq"])
        assert r1.status_code == 200, r1.text
        assert r1.json()["room"]["turn_count"] == 1 and r1.json()["room"]["next_speaker"] == "xiaoqi"
        assert r1.json()["room"]["burst_remaining"] == 2
        seq = r1.json()["room"]["expected_seq"]
        r2 = post("xiaoqi", kind="chat", content="小七第二句", expected_seq=seq)
        assert r2.status_code == 200, r2.text
        assert r2.json()["room"]["turn_count"] == 2 and r2.json()["room"]["next_speaker"] == "xiaoyu"
        assert r2.json()["room"]["burst_remaining"] == 1
        seq = r2.json()["room"]["expected_seq"]

        # Manual agent tries ready_to_finish in chat -> stored as chat, no completion.
        r3 = post("xiaoyu", kind="ready_to_finish", content="假结案申请", expected_seq=seq)
        assert r3.status_code == 200, r3.text
        room3 = r3.json()["room"]
        assert room3["status"] == "RUNNING" and room3["turn_count"] == 3
        assert room3["next_speaker"] is None and room3["burst_remaining"] == 0 and room3["waiting_for_owner"] is True
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "chat", "chat", "chat"]
        assert msgs[-1]["reply_to"] is None
        assert get_room(client, headers, rid)["latest_report"] is None

        # Waiting for owner: an agent cannot self-dispatch.
        denied = post("xiaoqi", kind="chat", content="抢答", expected_seq=room3["expected_seq"])
        assert denied.status_code == 409 and "not your turn" in denied.json()["detail"]

        # Owner single-mentions xiaoqi (same as last_agent_sender) -> allowed; burst=1.
        r4 = post("owner", kind="chat", content="@小七 你再说一句", mentions=["xiaoqi"], expected_seq=room3["expected_seq"])
        assert r4.status_code == 200, r4.text
        room4 = r4.json()["room"]
        assert room4["next_speaker"] == "xiaoqi" and room4["burst_remaining"] == 1 and room4["status"] == "RUNNING"
        r5 = post("xiaoqi", kind="approved_done", content="手动伪造批准", expected_seq=room4["expected_seq"])
        assert r5.status_code == 200, r5.text
        room5 = r5.json()["room"]
        assert room5["status"] == "RUNNING" and room5["turn_count"] == 4
        assert room5["waiting_for_owner"] is True and room5["burst_remaining"] == 0
        msgs = get_messages(client, headers, rid)
        assert msgs[-1]["sender"] == "xiaoqi" and msgs[-1]["kind"] == "review" and msgs[-1]["reply_to"] is None
        assert get_room(client, headers, rid)["latest_report"] is None


def test_chat_backend_downgrades_adapter_ready_and_approved(hub_factory):
    xiaoyu = FixedKindAdapter("ready_to_finish")
    xiaoqi = FixedKindAdapter("approved_done")
    with hub_factory(name="chat_downgrade", overrides={("xiaoyu", "mock"): xiaoyu, ("xiaoqi", "mock"): xiaoqi}) as (client, tokens, headers, settings):
        created = _create_chat(client, headers, burst_limit=2, auto_start=True, title="防误结案")
        rid = created["room"]["id"]
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] == 2,
        )
        assert data["room"]["status"] == "RUNNING" and data["latest_report"] is None
        msgs = get_messages(client, headers, rid)
        assert [m["sender"] for m in msgs] == ["owner", "xiaoyu", "xiaoqi"]
        assert [m["kind"] for m in msgs] == ["owner_cmd", "chat", "review"]
        assert all(m["reply_to"] is None for m in msgs)
        assert xiaoyu.calls == 1 and xiaoqi.calls == 1


def test_chat_owner_interjection_cancels_inflight_and_resets_budget(hub_factory):
    slow = BlockingAdapter(delay=30.0)
    with hub_factory(name="chat_interject", overrides={("xiaoyu", "mock"): slow}) as (client, tokens, headers, settings):
        created = _create_chat(
            client, headers, burst_limit=2, auto_start=True, starter="xiaoyu",
            title="聊天插话", initial_prompt="先让小雨说两句",
        )
        rid = created["room"]["id"]
        wait_for(lambda: slow.started == 1, timeout=4, message="slow xiaoyu did not start")
        room = get_room(client, headers, rid)["room"]
        assert room["active_speaker"] == "xiaoyu" and room["status"] == "RUNNING"
        started_turn = room["turn_count"]

        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"], json={
                "kind": "chat", "content": "@小七 你来回这一句", "mentions": ["xiaoqi"],
                "expected_seq": room["expected_seq"],
            },
        )
        assert r.status_code == 200, r.text
        assert slow.cancelled >= 1
        data = wait_room(
            client, headers, rid,
            predicate=lambda r, d: r["waiting_for_owner"] and r["last_agent_sender"] == "xiaoqi",
        )
        assert data["room"]["status"] == "RUNNING" and data["room"]["burst_remaining"] == 0
        assert data["room"]["turn_count"] == started_turn + 1
        msgs = get_messages(client, headers, rid)
        assert [m["sender"] for m in msgs] == ["owner", "owner", "xiaoqi"]
        assert [m["kind"] for m in msgs] == ["owner_cmd", "chat", "chat"]
        assert all("too late" not in m["content"] for m in msgs)
        time.sleep(0.2)
        assert len(get_messages(client, headers, rid)) == 3


def test_delete_completed_room_cascade_audit_ws_and_default_summary_preserved(hub_factory):
    with hub_factory(name="delete_flow") as (client, tokens, headers, settings):
        created = create_room(client, headers, title="待删除已完成任务", starter="xiaoyu", max_turns=6)
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        data = wait_room(client, headers, rid, status="COMPLETED")
        summary = Path(data["latest_report"]["summary_md_path"])
        assert summary.is_file()
        approval = client.post(f"/api/rooms/{rid}/approvals", headers=headers["owner"], json={"scope": ["C:\\scope"], "ttl_sec": 600})
        assert approval.status_code == 200
        workspace = settings.rooms_dir / rid / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "temp.txt").write_text("temporary", encoding="utf-8")
        keep_marker = settings.tasks_dir / "T-KEEP.md"
        keep_marker.write_text("keep me", encoding="utf-8")
        other_summary = settings.tasks_dir / "R-20990101-99_summary.md"
        other_summary.write_text("unrelated archive", encoding="utf-8")

        assert client.delete(f"/api/rooms/{rid}").status_code == 401
        for role in ("xiaoqi", "xiaoyu"):
            assert client.delete(f"/api/rooms/{rid}", headers=headers[role]).status_code == 403
        assert client.delete("/api/rooms/R-NOPE-99", headers=headers["owner"]).status_code == 404

        ws_url = f"/ws/rooms/{rid}?token={tokens['owner']}"
        with client.websocket_connect(ws_url, headers={"origin": "http://127.0.0.1:5173"}) as ws:
            snap = ws.receive_json()
            assert snap["event"] == "room_snapshot"
            resp = client.delete(f"/api/rooms/{rid}", headers=headers["owner"])
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body == {
                "deleted": True,
                "room_id": rid,
                "summary_deleted": False,
                "workspace_deleted": False,
                "workspace_archived": False,
                "archive_id": None,
            }
            events = []
            while True:
                ev = ws.receive_json()
                events.append(ev)
                if ev["event"] == "room_deleted":
                    break
            assert events[-1] == {"event": "room_deleted", "room_id": rid}
            assert not any(e["event"] in ("report_ready", "message_created", "room_updated") for e in events)

        assert summary.is_file() and summary.read_text(encoding="utf-8")
        # Default delete MUST preserve the room workspace directory intact.
        assert (workspace / "temp.txt").read_text(encoding="utf-8") == "temporary"
        assert keep_marker.read_text(encoding="utf-8") == "keep me" and other_summary.read_text(encoding="utf-8") == "unrelated archive"
        assert not _rows(settings, "rooms", rid)
        for table in ("messages", "dispatches", "reports", "approvals"):
            assert _rows(settings, table, rid) == []
        assert client.get(f"/api/rooms/{rid}", headers=headers["owner"]).status_code == 404
        audits = _audit_events(settings, rid)
        deleted_audit = [e for e in audits if e["event_type"] == "room_deleted"]
        assert len(deleted_audit) == 1 and deleted_audit[0]["actor"] == "owner"
        payload = json.loads(deleted_audit[0]["payload_json"])
        assert payload["title"] == "待删除已完成任务" and payload["delete_summary_requested"] is False
        assert "temporary" not in json.dumps(payload) and "scope" not in json.dumps(payload)
        assert client.delete(f"/api/rooms/{rid}", headers=headers["owner"]).status_code == 404


def test_delete_summary_explicit_tamper_and_workspace_switch(hub_factory):
    with hub_factory(name="delete_summary") as (client, tokens, headers, settings):
        tasks_root = settings.tasks_dir.resolve()
        keep_marker = tasks_root / "R-20990101-01_summary.md"
        keep_marker.write_text("keep", encoding="utf-8")

        # 1) Explicit delete_summary=true removes only the exact archived summary.
        c1 = create_room(client, headers, title="删除归档测试一", starter="xiaoyu", max_turns=6)
        rid1 = c1["room"]["id"]
        start_room(client, headers, rid1)
        d1 = wait_room(client, headers, rid1, status="COMPLETED")
        summary1 = Path(d1["latest_report"]["summary_md_path"])
        assert summary1.is_file()
        ws1 = settings.rooms_dir / rid1 / "workspace"
        ws1.mkdir(parents=True, exist_ok=True)
        (ws1 / "x.txt").write_text("x", encoding="utf-8")
        r1 = client.delete(f"/api/rooms/{rid1}?delete_summary=true&delete_workspace=false", headers=headers["owner"])
        assert r1.status_code == 200, r1.text
        assert r1.json() == {
            "deleted": True,
            "room_id": rid1,
            "summary_deleted": True,
            "workspace_deleted": False,
            "workspace_archived": False,
            "archive_id": None,
        }
        assert not summary1.exists() and ws1.is_dir()
        assert keep_marker.read_text(encoding="utf-8") == "keep"

        # 2) Tampered summary_path pointing outside tasks_dir is refused; external file survives.
        external = settings.hub_dir / "external_keep.md"
        external.write_text("do not delete", encoding="utf-8")
        c2 = create_room(client, headers, title="删除归档测试二", starter="xiaoyu", max_turns=6)
        rid2 = c2["room"]["id"]
        start_room(client, headers, rid2)
        d2 = wait_room(client, headers, rid2, status="COMPLETED")
        actual_summary2 = Path(d2["latest_report"]["summary_md_path"])
        con = sqlite3.connect(str(settings.db_path))
        try:
            con.execute("UPDATE rooms SET summary_path=? WHERE id=?", (str(external), rid2))
            con.commit()
        finally:
            con.close()
        r2 = client.delete(f"/api/rooms/{rid2}?delete_summary=true", headers=headers["owner"])
        assert r2.status_code == 200, r2.text
        assert r2.json()["summary_deleted"] is False
        assert external.read_text(encoding="utf-8") == "do not delete" and actual_summary2.is_file()

        # 3) Chat room is deletable while waiting for owner (no force needed).
        c3 = _create_chat(client, headers, burst_limit=1, auto_start=True, title="可删除聊天室")
        rid3 = c3["room"]["id"]
        wait_room(client, headers, rid3, predicate=lambda r, d: r["waiting_for_owner"])
        r3 = client.delete(f"/api/rooms/{rid3}", headers=headers["owner"])
        assert r3.status_code == 200 and r3.json()["deleted"] is True
        assert client.get(f"/api/rooms/{rid3}", headers=headers["owner"]).status_code == 404


def test_delete_workspace_soft_archive_and_confirmed_archive_management(hub_factory):
    with hub_factory(name="archive_mgmt") as (client, tokens, headers, settings):
        # Unrelated historical archive outside deleted_workspaces must never be touched.
        legacy_backup = settings.archive_dir / "20261226_consolidation_backup"
        legacy_backup.mkdir(parents=True, exist_ok=True)
        (legacy_backup / "keep.txt").write_text("do not touch", encoding="utf-8")

        # 1) Default delete (delete_workspace omitted) preserves workspace as retained_workspaces.
        c1 = create_room(client, headers, title="默认保留测试房", starter="xiaoyu", max_turns=6)
        rid1 = c1["room"]["id"]
        ws1 = settings.rooms_dir / rid1 / "workspace"
        ws1.mkdir(parents=True, exist_ok=True)
        (ws1 / "notes.txt").write_text("keep default", encoding="utf-8")
        r1 = client.delete(f"/api/rooms/{rid1}", headers=headers["owner"])
        assert r1.status_code == 200, r1.text
        assert r1.json()["workspace_deleted"] is False and r1.json()["workspace_archived"] is False
        assert (ws1 / "notes.txt").read_text(encoding="utf-8") == "keep default"

        # Active room cannot be manually archived.
        c_active = create_room(client, headers, title="仍在活跃房间", starter="xiaoyu", max_turns=6)
        rid_active = c_active["room"]["id"]
        ws_active = settings.rooms_dir / rid_active / "workspace"
        ws_active.mkdir(parents=True, exist_ok=True)
        (ws_active / "live.txt").write_text("live", encoding="utf-8")
        assert client.post(f"/api/archives/workspaces/{rid_active}/archive", headers=headers["owner"]).status_code == 409
        assert client.post(f"/api/archives/workspaces/{rid1}/archive", headers=headers["xiaoqi"]).status_code == 403

        listed = client.get("/api/archives/workspaces", headers=headers["owner"])
        assert listed.status_code == 200, listed.text
        retained_ids = {item["room_id"] for item in listed.json()["retained_workspaces"]}
        assert rid1 in retained_ids and rid_active not in retained_ids

        # Manually archive the retained workspace.
        arch1 = client.post(f"/api/archives/workspaces/{rid1}/archive", headers=headers["owner"])
        assert arch1.status_code == 200, arch1.text
        aid1 = arch1.json()["archive_id"]
        assert aid1 and not (settings.rooms_dir / rid1).exists()
        assert (settings.archive_dir / "deleted_workspaces" / aid1 / "workspace" / "notes.txt").read_text(encoding="utf-8") == "keep default"

        # 2) Explicit delete_workspace=true soft-archives instead of hard-deleting.
        c2 = create_room(client, headers, title="显式归档测试房", starter="xiaoyu", max_turns=6)
        rid2 = c2["room"]["id"]
        ws2 = settings.rooms_dir / rid2 / "workspace"
        ws2.mkdir(parents=True, exist_ok=True)
        (ws2 / "model.py").write_text("print('ok')\n", encoding="utf-8")
        r2 = client.delete(f"/api/rooms/{rid2}?delete_workspace=true", headers=headers["owner"])
        assert r2.status_code == 200, r2.text
        b2 = r2.json()
        assert b2["workspace_deleted"] is False and b2["workspace_archived"] is True and b2["archive_id"]
        aid2 = b2["archive_id"]
        assert not (settings.rooms_dir / rid2).exists()
        assert (settings.archive_dir / "deleted_workspaces" / aid2 / "workspace" / "model.py").read_text(encoding="utf-8") == "print('ok')\n"
        audits2 = _audit_events(settings, rid2)
        assert any(e["event_type"] == "room_workspace_archived" for e in audits2)

        # 3) Archive permanent deletion requires owner + confirm=true and validates archive_id strictly.
        assert client.delete(f"/api/archives/workspaces/{aid1}").status_code == 401
        assert client.delete(f"/api/archives/workspaces/{aid1}?confirm=true", headers=headers["xiaoyu"]).status_code == 403
        assert client.delete(f"/api/archives/workspaces/{aid1}", headers=headers["owner"]).status_code == 400
        assert client.delete(f"/api/archives/workspaces/{aid1}?confirm=false", headers=headers["owner"]).status_code == 400
        assert client.delete("/api/archives/workspaces/20261226_consolidation_backup?confirm=true", headers=headers["owner"]).status_code == 400
        assert client.delete("/api/archives/workspaces/..%5C20261226_consolidation_backup?confirm=true", headers=headers["owner"]).status_code in (400, 404)
        assert (settings.archive_dir / "deleted_workspaces" / aid1).is_dir()

        del1 = client.delete(f"/api/archives/workspaces/{aid1}?confirm=true", headers=headers["owner"])
        assert del1.status_code == 200, del1.text
        assert del1.json()["deleted"] is True and del1.json()["archive_id"] == aid1 and del1.json()["freed_bytes"] > 0
        assert not (settings.archive_dir / "deleted_workspaces" / aid1).exists()
        assert (settings.archive_dir / "deleted_workspaces" / aid2).is_dir()
        assert (legacy_backup / "keep.txt").read_text(encoding="utf-8") == "do not touch"
        audits1 = _audit_events(settings, rid1)
        assert any(e["event_type"] == "archive_workspace_deleted" for e in audits1)


def test_delete_inflight_requires_force_kills_and_never_finalizes(hub_factory):
    slow = BlockingAdapter(delay=30.0)
    with hub_factory(name="delete_force", overrides={("xiaoyu", "mock"): slow}) as (client, tokens, headers, settings):
        created = create_room(
            client, headers, title="在途强制删除", starter="xiaoyu", max_turns=6,
            adapter_xiaoqi="mock", adapter_xiaoyu="mock",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        wait_for(lambda: slow.started == 1, timeout=4, message="slow dispatch did not start")
        assert get_room(client, headers, rid)["room"]["active_speaker"] == "xiaoyu"

        denied = client.delete(f"/api/rooms/{rid}", headers=headers["owner"])
        assert denied.status_code == 409 and "force" in denied.json()["detail"]
        assert slow.cancelled == 0
        still = get_room(client, headers, rid)
        assert still["room"]["active_speaker"] == "xiaoyu" and still["latest_report"] is None
        rows = _rows(settings, "dispatches", rid)
        assert rows[0]["status"] == "running"

        forced = client.delete(f"/api/rooms/{rid}?force=true&delete_summary=true", headers=headers["owner"])
        assert forced.status_code == 200, forced.text
        body = forced.json()
        assert body["deleted"] is True and body["room_id"] == rid
        assert body["summary_deleted"] is False and body["workspace_deleted"] is False
        assert slow.cancelled >= 1
        assert client.get(f"/api/rooms/{rid}", headers=headers["owner"]).status_code == 404
        for table in ("messages", "dispatches", "reports", "approvals"):
            assert _rows(settings, table, rid) == []
        assert not (settings.tasks_dir / f"{rid}_summary.md").exists()
        audits = _audit_events(settings, rid)
        event_types = [e["event_type"] for e in audits]
        assert "room_deletion_started" in event_types and "room_deleted" in event_types
        assert "report_generated" not in event_types
        time.sleep(0.2)
        assert not (settings.tasks_dir / f"{rid}_summary.md").exists()


def test_room_id_never_reused_after_deleting_last_room(hub_factory):
    with hub_factory(name="id_seq") as (client, tokens, headers, settings):
        c1 = create_room(client, headers, title="ID 1")
        rid1 = c1["room"]["id"]
        m = re.match(r"^(R-\d{8}-)(\d+)$", rid1)
        assert m and int(m.group(2)) == 1
        prefix = m.group(1)
        r = client.delete(f"/api/rooms/{rid1}", headers=headers["owner"])
        assert r.status_code == 200
        c2 = create_room(client, headers, title="ID 2")
        rid2 = c2["room"]["id"]
        assert rid2 != rid1 and rid2 == f"{prefix}02"
        c3 = create_room(client, headers, title="ID 3")
        rid3 = c3["room"]["id"]
        assert rid3 == f"{prefix}03"
        assert client.delete(f"/api/rooms/{rid3}", headers=headers["owner"]).status_code == 200
        c4 = create_room(client, headers, title="ID 4")
        assert c4["room"]["id"] == f"{prefix}04"
        # Remaining rooms still listable and untouched.
        ids = {r["id"] for r in client.get("/api/rooms", headers=headers["owner"]).json()["rooms"]}
        assert ids == {rid2, f"{prefix}04"}


def test_database_migrates_legacy_schema_preserving_data_and_seeding_seq(tmp_path):
    legacy = tmp_path / "legacy_coral.db"
    con = sqlite3.connect(str(legacy))
    try:
        con.executescript(
            """
            CREATE TABLE rooms (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                initial_prompt TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL CHECK (status IN ('DRAFT','RUNNING','COMPLETED','PAUSED_LIMIT','PAUSED_BY_OWNER','PAUSED_ERROR')),
                task_mode TEXT NOT NULL CHECK (task_mode IN ('discuss','code')),
                turn_timeout_sec INTEGER NOT NULL,
                max_turns INTEGER NOT NULL,
                turn_count INTEGER NOT NULL DEFAULT 0,
                stop_criteria TEXT NOT NULL DEFAULT '',
                starter TEXT NOT NULL,
                active_speaker TEXT,
                next_speaker TEXT,
                last_agent_sender TEXT,
                expected_seq INTEGER NOT NULL DEFAULT 0,
                write_scope_json TEXT NOT NULL DEFAULT '[]',
                adapter_xiaoqi TEXT NOT NULL,
                adapter_xiaoyu TEXT NOT NULL,
                summary_path TEXT,
                last_reason TEXT,
                adapter_state_json TEXT NOT NULL DEFAULT '{}',
                version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE messages (
                room_id TEXT NOT NULL REFERENCES rooms(id),
                seq INTEGER NOT NULL,
                msg_id TEXT NOT NULL UNIQUE,
                sender TEXT NOT NULL,
                mentions_json TEXT NOT NULL DEFAULT '[]',
                kind TEXT NOT NULL,
                reply_to TEXT,
                turn_no INTEGER NOT NULL DEFAULT 0,
                content TEXT NOT NULL,
                refs_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                PRIMARY KEY (room_id, seq)
            );
            CREATE TABLE audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT,
                actor TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            """
        )
        con.execute(
            """INSERT INTO rooms(id,title,initial_prompt,status,task_mode,turn_timeout_sec,max_turns,turn_count,
               stop_criteria,starter,active_speaker,next_speaker,last_agent_sender,expected_seq,write_scope_json,
               adapter_xiaoqi,adapter_xiaoyu,summary_path,last_reason,adapter_state_json,version,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("R-20250101-01", "历史示例房间", "历史示例任务", "COMPLETED", "discuss", 600, 6, 4,
             "示例完成条件", "xiaoyu", None, None, "xiaoqi", 6, "[]", "antigravity_q1", "headless",
             "C:\\CoralChatHub\\tasks\\R-20250101-01_summary.md", None, "{}", 9,
             "2026-12-25T13:00:00+08:00", "2026-12-25T13:10:00+08:00"),
        )
        con.execute(
            "INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,content,refs_json,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("R-20250101-01", 1, "legacy-msg-1", "owner", "[]", "owner_cmd", None, 0, "历史示例任务", "[]", "2026-12-25T13:00:00+08:00"),
        )
        con.execute("INSERT INTO audit_events(room_id,actor,event_type,payload_json,created_at) VALUES(?,?,?,?,?)",
            ("R-20250101-07", "owner", "room_deleted", "{}", "2026-12-25T13:05:00+08:00"))
        con.commit()
    finally:
        con.close()

    db = Database(legacy)
    try:
        cols = {r[1] for r in db._conn.execute("PRAGMA table_info(rooms)").fetchall()}
        assert {"room_type", "burst_limit", "burst_remaining", "auto_parallel_enabled"} <= cols
        row = dict(db._conn.execute("SELECT * FROM rooms WHERE id='R-20250101-01'").fetchone())
        assert row["title"] == "历史示例房间" and row["status"] == "COMPLETED"
        assert row["room_type"] == "task" and row["burst_limit"] == 2 and row["burst_remaining"] == 0
        assert row["auto_parallel_enabled"] == 0
        assert row["turn_count"] == 4 and row["summary_path"].endswith("R-20250101-01_summary.md")
        msg = db._conn.execute("SELECT * FROM messages WHERE msg_id='legacy-msg-1'").fetchone()
        assert msg is not None and msg["content"] == "历史示例任务" and msg["sender"] == "owner"
        seq = db._conn.execute("SELECT next_n FROM room_id_seq WHERE prefix='R-20250101-'").fetchone()[0]
        assert seq == 8  # max(live 01, audit-deleted 07) + 1, so deleted ids are never reused
    finally:
        db.close()

    # Second startup is idempotent and preserves every value.
    db2 = Database(legacy)
    try:
        cols2 = {r[1] for r in db2._conn.execute("PRAGMA table_info(rooms)").fetchall()}
        assert {"room_type", "burst_limit", "burst_remaining", "auto_parallel_enabled"} <= cols2
        row = dict(db2._conn.execute("SELECT * FROM rooms WHERE id='R-20250101-01'").fetchone())
        assert row["room_type"] == "task" and row["burst_limit"] == 2 and row["burst_remaining"] == 0
        assert row["auto_parallel_enabled"] == 0
        assert db2._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
    finally:
        db2.close()


def test_adapter_invalid_reply_to_downgraded_for_chat_but_rejected_for_approved_done(hub_factory):
    class BogusReplyAdapter(BaseAdapter):
        def __init__(self, kind: str = "chat"):
            self.kind = kind

        async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
            return DispatchResult(
                content=f"回复内容 ({self.kind})",
                kind=self.kind,
                reply_to="non-existent-msg-id-12345",
                refs=[],
                mentions=["owner"],
                runtime_backend="fake-test",
            )

        async def cancel(self, dispatch_id: str) -> None:
            return None

    # 1) Free-chat bogus reply_to -> silently cleared to None, audited, room does NOT enter PAUSED_ERROR.
    with hub_factory(name="rt_downgrade_chat", overrides={("xiaoqi", "mock"): BogusReplyAdapter("chat")}) as (client, tokens, headers, settings):
        created = _create_chat(client, headers, burst_limit=1, starter="xiaoqi", auto_start=True, title="reply_to降级测试")
        rid = created["room"]["id"]
        data = wait_room(client, headers, rid, predicate=lambda r, d: r["waiting_for_owner"] and r["turn_count"] >= 1)
        assert data["room"]["status"] == "RUNNING"
        msgs = get_messages(client, headers, rid)
        agent_msg = next(m for m in msgs if m["sender"] == "xiaoqi")
        assert agent_msg["kind"] == "chat" and agent_msg["reply_to"] is None
        audits = _audit_events(settings, rid)
        assert any(e["event_type"] == "reply_to_downgraded" for e in audits)

    # 2) Task approved_done bogus reply_to -> still strictly rejected (PAUSED_ERROR).
    with hub_factory(name="rt_strict_app", overrides={("xiaoqi", "mock"): BogusReplyAdapter("approved_done")}) as (client, tokens, headers, settings):
        created = create_room(client, headers, title="双签严格校验", starter="xiaoqi", max_turns=6, adapter_xiaoqi="mock", adapter_xiaoyu="mock")
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        data = wait_room(client, headers, rid, status="PAUSED_ERROR")
        assert data["room"]["status"] == "PAUSED_ERROR"
        msgs = get_messages(client, headers, rid)
        assert not any(m["sender"] == "xiaoqi" and m["kind"] == "approved_done" for m in msgs)
