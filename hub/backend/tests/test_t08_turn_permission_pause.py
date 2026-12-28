"""Comprehensive T-20261225-08 tests:
1. SSOT turn counting (owner/system/failed/aborted excluded; custom agent roster supported)
2. 3-tier permission_mode (read_only / workspace_rw / full_rw + confirm + legacy fail-closed DB migration)
3. PAUSED_NEEDS_OWNER_INPUT, mutex with dual-sign, paused owner posting, Send & Resume,
   and consecutive pause-resume unconsumed anchor preservation without truncation
4. Stage-based resumption after COMPLETED with immutable stage archive & cross-stage / self-approval guard
5. PAUSED_LIMIT owner posting + cumulative /extend resume
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from backend.adapters.base import AdapterError, BaseAdapter, DispatchContext, DispatchResult
from backend.config import Settings
from backend.database import Database
from backend.turns import count_formal_turns, normalize_permission_mode
from conftest import create_room, get_messages, get_room, open_hub, start_room, wait_room
from xiaoqi_adapter.protocol import build_turn_prompt, parse_structured_reply


class _ScriptedAdapter(BaseAdapter):
    name = "scripted"

    def __init__(self, steps: list):
        self.steps = list(steps)
        self.contexts: list[DispatchContext] = []
        self.prompts: list[str] = []

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.contexts.append(ctx)
        prompt = build_turn_prompt(
            agent=ctx.agent,
            room=ctx.room,
            messages=ctx.messages,
            turn_no=ctx.turn_no,
            effective_write_scope=ctx.effective_write_scope,
            workspace_dir=ctx.workspace_dir,
            permission_mode=ctx.permission_mode,
            unconsumed_owner_anchor_seq=ctx.unconsumed_owner_anchor_seq,
            pause_boundary_seq=ctx.pause_boundary_seq,
            current_stage=ctx.current_stage,
        )
        self.prompts.append(prompt)
        if not self.steps:
            return DispatchResult(kind="chat", content="default reply", mentions=[ctx.other_agent], runtime_backend="scripted")
        action = self.steps.pop(0)
        if isinstance(action, Exception):
            raise action
        if callable(action):
            return action(ctx)
        return action


def test_01_ssot_turn_counting_whitelist_custom_roster_and_failed_turns(hub_factory) -> None:
    # Pure SSOT unit checks: custom roster derived without multi-place hardcoding.
    sample_msgs = [
        {"sender": "owner", "kind": "owner_cmd", "stage": 1},
        {"sender": "owner", "kind": "chat", "stage": 1},
        {"sender": "system", "kind": "report", "stage": 1},
        {"sender": "system", "kind": "system", "stage": 1},
        {"sender": "unknown_bot", "kind": "chat", "stage": 1},
        {"sender": "xiaoyu", "kind": "proposal", "stage": 1},
        {"sender": "xiaoqi", "kind": "review", "stage": 1},
        {"sender": "xiaobai", "kind": "evidence", "stage": 1},
    ]
    assert count_formal_turns(sample_msgs) == 2
    assert count_formal_turns(sample_msgs, agent_senders=("xiaoqi", "xiaoyu", "xiaobai")) == 3
    assert count_formal_turns(sample_msgs, room={"agent_senders": ["xiaobai"]}) == 1
    assert normalize_permission_mode("bogus") == "read_only"
    assert normalize_permission_mode(None) == "read_only"

    # End-to-end: failed dispatch burns 0 turns, owner chat burns 0 turns, only formal agent reply counts.
    yu = _ScriptedAdapter([
        AdapterError("transient failure"),
        DispatchResult(kind="proposal", content="小雨正式提案", mentions=["xiaoqi"], runtime_backend="scripted"),
    ])
    with hub_factory(name="t08_ssot", overrides={("xiaoyu", "mock"): yu}) as (client, _tokens, headers, _settings):
        created = create_room(
            client, headers, title="SSOT 轮数测试", starter="xiaoyu", max_turns=4,
            adapter_xiaoqi="manual", adapter_xiaoyu="mock",
        )
        rid = created["room"]["id"]
        assert created["room"]["turn_count"] == 0  # owner_cmd = 0 turns

        start_room(client, headers, rid)
        failed = wait_room(client, headers, rid, status="PAUSED_ERROR", timeout=5)
        assert failed["room"]["turn_count"] == 0
        assert failed["latest_report"]["turn_count"] == 0

        # Owner posts chat while paused -> seq increments, turn_count stays 0!
        p_msg = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["owner"],
            json={"kind": "chat", "content": "主人普通补充发言"},
        )
        assert p_msg.status_code == 200
        assert p_msg.json()["room"]["turn_count"] == 0
        assert p_msg.json()["room"]["status"] == "PAUSED_ERROR"

        # Resume -> xiaoyu succeeds -> turn_count becomes 1 across API, prompt, list_rooms!
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="RUNNING", predicate=lambda r, _d: r["turn_count"] == 1)
        assert "Turn 1 / 4" in yu.prompts[-1]
        listed = client.get("/api/rooms", headers=headers["owner"]).json()["rooms"]
        assert next(r for r in listed if r["id"] == rid)["turn_count"] == 1


def test_02_permission_mode_tiers_confirm_and_legacy_db_fail_closed(hub_factory, tmp_path) -> None:
    cap = _ScriptedAdapter([
        DispatchResult(kind="chat", content="turn1", mentions=["xiaoyu"], runtime_backend="scripted"),
        DispatchResult(kind="chat", content="turn2", mentions=["xiaoyu"], runtime_backend="scripted"),
        DispatchResult(kind="chat", content="turn3", mentions=["xiaoyu"], runtime_backend="scripted"),
    ])
    with hub_factory(name="t08_perm", overrides={("xiaoqi", "mock"): cap}) as (client, _tokens, headers, settings):
        # 1. full_rw without confirm_full_rw -> rejected 422.
        bad_full = client.post(
            "/api/rooms",
            headers=headers["owner"],
            json={
                "title": "未确认高风险",
                "initial_prompt": "test",
                "task_mode": "code",
                "permission_mode": "full_rw",
                "confirm_full_rw": False,
                "adapter_xiaoqi": "mock",
                "adapter_xiaoyu": "manual",
            },
        )
        assert bad_full.status_code == 422

        # 2. workspace_rw auto-binds @workspace and grants effective_write_scope on Turn 1.
        ws_room = client.post(
            "/api/rooms",
            headers=headers["owner"],
            json={
                "title": "工作区读写房",
                "initial_prompt": "写代码",
                "room_type": "chat",
                "burst_limit": 1,
                "task_mode": "code",
                "permission_mode": "workspace_rw",
                "starter": "xiaoqi",
                "adapter_xiaoqi": "mock",
                "adapter_xiaoyu": "manual",
                "auto_start": True,
            },
        )
        assert ws_room.status_code == 200, ws_room.text
        rid = ws_room.json()["room"]["id"]
        ws_dir = str((settings.rooms_dir / rid / "workspace").resolve(strict=False))
        assert ws_room.json()["room"]["permission_mode"] == "workspace_rw"
        assert ws_room.json()["room"]["write_scope"] == [ws_dir]
        wait_room(client, headers, rid, status="RUNNING", predicate=lambda r, _d: len(cap.contexts) == 1 and r["waiting_for_owner"])
        assert cap.contexts[0].permission_mode == "workspace_rw"
        assert cap.contexts[0].effective_write_scope == [ws_dir]
        assert "仅工作区读写" in cap.prompts[0] and "提示词软约束" in cap.prompts[0]

        # 3. Non-owner cannot change permission_mode (403); owner upgrade to full_rw without confirm -> 422.
        assert client.put(
            f"/api/rooms/{rid}/permission-mode",
            headers=headers["xiaoqi"],
            json={"permission_mode": "full_rw", "confirm_full_rw": True},
        ).status_code == 403
        assert client.put(
            f"/api/rooms/{rid}/permission-mode",
            headers=headers["owner"],
            json={"permission_mode": "full_rw", "confirm_full_rw": False},
        ).status_code == 422

        # 4. Mid-room upgrade to full_rw with confirm_full_rw=True takes effect on next turn.
        up = client.put(
            f"/api/rooms/{rid}/permission-mode",
            headers=headers["owner"],
            json={"permission_mode": "full_rw", "confirm_full_rw": True},
        )
        assert up.status_code == 200 and up.json()["room"]["permission_mode"] == "full_rw"
        client.post(f"/api/rooms/{rid}/messages", headers=headers["owner"], json={"kind": "chat", "content": "继续", "mentions": ["xiaoqi"]})
        wait_room(client, headers, rid, status="RUNNING", predicate=lambda r, _d: len(cap.contexts) == 2 and r["waiting_for_owner"])
        assert cap.contexts[1].permission_mode == "full_rw"
        assert "full_rw" in cap.prompts[1]

        # 5. Mid-room downgrade to read_only revokes active approvals and drops effective write scope.
        dn = client.put(
            f"/api/rooms/{rid}/permission-mode",
            headers=headers["owner"],
            json={"permission_mode": "read_only"},
        )
        assert dn.status_code == 200 and dn.json()["room"]["permission_mode"] == "read_only"
        client.post(f"/api/rooms/{rid}/messages", headers=headers["owner"], json={"kind": "chat", "content": "只读", "mentions": ["xiaoqi"]})
        wait_room(client, headers, rid, status="RUNNING", predicate=lambda r, _d: len(cap.contexts) == 3 and r["waiting_for_owner"])
        assert cap.contexts[2].permission_mode == "read_only"
        assert cap.contexts[2].effective_write_scope == []

    # 6. Legacy pre-T-08 SQLite DB migration: fail-closed read_only + widened CHECK allows PAUSED_NEEDS_OWNER_INPUT.
    legacy_root = tmp_path / "legacy_db_mig"
    legacy_settings = Settings.for_test(legacy_root, api_key="test-key")
    legacy_settings.data_dir.mkdir(parents=True)
    con = sqlite3.connect(str(legacy_settings.db_path))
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
        INSERT INTO rooms VALUES (
            'R-20261224-01','历史旧房','旧任务','COMPLETED','code',1200,6,9,'stop',
            'xiaoyu',NULL,NULL,'xiaoqi',3,'[]','manual','manual',NULL,NULL,'{}',1,
            '2026-12-24T10:00:00+08:00','2026-12-24T10:05:00+08:00'
        );
        INSERT INTO messages VALUES ('R-20261224-01',1,'om1','owner','[]','owner_cmd',NULL,0,'旧任务','[]','2026-12-24T10:00:00+08:00');
        INSERT INTO messages VALUES ('R-20261224-01',2,'am1','xiaoyu','[]','ready_to_finish',NULL,1,'完成','[]','2026-12-24T10:02:00+08:00');
        INSERT INTO messages VALUES ('R-20261224-01',3,'am2','xiaoqi','[]','approved_done','am1',2,'通过','[]','2026-12-24T10:03:00+08:00');
        """
    )
    con.commit()
    con.close()

    with open_hub(legacy_root) as (client, _tokens, headers, _s):
        r = get_room(client, headers, "R-20261224-01")["room"]
        assert r["permission_mode"] == "read_only"  # fail-closed even for legacy task_mode='code'!
        assert r["turn_count"] == 2  # SSOT recomputed read-only from messages (ignoring corrupted 9)!
        assert len(r["stages"]) == 1
        assert r["stages"][0]["ready_msg_id"] == "am1" and r["stages"][0]["approved_msg_id"] == "am2"


def test_03_needs_owner_input_mutex_paused_posting_and_anchor_preservation(hub_factory) -> None:
    # 1. Protocol parser mutex: needs_owner_input + approved_done / ready_to_finish -> fail-safe downgrade + keep pause!
    parsed_mutex = parse_structured_reply(
        '请主人拍板\n```coral-control\n{"kind":"approved_done","reply_to":"r1","needs_owner_input":true,"owner_question":"选方案A还是B？"}\n```',
        agent="xiaoqi",
        messages=[{"msg_id": "r1", "sender": "xiaoyu", "kind": "ready_to_finish", "stage": 1}],
    )
    assert parsed_mutex.needs_owner_input is True
    assert parsed_mutex.owner_question == "选方案A还是B？"
    assert parsed_mutex.kind == "review" and parsed_mutex.reply_to is None

    # 2. Full flow: xiaoqi asks owner (with mutex attempt!) -> atomic PAUSED_NEEDS_OWNER_INPUT ->
    #    owner sends long msg 1 (>2500 chars) -> resume fails (0 agent success) -> pause again ->
    #    owner sends msg 2 with resume=True -> xiaoqi (asker!) receives BOTH msg 1 (UNTRUNCATED) & msg 2!
    long_owner_msg = "主人超长补充指示：" + ("A" * 2400) + "【末尾关键暗号-TAIL-OK】"
    qi = _ScriptedAdapter([
        DispatchResult(
            kind="ready_to_finish",  # must be fail-safe downgraded due to mutex!
            content="请问主人选择方案1还是方案2？",
            mentions=["owner"],
            needs_owner_input=True,
            owner_question="方案1 vs 方案2 请拍板",
            runtime_backend="scripted",
        ),
        AdapterError("temporary network hiccup before consuming"),
        DispatchResult(
            kind="proposal",
            content="已完整收到两条主人指示！",
            mentions=["xiaoyu"],
            runtime_backend="scripted",
        ),
    ])
    with hub_factory(name="t08_pause_input", overrides={("xiaoqi", "mock"): qi}) as (client, _tokens, headers, _settings):
        created = create_room(
            client, headers, title="征求主人意见与锚点防漏注", starter="xiaoqi", max_turns=6,
            adapter_xiaoqi="mock", adapter_xiaoyu="manual",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        paused = wait_room(client, headers, rid, status="PAUSED_NEEDS_OWNER_INPUT", timeout=5)
        r = paused["room"]
        assert r["turn_count"] == 1
        assert r["owner_input_asker"] == "xiaoqi"
        assert r["owner_question"] == "方案1 vs 方案2 请拍板"
        assert r["next_speaker"] == "xiaoqi"
        msgs_now = get_messages(client, headers, rid)
        assert msgs_now[-1]["kind"] == "proposal"  # downgraded from ready_to_finish due to mutex!

        # Owner posts long message 1 while paused (resume=False -> stays paused, 0 turns, no dispatch).
        p1 = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["owner"],
            json={"kind": "chat", "content": long_owner_msg, "resume": False},
        )
        assert p1.status_code == 200
        assert p1.json()["room"]["status"] == "PAUSED_NEEDS_OWNER_INPUT"
        assert p1.json()["room"]["turn_count"] == 1
        assert len(qi.contexts) == 1  # NOT woken up!

        # Resume -> hits AdapterError before any formal agent reply succeeds -> lands in PAUSED_ERROR,
        # preserving the earlier unconsumed anchor so long_owner_msg is NOT lost!
        start_room(client, headers, rid)
        errored = wait_room(client, headers, rid, status="PAUSED_ERROR", timeout=5)
        assert errored["room"]["turn_count"] == 1  # failed dispatch burned 0 turns!

        # Owner posts message 2 with 1-click "Send & Resume" (resume=True).
        p2 = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["owner"],
            json={"kind": "chat", "content": "第二条补充：请立即落地。", "resume": True},
        )
        assert p2.status_code == 200, p2.text
        wait_room(client, headers, rid, status="RUNNING", predicate=lambda rm, _d: rm["turn_count"] == 2)

        # Verify asker (xiaoqi) got BOTH owner messages in seq ASC order, with ZERO truncation on msg 1!
        final_prompt = qi.prompts[-1]
        assert "【末尾关键暗号-TAIL-OK】" in final_prompt
        assert "第二条补充：请立即落地。" in final_prompt
        assert final_prompt.index("【末尾关键暗号-TAIL-OK】") < final_prompt.index("第二条补充：请立即落地。")
        assert "暂停期间新增的主人消息（共 2 条" in final_prompt


def test_04_stages_immutable_archive_cross_stage_and_self_approval_guard(hub_factory) -> None:
    with hub_factory(name="t08_stages") as (client, _tokens, headers, _settings):
        created = create_room(
            client, headers, title="多阶段续用与防跨阶段误双签", starter="xiaoyu", max_turns=4,
            adapter_xiaoqi="manual", adapter_xiaoyu="manual",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)

        # Stage 1: xiaoyu ready_to_finish -> xiaoqi approved_done -> COMPLETED.
        m1 = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["xiaoyu"],
            json={"kind": "ready_to_finish", "content": "阶段1交付完毕", "refs": ["deliverable_v1.md"]},
        ).json()["message"]
        m2 = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["xiaoqi"],
            json={"kind": "approved_done", "reply_to": m1["msg_id"], "content": "阶段1双签通过"},
        )
        assert m2.status_code == 200 and m2.json()["room"]["status"] == "COMPLETED"
        stage1_approved_id = m2.json()["message"]["msg_id"]
        assert m2.json()["room"]["turn_count"] == 2

        # Open Stage 2 explicitly: Stage 1 immutable archive preserved, cumulative max_turns = 4 + 4 = 8.
        ns = client.post(
            f"/api/rooms/{rid}/new-stage",
            headers=headers["owner"],
            json={"add_turns": 4, "stop_criteria": "阶段2补充优化并双签", "starter": "xiaoyu", "auto_resume": True},
        )
        assert ns.status_code == 200, ns.text
        r2 = ns.json()["room"]
        assert r2["status"] == "RUNNING"
        assert r2["current_stage"] == 2
        assert r2["turn_count"] == 2  # cumulative preserved, separator system msg = 0 turns!
        assert r2["stage_turn_count"] == 0
        assert r2["max_turns"] == 8
        assert len(r2["stages"]) == 2
        assert r2["stages"][0]["ready_msg_id"] == m1["msg_id"]
        assert r2["stages"][0]["approved_msg_id"] == stage1_approved_id

        # Cross-stage approval attempt (approving Stage 1 ready_to_finish during Stage 2) -> 409!
        cross = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["xiaoyu"],
            json={"kind": "approved_done", "reply_to": m1["msg_id"], "content": "试图跨阶段误批"},
        )
        assert cross.status_code == 409 and "cross-stage" in cross.json()["detail"].lower()

        # Stage 2 ready_to_finish by xiaoyu; self-approval by xiaoyu -> 403!
        m3 = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["xiaoyu"],
            json={"kind": "ready_to_finish", "content": "阶段2交付完毕", "refs": ["deliverable_v2.md"]},
        ).json()["message"]
        self_app = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["xiaoyu"],
            json={"kind": "approved_done", "reply_to": m3["msg_id"], "content": "自提自批"},
        )
        assert self_app.status_code == 403

        # Valid Stage 2 approval by xiaoqi -> COMPLETED with both stages archived in report & summary!
        m4 = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["xiaoqi"],
            json={"kind": "approved_done", "reply_to": m3["msg_id"], "content": "阶段2双签通过"},
        )
        assert m4.status_code == 200 and m4.json()["room"]["status"] == "COMPLETED"
        final_data = get_room(client, headers, rid)
        assert final_data["room"]["turn_count"] == 4
        assert len(final_data["latest_report"]["stages"]) == 2
        assert final_data["latest_report"]["stages"][0]["approved_msg_id"] == stage1_approved_id
        assert final_data["latest_report"]["stages"][1]["approved_msg_id"] == m4.json()["message"]["msg_id"]
        summary_text = Path(final_data["latest_report"]["summary_md_path"]).read_text(encoding="utf-8")
        assert "Stage 1" in summary_text and "Stage 2" in summary_text


def test_05_paused_limit_owner_post_and_extend_resume(hub_factory) -> None:
    with hub_factory(name="t08_limit") as (client, _tokens, headers, _settings):
        created = create_room(
            client, headers, title="上限暂停可续用", starter="xiaoyu", max_turns=1,
            adapter_xiaoqi="manual", adapter_xiaoyu="manual",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)

        # Turn 1 hits max_turns=1 -> PAUSED_LIMIT.
        t1 = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["xiaoyu"],
            json={"kind": "proposal", "content": "第一轮提案"},
        )
        assert t1.status_code == 200 and t1.json()["room"]["status"] == "PAUSED_LIMIT"

        # Owner can post while in PAUSED_LIMIT without burning a turn!
        op = client.post(
            f"/api/rooms/{rid}/messages",
            headers=headers["owner"],
            json={"kind": "chat", "content": "批准加轮继续讨论"},
        )
        assert op.status_code == 200
        assert op.json()["room"]["status"] == "PAUSED_LIMIT"
        assert op.json()["room"]["turn_count"] == 1

        # Extend +2 cumulative turns -> resumes RUNNING with turn_count still 1 (never zeroed!).
        ext = client.post(
            f"/api/rooms/{rid}/extend",
            headers=headers["owner"],
            json={"add_turns": 2, "auto_resume": True},
        )
        assert ext.status_code == 200
    assert ext.json()["room"]["status"] == "RUNNING"
    assert ext.json()["room"]["turn_count"] == 1
    assert ext.json()["room"]["max_turns"] == 3


def _prompt_section(prompt: str, marker: str) -> str:
    start = prompt.index(marker)
    end = prompt.find("\n## ", start + len(marker))
    return prompt[start:end if end != -1 else len(prompt)]


def test_t09_legacy_migration_backfills_consumed_anchor_and_highlights_only_post_pause(hub_factory) -> None:
    """§4.1: pre-T-08 style room (owner at 1,4; formal agents at 2,3,5,6) -> migrate -> pause at 6 -> owner seq 7/8."""
    with hub_factory(name="t09_legacy") as (client, _tokens, headers, settings):
        created = create_room(
            client, headers, title="旧库锚点回填测试", starter="xiaoyu", max_turns=6,
            adapter_xiaoqi="manual", adapter_xiaoyu="manual",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)

        def send(role: str, kind: str, content: str) -> None:
            resp = client.post(
                f"/api/rooms/{rid}/messages", headers=headers[role],
                json={"kind": kind, "content": content},
            )
            assert resp.status_code == 200, resp.text

        send("xiaoyu", "proposal", "旧正式回复-2")
        send("xiaoqi", "review", "旧正式回复-3")
        send("owner", "chat", "旧主人消息-4")
        send("xiaoyu", "proposal", "旧正式回复-5")
        send("xiaoqi", "review", "旧正式回复-6")
        msgs_before = get_messages(client, headers, rid)
        assert [m["sender"] for m in msgs_before] == ["owner", "xiaoyu", "xiaoqi", "owner", "xiaoyu", "xiaoqi"]
        assert get_room(client, headers, rid)["room"]["expected_seq"] == 6
        assert get_room(client, headers, rid)["room"]["turn_count"] == 4
        # Simulate the pre-T-09 legacy DB state: anchor columns never backfilled; xiaoyu will be automatic after reopen.
        con = sqlite3.connect(str(settings.db_path))
        try:
            con.execute(
                "UPDATE rooms SET last_consumed_owner_seq=0, paused_at_seq=NULL, adapter_xiaoyu='mock' WHERE id=?",
                (rid,),
            )
            con.commit()
        finally:
            con.close()
        hub_dir = settings.hub_dir

    yu = _ScriptedAdapter([
        AdapterError("simulated outage at pause boundary"),
        DispatchResult(kind="proposal", content="已收到暂停后新增消息", mentions=["xiaoqi"], runtime_backend="scripted"),
    ])
    with open_hub(hub_dir, overrides={("xiaoyu", "mock"): yu}) as (client, _tokens, headers, _settings):
        migrated = get_room(client, headers, rid)["room"]
        assert migrated["last_consumed_owner_seq"] == 6  # backfilled from last formal agent seq
        assert migrated["paused_at_seq"] is None and migrated["turn_count"] == 4
        assert len(get_messages(client, headers, rid)) == 6  # migration touched no messages

        start_room(client, headers, rid)  # RUNNING + next_speaker=xiaoyu triggers simulated failure at seq=6 boundary
        failed = wait_room(
            client, headers, rid, status="PAUSED_ERROR",
            predicate=lambda r, _d: r["paused_at_seq"] == 6 and r["last_consumed_owner_seq"] == 6,
            timeout=6,
        )
        assert failed["room"]["turn_count"] == 4  # failed dispatch burns 0 turns
        failure_msgs = get_messages(client, headers, rid)
        assert not any(m["kind"] == "report" for m in failure_msgs)
        assert failed["latest_report"]["final_status"] == "PAUSED_ERROR"
        assert failed["room"]["expected_seq"] == 6

        # Pause-state owner message with resume=true becomes seq 8 and triggers the scripted success.
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "暂停后新增主人消息-8", "resume": True},
        )
        assert r.status_code == 200, r.text
        done = wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda rm, _d: rm["turn_count"] == 5 and rm["paused_at_seq"] is None and len(yu.contexts) == 2,
            timeout=6,
        )
        final_msgs = get_messages(client, headers, rid)
        assert final_msgs[-1]["sender"] == "xiaoyu" and final_msgs[-1]["seq"] == 8
        assert done["room"]["last_consumed_owner_seq"] == 8  # normal commit advances anchor and clears pause boundary
        prompt = yu.prompts[-1]
        post = _prompt_section(prompt, "## ⏸️ 暂停期间新增的主人消息")
        assert "（共 1 条，seq=7" in post and "暂停后新增主人消息-8" in post
        assert "## 📌 暂停前尚未消费的主人消息" not in prompt
        for old in ("旧主人消息-4", "旧正式回复-2", "旧正式回复-3", "旧正式回复-5", "旧正式回复-6"):
            assert old not in post


def test_t09_dual_bucket_isolation_consecutive_paused_error_and_clear_on_commit(hub_factory) -> None:
    """§4.2/§4.3: pre-pause unconsumed vs post-pause added, long >2400 chars, PAUSED_ERROR preserves boundary, commit clears."""
    yu = _ScriptedAdapter([
        DispatchResult(kind="proposal", content="小雨初始正式回复", mentions=["xiaoqi"], runtime_backend="scripted"),
        AdapterError("temporary network hiccup"),
        DispatchResult(kind="proposal", content="小雨恢复后正式回复", mentions=["xiaoqi"], runtime_backend="scripted"),
    ])
    with hub_factory(name="t09_dual", overrides={("xiaoyu", "mock"): yu}) as (client, _tokens, headers, _settings):
        created = create_room(
            client, headers, title="双桶隔离测试", starter="xiaoyu", max_turns=6,
            adapter_xiaoqi="manual", adapter_xiaoyu="mock",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda r, _d: r["turn_count"] == 1 and r["next_speaker"] == "xiaoqi" and len(yu.contexts) == 1,
        )
        room = get_room(client, headers, rid)["room"]
        assert room["paused_at_seq"] is None and room["last_consumed_owner_seq"] == 2 and room["expected_seq"] == 2

        # Owner speaks while RUNNING (seq 3), NOT yet consumed by an agent.
        pre_pause = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "暂停前主人未消费消息-3", "expected_seq": room["expected_seq"]},
        )
        assert pre_pause.status_code == 200, pre_pause.text
        assert pre_pause.json()["room"]["paused_at_seq"] is None
        assert pre_pause.json()["room"]["last_consumed_owner_seq"] == 2

        # Pause at expected_seq=3: boundary pinned to 3 (no synthetic report message is inserted).
        paused = client.post(f"/api/rooms/{rid}/pause", headers=headers["owner"], json={})
        assert paused.status_code == 200, paused.text
        pr = paused.json()["room"]
        assert pr["status"] == "PAUSED_BY_OWNER" and pr["paused_at_seq"] == 3
        assert pr["last_consumed_owner_seq"] == 2 and pr["expected_seq"] == 3

        long_post = "暂停后新增第一条：" + ("B" * 2400) + "【POST-TAIL-OK】"
        first_post = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": long_post, "resume": True, "next_speaker": "xiaoyu",
                  "expected_seq": pr["expected_seq"]},
        )
        assert first_post.status_code == 200, first_post.text
        failed = wait_room(
            client, headers, rid, status="PAUSED_ERROR",
            predicate=lambda r, _d: r["paused_at_seq"] == 3 and r["last_consumed_owner_seq"] == 2 and len(yu.contexts) == 2,
            timeout=6,
        )
        assert failed["room"]["paused_at_seq"] == 3  # preserved across PAUSED_ERROR, never moved to seq 5/6
        assert failed["room"]["turn_count"] == 1  # failed dispatch burns 0 turns

        second_post = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "暂停后新增第二条-OK", "resume": True,
                  "expected_seq": failed["room"]["expected_seq"]},
        )
        assert second_post.status_code == 200, second_post.text
        done = wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda r, _d: r["turn_count"] == 2 and r["paused_at_seq"] is None and len(yu.contexts) == 3,
            timeout=6,
        )
        prompt = yu.prompts[-1]
        post = _prompt_section(prompt, "## ⏸️ 暂停期间新增的主人消息")
        pre = _prompt_section(prompt, "## 📌 暂停前尚未消费的主人消息")
        # seq=4 is the long first post-pause message, seq=5 is the second; seq=3 is pre-pause unconsumed.
        assert "seq=4..5" in post and "seq=3" in pre
        assert long_post in post and "【POST-TAIL-OK】" in post
        assert "暂停后新增第二条-OK" in post
        assert post.index("【POST-TAIL-OK】") < post.index("暂停后新增第二条-OK")
        assert "暂停前主人未消费消息-3" in pre and "seq=3" in pre
        assert "暂停前主人未消费消息-3" not in post
        assert long_post not in pre and "暂停后新增第二条-OK" not in pre
        assert "seq=1" not in post and "seq=1" not in pre  # owner initial task never leaked into either bucket
        assert prompt.index("## ⏸️ 暂停期间新增的主人消息") < prompt.index("## 📌 暂停前尚未消费的主人消息")
        # Normal formal agent commit clears pause boundary and advances consumed anchor to latest seq (6).
        final_msgs = get_messages(client, headers, rid)
        assert final_msgs[-1]["sender"] == "xiaoyu" and final_msgs[-1]["seq"] == 6
        assert done["room"]["paused_at_seq"] is None and done["room"]["last_consumed_owner_seq"] == 6


def test_t09_migration_normalizes_legacy_zero_paused_at_seq_and_null_fallback(hub_factory) -> None:
    """Zero boundary from old pause anchoring is recovered; paused-post with NULL boundary uses expected_seq."""
    with hub_factory(name="t09_zero") as (client, _tokens, headers, settings):
        # Room A: old corrupt paused_at_seq=0 + last_consumed=0, with formal agent at seq=2.
        a = create_room(client, headers, title="零暂停边界归一化", starter="xiaoyu", max_turns=6,
                        adapter_xiaoqi="manual", adapter_xiaoyu="manual")
        rid_a = a["room"]["id"]
        start_room(client, headers, rid_a)
        assert client.post(f"/api/rooms/{rid_a}/messages", headers=headers["xiaoyu"],
                           json={"kind": "proposal", "content": "A正式回复2"}).status_code == 200
        assert client.post(f"/api/rooms/{rid_a}/messages", headers=headers["owner"],
                           json={"kind": "chat", "content": "A主人3"}).status_code == 200

        # Room B: no formal agent messages; old paused_at_seq=0; expected_seq=1.
        b = create_room(client, headers, title="无正式回复零边界", starter="xiaoyu", max_turns=6,
                        adapter_xiaoqi="manual", adapter_xiaoyu="manual")
        rid_b = b["room"]["id"]

        # Room C: PAUSED but paused_at_seq IS NULL; next owner post while paused must pin expected_seq.
        c = create_room(client, headers, title="暂停NULL兜底", starter="xiaoyu", max_turns=6,
                        adapter_xiaoqi="manual", adapter_xiaoyu="manual")
        rid_c = c["room"]["id"]
        start_room(client, headers, rid_c)
        assert client.post(f"/api/rooms/{rid_c}/messages", headers=headers["xiaoyu"],
                           json={"kind": "proposal", "content": "C正式回复2"}).status_code == 200
        assert client.post(f"/api/rooms/{rid_c}/messages", headers=headers["owner"],
                           json={"kind": "chat", "content": "C主人3"}).status_code == 200

        con = sqlite3.connect(str(settings.db_path))
        try:
            con.execute("UPDATE rooms SET status='PAUSED_BY_OWNER', last_consumed_owner_seq=0, paused_at_seq=0 WHERE id=?", (rid_a,))
            con.execute("UPDATE rooms SET status='PAUSED_ERROR', last_consumed_owner_seq=0, paused_at_seq=0 WHERE id=?", (rid_b,))
            con.execute("UPDATE rooms SET status='PAUSED_BY_OWNER', paused_at_seq=NULL, last_consumed_owner_seq=2 WHERE id=?", (rid_c,))
            con.commit()
        finally:
            con.close()
        hub_dir = settings.hub_dir

    with open_hub(hub_dir) as (client, _tokens, headers, settings):
        ra = get_room(client, headers, rid_a)["room"]
        assert ra["last_consumed_owner_seq"] == 2  # backfilled by SSOT (xiaoyu seq=2)
        assert ra["paused_at_seq"] == 2  # 0 recovered to last consumed boundary
        assert ra["turn_count"] == 1 and len(get_messages(client, headers, rid_a)) == 3
        rb = get_room(client, headers, rid_b)["room"]
        assert rb["last_consumed_owner_seq"] == 0  # no formal agent -> keep 0
        assert rb["paused_at_seq"] == 1  # fallback max(1, expected_seq=1)
        assert rb["turn_count"] == 0 and len(get_messages(client, headers, rid_b)) == 1

        # Room C is still paused with NULL boundary; first paused owner post pins expected_seq (3), not consumed (2).
        rc_before = get_room(client, headers, rid_c)["room"]
        assert rc_before["paused_at_seq"] is None and rc_before["expected_seq"] == 3
        pc = client.post(f"/api/rooms/{rid_c}/messages", headers=headers["owner"],
                         json={"kind": "chat", "content": "C暂停态新消息4"})
        assert pc.status_code == 200, pc.text
        rc = pc.json()["room"]
        assert rc["status"] == "PAUSED_BY_OWNER" and rc["paused_at_seq"] == 3
        assert rc["last_consumed_owner_seq"] == 2 and rc["turn_count"] == 1

        # Re-open once more: migration is idempotent and preserves all values/counts.
        hub_dir2 = settings.hub_dir
    with open_hub(hub_dir2) as (client, _tokens, headers, settings2):
        assert get_room(client, headers, rid_a)["room"]["last_consumed_owner_seq"] == 2
        assert get_room(client, headers, rid_a)["room"]["paused_at_seq"] == 2
        assert get_room(client, headers, rid_b)["room"]["paused_at_seq"] == 1
        assert get_room(client, headers, rid_c)["room"]["paused_at_seq"] == 3
        assert len(get_messages(client, headers, rid_a)) == 3
        assert len(get_messages(client, headers, rid_b)) == 1
        assert len(get_messages(client, headers, rid_c)) == 4
