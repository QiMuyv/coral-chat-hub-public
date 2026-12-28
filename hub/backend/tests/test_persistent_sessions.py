"""T-20261226-10 Stage B: Hub persistent lifecycle, dual-tier context, audit + DSH self-heal."""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.adapters import AdapterError, AdapterTimeout, BaseAdapter, DispatchContext, DispatchResult, HeadlessCliAdapter
from backend.config import Settings
from backend.context_cache import ContextCache
from backend.main import create_app

from conftest import create_room, get_messages, get_room, open_hub, start_room, wait_for, wait_room


class BlockingStep:
    pass


BLOCK = BlockingStep()


class PersistentFakeAdapter(BaseAdapter):
    """Deterministic Hub-test double that emits the frozen persistent contract."""

    def __init__(self, name: str, agent: str, steps: list[Any] | None = None, *, runtime_backend: str = "fake-persistent"):
        self.name = name
        self.agent = agent
        self.steps = list(steps or [])
        self.ctxs: list[DispatchContext] = []
        self.closed: list[tuple[str, str]] = []
        self.close_fail = False
        self.started = 0
        self.blocked = False
        self.cancelled = 0
        self.runtime_backend = runtime_backend

    @staticmethod
    def _mode(ctx: DispatchContext) -> str:
        if ctx.trigger_session_id and isinstance(ctx.last_delivered_seq, int) and ctx.last_delivered_seq >= 0:
            return "incremental"
        if ctx.context_cache_index_path is not None:
            return "bootstrap_indexed"
        return "full_legacy"

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.ctxs.append(ctx)
        self.started += 1
        step = self.steps.pop(0) if self.steps else None
        if step is None:
            raise AdapterError("no more scripted persistent steps")
        if step is BLOCK:
            self.blocked = True
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
            raise AdapterError("blocking step unexpectedly returned")
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            step = step(ctx)
            if inspect.isawaitable(step):
                step = await step
        if isinstance(step, BaseException):
            raise step
        assert isinstance(step, DispatchResult)
        if not step.context_mode:
            mode = self._mode(ctx)
            step.context_mode = mode
            step.prompt_chars = 120 if mode == "incremental" else (600 if mode == "bootstrap_indexed" else 900)
            step.window_size = 3
            step.cache_latest_seq = int(ctx.context_cache_latest_seq or 0)
        return step

    async def cancel(self, dispatch_id: str) -> None:
        self.cancelled += 1

    async def close_session(self, session_id: str, *, reason: str = "") -> bool:
        self.closed.append((session_id, reason))
        if self.close_fail:
            raise RuntimeError(f"close failed for {session_id}")
        return True


def make_step(
    agent: str,
    session_id: str,
    content: str,
    *,
    kind: str = "chat",
    mentions: list[str] | None = None,
    refs: list[str] | None = None,
    reply_latest_ready: bool = False,
    restarted: bool = False,
    stage: int | None = None,
    resolved_model: str | None = None,
    backend_note: str | None = None,
    prompt_chars: int | None = None,
    context_mode: str | None = None,
    model: str = "flash",
    runtime_backend: str | None = None,
):
    def _build(ctx: DispatchContext) -> DispatchResult:
        if mentions is not None:
            use_mentions = list(mentions)
        else:
            use_mentions = ["xiaoyu"] if agent == "xiaoqi" else ["xiaoqi"]
        reply_to = None
        if reply_latest_ready or kind == "approved_done":
            ready = [
                m for m in ctx.messages
                if m.get("kind") == "ready_to_finish" and int(m.get("stage") or 1) == int(ctx.current_stage or 1)
            ]
            assert ready, "approved_done step requires a ready_to_finish in current stage"
            reply_to = ready[-1]["msg_id"]
            if kind == "approved_done":
                use_mentions = ["owner"]
        stage_no = int(stage or ctx.current_stage or 1)
        if agent == "xiaoqi":
            actual_model = resolved_model if resolved_model is not None else "gemini-4-hydrogen-tiered-high"
            meta = {
                "mode": "persistent", "stage": stage_no, "model": model,
                "resolved_model": actual_model, "archived": False, "invalidated": False,
            }
            backend = backend_note if backend_note is not None else f"host_model={actual_model}"
            runtime = runtime_backend or f"antigravity_q1:{model}"
        else:
            actual_model = resolved_model if resolved_model is not None else ""
            meta = {"mode": "persistent", "stage": stage_no, "invalidated": False, "archived": False}
            backend = backend_note if backend_note is not None else "control_parsed=True; permission-mode=read-only"
            runtime = runtime_backend or "dsh-headless-cli"
        return DispatchResult(
            kind=kind, content=content, mentions=use_mentions, reply_to=reply_to, refs=list(refs or []),
            session_id=session_id, runtime_backend=runtime, backend_note=backend,
            session_meta=meta, session_restarted=bool(restarted),
            prompt_chars=prompt_chars if prompt_chars is not None else 0,
            context_mode=context_mode or "",
            window_size=0, cache_latest_seq=0, resolved_model=actual_model,
        )

    return _build


def _room_db_row(settings: Settings, rid: str) -> dict:
    con = sqlite3.connect(str(settings.db_path), timeout=5)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute("SELECT * FROM rooms WHERE id=?", (rid,)).fetchone()
        assert row is not None
        return dict(row)
    finally:
        con.close()


def _state(settings: Settings, rid: str) -> dict:
    return json.loads(_room_db_row(settings, rid)["adapter_state_json"] or "{}")


def _audits(settings: Settings, rid: str, event_type: str | None = None) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path), timeout=5)
    con.row_factory = sqlite3.Row
    try:
        if event_type:
            rows = con.execute(
                "SELECT * FROM audit_events WHERE room_id=? AND event_type=? ORDER BY id ASC", (rid, event_type)
            ).fetchall()
        else:
            rows = con.execute("SELECT * FROM audit_events WHERE room_id=? ORDER BY id ASC", (rid,)).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload_json"] or "{}")} for r in rows]
    finally:
        con.close()


def _seed_state(settings: Settings, rid: str, state: Any) -> None:
    con = sqlite3.connect(str(settings.db_path), timeout=5)
    try:
        raw = state if isinstance(state, str) else json.dumps(state, ensure_ascii=False)
        con.execute("UPDATE rooms SET adapter_state_json=? WHERE id=?", (raw, rid))
        con.commit()
    finally:
        con.close()


def test_old_room_upgrade_bootstrap_to_incremental_cursors_and_audit(tmp_path):
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [
        make_step("xiaoqi", "persist-conv-new-0001", "小七第一轮正式回复"),
        make_step("xiaoqi", "persist-conv-new-0001", "小七第二轮增量回复"),
    ])
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [
        make_step("xiaoyu", "dsh-session-new-0001", "小雨第一轮正式回复"),
        make_step("xiaoyu", "dsh-session-new-0001", "小雨第二轮增量回复"),
    ])
    root = tmp_path / "oldroom"
    with open_hub(root, overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="老房原地升级两级上下文", room_type="chat", max_turns=0, burst_limit=1,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="老房间无缝升级，请简短回复",
        )
        rid = created["room"]["id"]
        old_state = {
            "xiaoqi": "old-archived-conv-legacy-0001",
            "xiaoyu": "old-dsh-session-legacy-0001",
            "legacy_key": {"keep": True},
        }
        _seed_state(settings, rid, old_state)

        start_room(client, headers, rid)
        data = wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda r, _d: r["turn_count"] == 1 and r["waiting_for_owner"] and len(dsh.ctxs) == 1,
        )
        assert data["room"]["turn_count"] == 1
        ctx_d1 = dsh.ctxs[0]
        assert ctx_d1.trigger_session_id is None and ctx_d1.last_delivered_seq is None
        assert ctx_d1.session_lifecycle_managed is True
        assert ctx_d1.context_cache_index_path and Path(ctx_d1.context_cache_index_path).is_file()
        assert ctx_d1.context_cache_latest_seq == 1 and ctx_d1.current_stage == 1
        assert ctx_d1.session_meta == {}  # legacy xiaoyu raw id without persistent metadata is skipped

        st = _state(settings, rid)
        assert st["xiaoyu"] == "dsh-session-new-0001" and st["legacy_key"] == {"keep": True}
        assert st["last_delivered_seq"]["xiaoyu"] == 2
        assert st["session_meta"]["xiaoyu"]["mode"] == "persistent" and st["session_meta"]["xiaoyu"]["stage"] == 1
        assert st["session_meta"]["xiaoyu"]["archived"] is False and st["session_meta"]["xiaoyu"]["invalidated"] is False
        assert st["xiaoqi"] == "old-archived-conv-legacy-0001"  # other agent untouched by merge
        comp = _audits(settings, rid, "dispatch_completed")
        assert len(comp) == 1
        p0 = comp[0]["payload"]
        assert p0["context_mode"] == "bootstrap_indexed" and p0["prompt_chars"] == 600
        # Legacy raw session ids are replaced by the first persistent session -> restarted observability flag.
        assert p0["cache_latest_seq"] == 1 and p0["window_size"] == 3 and p0["session_restarted"] is True
        assert {"dispatch_id", "runtime_backend", "context_mode", "prompt_chars", "window_size", "cache_latest_seq", "resolved_model", "session_restarted", "backend_note"} <= set(p0)
        assert "dsh-session-new-0001" not in json.dumps(p0) and "old-dsh-session-legacy-0001" not in json.dumps(p0)

        # Owner explicitly addresses xiaoqi -> old legacy conv id skipped, bootstrap first, no archive while RUNNING.
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "小七前辈第一轮请回答", "mentions": ["xiaoqi"]},
        )
        assert r.status_code == 200, r.text
        wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda rm, _d: rm["turn_count"] == 2 and rm["waiting_for_owner"] and len(q1.ctxs) == 1,
        )
        ctx_q1 = q1.ctxs[0]
        assert ctx_q1.trigger_session_id is None and ctx_q1.last_delivered_seq is None
        assert ctx_q1.context_cache_index_path and ctx_q1.context_cache_latest_seq == 3
        assert ctx_q1.session_meta == {}
        st = _state(settings, rid)
        assert st["xiaoqi"] == "persist-conv-new-0001" and st["last_delivered_seq"]["xiaoqi"] == 4
        assert st["last_delivered_seq"]["xiaoyu"] == 2  # per-agent cursor is decoupled
        assert st["session_meta"]["xiaoqi"]["mode"] == "persistent" and st["session_meta"]["xiaoqi"]["archived"] is False
        assert st["legacy_key"] == {"keep": True}
        assert q1.closed == [] and dsh.closed == []  # persistent sessions stay alive while RUNNING
        comp_q1 = [a for a in _audits(settings, rid, "dispatch_completed") if a["payload"]["runtime_backend"].startswith("antigravity_q1")][0]
        assert comp_q1["payload"]["context_mode"] == "bootstrap_indexed"
        assert comp_q1["payload"]["resolved_model"] == "gemini-4-hydrogen-tiered-high"
        assert "host_model=gemini-4-hydrogen-tiered-high" in comp_q1["payload"]["backend_note"]

        # Second xiaoyu wave: incremental from last_delivered_seq=2 with cache at seq=5.
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "小雨第二轮继续", "mentions": ["xiaoyu"]},
        )
        assert r.status_code == 200, r.text
        wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda rm, _d: rm["turn_count"] == 3 and rm["waiting_for_owner"] and len(dsh.ctxs) == 2,
        )
        ctx_d2 = dsh.ctxs[1]
        assert ctx_d2.trigger_session_id == "dsh-session-new-0001" and ctx_d2.last_delivered_seq == 2
        assert ctx_d2.context_cache_index_path and ctx_d2.context_cache_latest_seq == 5
        assert ctx_d2.session_meta.get("mode") == "persistent" and ctx_d2.session_meta.get("stage") == 1
        st = _state(settings, rid)
        assert st["last_delivered_seq"] == {"xiaoyu": 6, "xiaoqi": 4}
        comp = _audits(settings, rid, "dispatch_completed")
        p_inc = [a["payload"] for a in comp if a["payload"]["context_mode"] == "incremental"][-1]
        assert p_inc["prompt_chars"] == 120 and p_inc["cache_latest_seq"] == 5 and p_inc["session_restarted"] is False
        assert p_inc["prompt_chars"] < p0["prompt_chars"]

        # Second xiaoqi wave: incremental from cursor=4, cache at seq=7.
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "小七前辈第二轮继续", "mentions": ["xiaoqi"]},
        )
        assert r.status_code == 200, r.text
        wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda rm, _d: rm["turn_count"] == 4 and rm["waiting_for_owner"] and len(q1.ctxs) == 2,
        )
        ctx_q2 = q1.ctxs[1]
        assert ctx_q2.trigger_session_id == "persist-conv-new-0001" and ctx_q2.last_delivered_seq == 4
        assert ctx_q2.context_cache_latest_seq == 7 and ctx_q2.context_cache_index_path
        st = _state(settings, rid)
        assert st["last_delivered_seq"] == {"xiaoyu": 6, "xiaoqi": 8}
        q1_inc = [a["payload"] for a in _audits(settings, rid, "dispatch_completed") if a["payload"]["runtime_backend"].startswith("antigravity_q1")][-1]
        assert q1_inc["context_mode"] == "incremental" and q1_inc["prompt_chars"] == 120
        assert q1_inc["cache_latest_seq"] == 7 and q1_inc["resolved_model"] == "gemini-4-hydrogen-tiered-high"
        assert q1_inc["window_size"] == 3 and q1_inc["session_restarted"] is False

        # Cache reflects committed seq=8 and contains zero session ids / internal state material.
        cache_dir = settings.context_cache_dir / rid
        meta = json.loads((cache_dir / "meta.json").read_text(encoding="utf-8"))
        assert meta["latest_seq"] == 8 and meta["message_count"] == 8
        assert sorted(p.name for p in (cache_dir / "chunks").iterdir()) == ["seq_0001_0008.md"]
        index_text = (cache_dir / "index.md").read_text(encoding="utf-8")
        assert "| 8 |" in index_text and "chunks/seq_0001_0008.md#L" in index_text
        for p in cache_dir.rglob("*"):
            if p.is_file():
                body = p.read_text(encoding="utf-8")
                for secret in (
                    "old-archived-conv-legacy-0001", "old-dsh-session-legacy-0001",
                    "dsh-session-new-0001", "persist-conv-new-0001",
                ):
                    assert secret not in body, (p, secret)
                assert "adapter_state_json" not in body and "csrf" not in body.lower()


def test_failure_timeout_and_cancelled_dispatch_never_advance_cursor_or_archive(tmp_path):
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [
        make_step("xiaoyu", "dsh-cursor-0001", "首轮成功"),
        AdapterError("simulated transient upstream failure"),
        make_step("xiaoyu", "dsh-cursor-0001", "失败后重试成功"),
        BLOCK,
        make_step("xiaoyu", "dsh-cursor-0001", "暂停取消后恢复成功"),
        AdapterTimeout("simulated adapter timeout"),
        make_step("xiaoyu", "dsh-cursor-0001", "超时后恢复成功"),
    ])
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [])
    with open_hub(tmp_path / "cursor", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="游标失败不推进", room_type="chat", max_turns=0, burst_limit=1,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="游标与失败路径测试",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 1 and r["waiting_for_owner"] and len(dsh.ctxs) == 1)
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 2

        def owner_chat(content: str, *, resume: bool = False):
            payload = {"kind": "chat", "content": content, "mentions": ["xiaoyu"]}
            if resume:
                payload["resume"] = True
            return client.post(f"/api/rooms/{rid}/messages", headers=headers["owner"], json=payload)

        # 1) AdapterError -> PAUSED_ERROR, cursor stays 2, session meta untouched.
        assert owner_chat("第一次失败尝试").status_code == 200
        wait_room(client, headers, rid, status="PAUSED_ERROR",
                  predicate=lambda r, _d: r["turn_count"] == 1 and len(dsh.ctxs) == 2)
        st = _state(settings, rid)
        assert st["last_delivered_seq"]["xiaoyu"] == 2 and st["xiaoyu"] == "dsh-cursor-0001"
        assert st["session_meta"]["xiaoyu"]["archived"] is False and st["session_meta"]["xiaoyu"]["invalidated"] is False
        assert dsh.closed == []
        assert len([a for a in _audits(settings, rid, "dispatch_completed")]) == 1
        failed_ctx = dsh.ctxs[1]
        assert failed_ctx.trigger_session_id == "dsh-cursor-0001" and failed_ctx.last_delivered_seq == 2

        # 2) Retry while paused: still starts incremental at old cursor 2 (no lost owner message), commit -> 5.
        assert owner_chat("失败后继续", resume=True).status_code == 200
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 2 and r["waiting_for_owner"] and len(dsh.ctxs) == 3)
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 5
        retry_ctx = dsh.ctxs[2]
        assert retry_ctx.trigger_session_id == "dsh-cursor-0001" and retry_ctx.last_delivered_seq == 2
        assert any(m["content"] == "第一次失败尝试" for m in retry_ctx.messages)
        retry_payload = [a["payload"] for a in _audits(settings, rid, "dispatch_completed")][-1]
        assert retry_payload["context_mode"] == "incremental"

        # 3) In-flight blocking dispatch cancelled by /pause: cursor stays 6 and session not archived.
        assert owner_chat("阻塞消息被取消").status_code == 200
        wait_for(lambda: dsh.blocked, timeout=6, message="blocking adapter did not start")
        paused = client.post(f"/api/rooms/{rid}/pause", headers=headers["owner"], json={"reason": "cancel cursor test"})
        assert paused.status_code == 200, paused.text
        wait_room(client, headers, rid, status="PAUSED_BY_OWNER",
                  predicate=lambda r, _d: r["turn_count"] == 2 and r["waiting_for_owner"] is False)
        assert dsh.cancelled >= 1
        st = _state(settings, rid)
        assert st["last_delivered_seq"]["xiaoyu"] == 5 and st["xiaoyu"] == "dsh-cursor-0001"
        assert st["session_meta"]["xiaoyu"]["archived"] is False and st["session_meta"]["xiaoyu"]["invalidated"] is False
        assert dsh.closed == []
        assert len([a for a in _audits(settings, rid, "dispatch_completed")]) == 2

        # 4) Resume after cancel: cursor still 6; cancelled owner message is still in context messages.
        assert owner_chat("取消后恢复", resume=True).status_code == 200
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 3 and r["waiting_for_owner"] and len(dsh.ctxs) == 5)
        cancel_retry_ctx = dsh.ctxs[-1]
        assert cancel_retry_ctx.trigger_session_id == "dsh-cursor-0001" and cancel_retry_ctx.last_delivered_seq == 5
        assert any(m["content"] == "阻塞消息被取消" for m in cancel_retry_ctx.messages)
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 8

        # 5) AdapterTimeout: same no-advance guarantee (cursor stays 10).
        assert owner_chat("超时尝试").status_code == 200
        wait_room(client, headers, rid, status="PAUSED_ERROR",
                  predicate=lambda r, _d: r["turn_count"] == 3 and len(dsh.ctxs) == 6)
        st = _state(settings, rid)
        assert st["last_delivered_seq"]["xiaoyu"] == 8 and st["xiaoyu"] == "dsh-cursor-0001"
        assert st["session_meta"]["xiaoyu"]["archived"] is False
        assert dsh.closed == []

        # 6) Final resume succeeds and advances to committed seq only.
        assert owner_chat("超时后恢复", resume=True).status_code == 200
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 4 and r["waiting_for_owner"] and len(dsh.ctxs) == 7)
        assert dsh.ctxs[-1].last_delivered_seq == 8
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 11
        assert dsh.closed == []


def test_pause_and_stop_keep_sessions_alive(tmp_path):
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [])
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [
        make_step("xiaoyu", "dsh-paused-0001", "暂停前回复"),
        make_step("xiaoyu", "dsh-paused-0001", "暂停恢复回复"),
    ])
    with open_hub(tmp_path / "pausestop", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="暂停停止不归档", room_type="chat", max_turns=0, burst_limit=1,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="暂停停止生命周期",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 1 and r["waiting_for_owner"] and len(dsh.ctxs) == 1)
        assert _state(settings, rid)["session_meta"]["xiaoyu"]["archived"] is False
        assert dsh.closed == [] and q1.closed == []

        paused = client.post(f"/api/rooms/{rid}/pause", headers=headers["owner"], json={})
        assert paused.status_code == 200, paused.text
        assert paused.json()["room"]["status"] == "PAUSED_BY_OWNER"
        assert get_room(client, headers, rid)["latest_report"]["final_status"] == "PAUSED_BY_OWNER"
        assert not any(m["kind"] == "report" for m in get_messages(client, headers, rid))
        st = _state(settings, rid)
        assert st["last_delivered_seq"]["xiaoyu"] == 2 and st["session_meta"]["xiaoyu"]["archived"] is False
        assert st["session_meta"]["xiaoyu"]["invalidated"] is False
        assert dsh.closed == [] and q1.closed == []

        # Resume from pause: same persistent session is reused, not restarted.
        started = start_room(client, headers, rid, starter="xiaoyu")
        assert started["room"]["status"] == "RUNNING"
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 2 and r["waiting_for_owner"] and len(dsh.ctxs) == 2)
        assert dsh.ctxs[1].trigger_session_id == "dsh-paused-0001" and dsh.ctxs[1].last_delivered_seq == 2
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 3
        assert dsh.closed == [] and q1.closed == []

        stopped = client.post(f"/api/rooms/{rid}/stop", headers=headers["owner"], json={"reason": "stop test"})
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["room"]["status"] == "PAUSED_BY_OWNER"
        st = _state(settings, rid)
        assert st["session_meta"]["xiaoyu"]["archived"] is False and st["session_meta"]["xiaoyu"]["invalidated"] is False
        assert dsh.closed == [] and q1.closed == []


def test_completed_retains_sessions_and_delete_close_failure_is_best_effort(tmp_path):
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [
        make_step("xiaoqi", "persist-closefail-1", "复核意见", kind="review"),
        make_step("xiaoqi", "persist-closefail-1", "双签通过", kind="approved_done", reply_latest_ready=True),
    ])
    q1.close_fail = True
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [
        make_step("xiaoyu", "dsh-closefail-1", "方案", kind="proposal"),
        make_step("xiaoyu", "dsh-closefail-1", "申请双签", kind="ready_to_finish", refs=["evidence/fake.md"]),
    ])
    dsh.close_fail = True
    with open_hub(tmp_path / "closefail", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="结案保留会话与删房归档失败不阻断", max_turns=6,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="验证结案保留会话、删房归档失败仍可删除",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        done = wait_room(client, headers, rid, status="COMPLETED",
                         predicate=lambda r, _d: r["turn_count"] == 4 and len(q1.ctxs) == 2 and len(dsh.ctxs) == 2)
        assert done["room"]["status"] == "COMPLETED"
        assert done["latest_report"] and done["latest_report"]["final_status"] == "COMPLETED"
        assert [m["kind"] for m in get_messages(client, headers, rid)][-1] == "approved_done"
        assert not any(m["kind"] == "report" for m in get_messages(client, headers, rid))
        # Room-scoped lifecycle: COMPLETED never closes/archives/invalidates persistent sessions.
        assert q1.closed == [] and dsh.closed == []
        assert _audits(settings, rid, "session_closed") == []
        st = _state(settings, rid)
        for agent in ("xiaoqi", "xiaoyu"):
            assert st["session_meta"][agent]["mode"] == "persistent"
            assert st["session_meta"][agent]["archived"] is False
            assert st["session_meta"][agent]["invalidated"] is False
        # new-stage without resume keeps the same bindings valid and never closes.
        assert client.post(
            f"/api/rooms/{rid}/new-stage", headers=headers["owner"],
            json={"auto_resume": False, "starter": "xiaoyu"},
        ).status_code == 200
        st_after_stage = _state(settings, rid)
        assert st_after_stage["xiaoqi"] == "persist-closefail-1"
        assert st_after_stage["xiaoyu"] == "dsh-closefail-1"
        assert st_after_stage["session_meta"]["xiaoqi"]["archived"] is False
        assert st_after_stage["session_meta"]["xiaoyu"]["archived"] is False
        assert q1.closed == [] and dsh.closed == []
        # DELETE: close_session failure is best-effort and never blocks deletion;
        # each adapter is called once with reason='room_deleted' and no audit is written on failure.
        deleted = client.delete(
            f"/api/rooms/{rid}", headers=headers["owner"],
            params={"delete_workspace": "false", "delete_summary": "false"},
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True
        assert q1.closed == [("persist-closefail-1", "room_deleted")]
        assert dsh.closed == [("dsh-closefail-1", "room_deleted")]
        assert _audits(settings, rid, "session_closed") == []


def test_completed_retains_sessions_and_new_stage_reuses_them_incrementally(tmp_path):
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [
        make_step("xiaoqi", "persist-task-1", "小七复核意见", kind="review"),
        make_step("xiaoqi", "persist-task-1", "小七双签通过", kind="approved_done", reply_latest_ready=True),
        make_step("xiaoqi", "persist-task-1", "二阶段小七双签通过", kind="approved_done", reply_latest_ready=True, stage=2),
    ])
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [
        make_step("xiaoyu", "dsh-task-1", "小雨方案", kind="proposal"),
        make_step("xiaoyu", "dsh-task-1", "小雨申请双签", kind="ready_to_finish", refs=["evidence/fake.md"]),
        make_step("xiaoyu", "dsh-task-1", "二阶段小雨申请双签", kind="ready_to_finish", refs=["evidence/fake2.md"], stage=2),
    ])
    with open_hub(tmp_path / "lifecycle", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="结案保留会话与新阶段复用", max_turns=6, task_mode="discuss", starter="xiaoyu",
            adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="完成第一阶段双签，再开启第二阶段并复用持久会话",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        done = wait_room(client, headers, rid, status="COMPLETED",
                         predicate=lambda r, _d: r["turn_count"] == 4 and len(q1.ctxs) == 2 and len(dsh.ctxs) == 2)
        assert done["room"]["last_agent_sender"] == "xiaoqi"
        # COMPLETED retains both sessions; no close/archive/invalidation.
        assert q1.closed == [] and dsh.closed == []
        assert _audits(settings, rid, "session_closed") == []
        st = _state(settings, rid)
        for agent in ("xiaoqi", "xiaoyu"):
            assert st["session_meta"][agent]["archived"] is False
            assert st["session_meta"][agent]["invalidated"] is False
            assert st["session_meta"][agent]["stage"] == 1
        assert st["last_delivered_seq"] == {"xiaoyu": 4, "xiaoqi": 5}

        # New stage reuses the same persistent sessions with incremental delta delivery.
        resp = client.post(
            f"/api/rooms/{rid}/new-stage", headers=headers["owner"],
            json={"add_turns": 6, "starter": "xiaoyu", "auto_resume": True, "stop_criteria": "完成第二阶段双签"},
        )
        assert resp.status_code == 200, resp.text
        done2 = wait_room(client, headers, rid, status="COMPLETED",
                          predicate=lambda r, _d: r["turn_count"] == 6 and len(q1.ctxs) == 3 and len(dsh.ctxs) == 3)
        assert _room_db_row(settings, rid)["current_stage"] == 2
        ctx_d_stage2, ctx_q_stage2 = dsh.ctxs[2], q1.ctxs[2]
        assert ctx_d_stage2.current_stage == 2 and ctx_q_stage2.current_stage == 2
        assert ctx_d_stage2.trigger_session_id == "dsh-task-1"
        assert ctx_q_stage2.trigger_session_id == "persist-task-1"
        assert ctx_d_stage2.last_delivered_seq == 4 and ctx_q_stage2.last_delivered_seq == 5
        assert ctx_d_stage2.context_cache_latest_seq == 6 and ctx_q_stage2.context_cache_latest_seq == 7
        payloads = [a["payload"] for a in _audits(settings, rid, "dispatch_completed")]
        assert payloads[-2]["context_mode"] == "incremental" and payloads[-1]["context_mode"] == "incremental"
        assert payloads[-2]["session_restarted"] is False and payloads[-1]["session_restarted"] is False
        st2 = _state(settings, rid)
        assert st2["xiaoyu"] == "dsh-task-1" and st2["xiaoqi"] == "persist-task-1"
        for agent in ("xiaoqi", "xiaoyu"):
            assert st2["session_meta"][agent]["stage"] == 2
            assert st2["session_meta"][agent]["archived"] is False
            assert st2["session_meta"][agent]["invalidated"] is False
        assert st2["last_delivered_seq"] == {"xiaoyu": 7, "xiaoqi": 8}
        assert q1.closed == [] and dsh.closed == []
        assert _audits(settings, rid, "session_closed") == []
        # Cache updated through stage-2 approval (seq 8); no synthetic report message and no session tokens leaked.
        cache_dir = settings.context_cache_dir / rid
        meta = json.loads((cache_dir / "meta.json").read_text(encoding="utf-8"))
        assert meta["latest_seq"] == 8 and meta["message_count"] == 8
        for p in cache_dir.rglob("*"):
            if p.is_file():
                body = p.read_text(encoding="utf-8")
                for secret in ("dsh-task-1", "persist-task-1"):
                    assert secret not in body
        assert done2["room"]["status"] == "COMPLETED"
        # Explicit room deletion is the ONLY place sessions are closed (once, reason=room_deleted).
        deleted = client.delete(
            f"/api/rooms/{rid}", headers=headers["owner"],
            params={"delete_workspace": "false", "delete_summary": "false"},
        )
        assert deleted.status_code == 200, deleted.text
        assert q1.closed == [("persist-task-1", "room_deleted")]
        assert dsh.closed == [("dsh-task-1", "room_deleted")]


def test_delete_room_closes_sessions_and_cleans_source_and_mirror_cache(tmp_path):
    root = tmp_path / "delhub"
    settings = Settings.for_test(root, api_key="test-key-delete")
    settings.context_cache_mirror_in_workspace = True
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [])
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [make_step("xiaoyu", "dsh-delete-0001", "准备删除")])
    app = create_app(settings, adapter_overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh})
    with TestClient(app) as client:
        tokens = json.loads(settings.tokens_file.read_text(encoding="utf-8"))
        headers = {role: {"Authorization": f"Bearer {tok}"} for role, tok in tokens.items()}
        created = create_room(
            client, headers, title="删房清理缓存与镜像", room_type="chat", max_turns=0, burst_limit=1,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="删房清理测试", auto_start=True,
        )
        rid = created["room"]["id"]
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 1 and r["waiting_for_owner"] and len(dsh.ctxs) == 1)
        workspace = settings.rooms_dir / rid / "workspace"
        mirror = workspace / ".coral_cache"
        source = settings.context_cache_dir / rid
        assert (source / "index.md").is_file() and (mirror / "index.md").is_file()
        # Mirror prompt path is used for Headless when mirror mode is enabled.
        assert dsh.ctxs[0].context_cache_index_path == (mirror / "index.md").resolve()
        meta = json.loads((source / "meta.json").read_text(encoding="utf-8"))
        assert meta["latest_seq"] == 2
        service = client.app.state.service
        assert service._has_blacklisted_segment(workspace / ".coral_cache" / "index.md") is True
        assert service._normalize_workspace_path(str(workspace / ".coral_cache" / "x.txt"), workspace) is None
        assert service._normalize_workspace_path(str(workspace / "allowed.txt"), workspace) is not None

        resp = client.delete(
            f"/api/rooms/{rid}", headers=headers["owner"],
            params={"delete_workspace": "false", "delete_summary": "false"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "deleted": True,
            "room_id": rid,
            "summary_deleted": False,
            "workspace_deleted": False,
            "workspace_archived": False,
            "archive_id": None,
        }
        assert dsh.closed == [("dsh-delete-0001", "room_deleted")]
        assert q1.closed == []
        assert not source.exists(), "source context cache must be deleted independently"
        assert not mirror.exists(), "mirror cache must be deleted even when workspace is preserved"
        assert workspace.exists()
        assert not (settings.db_path.parent / "context_cache" / rid).exists()


def test_cache_fail_open_and_corrupt_state_safety_and_precise_redaction(tmp_path):
    # 1) Cache root is blocked by a regular file -> fail-open full_legacy without blocking chat.
    root = tmp_path / "failopen"
    settings = Settings.for_test(root, api_key="test-key-failopen")
    settings.data_dir.mkdir(parents=True)
    blocker = tmp_path / "cache_root_blocker"
    blocker.write_text("x", encoding="utf-8")
    settings.context_cache_dir = blocker
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [])
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [make_step("xiaoyu", "dsh-failopen-0001", "缓存失败也能聊天")])
    app = create_app(settings, adapter_overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh})
    with TestClient(app) as client:
        tokens = json.loads(settings.tokens_file.read_text(encoding="utf-8"))
        headers = {role: {"Authorization": f"Bearer {tok}"} for role, tok in tokens.items()}
        created = create_room(
            client, headers, title="缓存故障降级", room_type="chat", max_turns=0, burst_limit=1,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="缓存挂了继续聊", auto_start=True,
        )
        rid = created["room"]["id"]
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 1 and r["waiting_for_owner"])
        ctx = dsh.ctxs[0]
        assert ctx.context_cache_index_path is None and ctx.context_cache_latest_seq == 0
        p = _audits(settings, rid, "dispatch_completed")[-1]["payload"]
        assert p["context_mode"] == "full_legacy" and p["prompt_chars"] == 900
        assert get_messages(client, headers, rid)[-1]["content"] == "缓存失败也能聊天"
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 2

    # 2) Corrupt/legacy state fails closed to bootstrap; merge preserves unknown keys; redaction is precise.
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [make_step("xiaoqi", "persist-repaired-0001", "小七修复后回复")])
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [make_step("xiaoyu", "dsh-repaired-0001", "小雨修复后回复")])
    with open_hub(tmp_path / "repair", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="坏状态安全修复", room_type="chat", max_turns=0, burst_limit=1,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="修复坏状态", auto_start=False,
        )
        rid = created["room"]["id"]
        corrupt_state = {
            "legacy_key": {"keep": True, "n": 7},
            "xiaoqi": "old-raw-conv-0001",
            "xiaoyu": "old-raw-dsh-0001",
            "last_delivered_seq": {"xiaoqi": "not-an-int", "xiaoyu": -5},
            "session_meta": {
                "xiaoqi": {"mode": "persistent", "stage": 1, "model": "flash", "resolved_model": "gemini-4-hydrogen-tiered-high", "invalidated": False, "archived": False},
                "xiaoyu": {"mode": "persistent", "stage": 99, "invalidated": False, "archived": False},
            },
        }
        _seed_state(settings, rid, corrupt_state)
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 1 and r["waiting_for_owner"] and len(dsh.ctxs) == 1)
        assert dsh.ctxs[0].trigger_session_id is None and dsh.ctxs[0].last_delivered_seq is None
        st = _state(settings, rid)
        assert st["xiaoyu"] == "dsh-repaired-0001" and st["last_delivered_seq"]["xiaoyu"] == 2
        assert st["session_meta"]["xiaoyu"]["stage"] == 1 and st["session_meta"]["xiaoyu"]["archived"] is False
        assert st["legacy_key"] == {"keep": True, "n": 7}
        assert st["xiaoqi"] == "old-raw-conv-0001"  # invalid other-agent data is preserved until its own next dispatch

        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "小七修复后回复", "mentions": ["xiaoqi"]},
        )
        assert r.status_code == 200, r.text
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda rm, _d: rm["turn_count"] == 2 and rm["waiting_for_owner"] and len(q1.ctxs) == 1)
        assert q1.ctxs[0].trigger_session_id is None and q1.ctxs[0].last_delivered_seq is None
        st = _state(settings, rid)
        assert st["xiaoqi"] == "persist-repaired-0001" and st["last_delivered_seq"]["xiaoqi"] == 4
        assert st["session_meta"]["xiaoqi"]["mode"] == "persistent" and st["session_meta"]["xiaoqi"]["model"] == "flash"
        assert st["legacy_key"] == {"keep": True, "n": 7}

        service = client.app.state.service
        sample_state = {
            "xiaoqi": "top-secret-conv-1234",
            "xiaoyu": "top-secret-dsh-5678",
            "last_delivered_seq": {"xiaoqi": 5},
            "session_meta": {
                "xiaoqi": {
                    "mode": "persistent", "model": "flash", "resolved_model": "gemini-4-hydrogen-tiered-high",
                    "created_at": "2026-12-26T20:00:00+08:00", "session_id": "nested-secret-9999",
                },
            },
        }
        ids = service._collect_state_session_ids(sample_state)
        assert "top-secret-conv-1234" in ids and "top-secret-dsh-5678" in ids and "nested-secret-9999" in ids
        for non_id in ("persistent", "flash", "gemini-4-hydrogen-tiered-high", "2026-12-26T20:00:00+08:00"):
            assert non_id not in ids
        raw_error = (
            "endpoint=127.0.0.1:9999 csrf=super-secret-csrf "
            "top-secret-conv-1234 top-secret-dsh-5678 nested-secret-9999 "
            "mode=persistent model=gemini-4-hydrogen-tiered-high model_alias=flash"
        )
        safe = service._sanitize_failure_text(raw_error, session_ids=ids)
        for secret in ("top-secret-conv-1234", "top-secret-dsh-5678", "nested-secret-9999", "super-secret-csrf", "127.0.0.1:9999"):
            assert secret not in safe
        assert "persistent" in safe and "gemini-4-hydrogen-tiered-high" in safe
        assert "flash" in safe


def test_cache_failure_on_active_session_uses_full_legacy_and_keeps_binding(tmp_path):
    q1 = PersistentFakeAdapter("antigravity_q1", "xiaoqi", [])
    dsh = PersistentFakeAdapter("headless", "xiaoyu", [
        make_step("xiaoyu", "dsh-fallback-0001", "首轮持久会话"),
        make_step("xiaoyu", "dsh-fallback-0001", "缓存故障轮的降级回复"),
        make_step("xiaoyu", "dsh-fallback-0001", "缓存恢复后的增量回复"),
    ])
    with open_hub(tmp_path / "fallback_active", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="持久会话中缓存故障降级", room_type="chat", max_turns=0, burst_limit=1,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
            initial_prompt="首轮正常建会话",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["turn_count"] == 1 and r["waiting_for_owner"] and len(dsh.ctxs) == 1)
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 2
        assert dsh.ctxs[0].context_cache_index_path is not None
        assert dsh.ctxs[0].last_delivered_seq is None

        service = client.app.state.service
        real_cache = service.context_cache
        blocker = tmp_path / "blocked_on_second_turn"
        blocker.write_text("not a directory", encoding="utf-8")
        service.context_cache = ContextCache(blocker)
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "缓存故障这轮继续聊", "mentions": ["xiaoyu"]},
        )
        assert r.status_code == 200, r.text
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda rm, _d: rm["turn_count"] == 2 and rm["waiting_for_owner"] and len(dsh.ctxs) == 2)
        ctx2 = dsh.ctxs[1]
        assert ctx2.trigger_session_id == "dsh-fallback-0001"
        assert ctx2.last_delivered_seq is None and ctx2.context_cache_index_path is None
        assert ctx2.session_meta.get("mode") == "persistent"
        st = _state(settings, rid)
        assert st["xiaoyu"] == "dsh-fallback-0001" and st["last_delivered_seq"]["xiaoyu"] == 4
        assert st["session_meta"]["xiaoyu"]["archived"] is False
        p2 = _audits(settings, rid, "dispatch_completed")[-1]["payload"]
        assert p2["context_mode"] == "full_legacy" and p2["session_restarted"] is False
        assert get_messages(client, headers, rid)[-1]["content"] == "缓存故障轮的降级回复"

        # Cache restored -> same persistent session resumes incremental from cursor=4; derived cache rebuilt.
        service.context_cache = real_cache
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "缓存恢复后继续", "mentions": ["xiaoyu"]},
        )
        assert r.status_code == 200, r.text
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda rm, _d: rm["turn_count"] == 3 and rm["waiting_for_owner"] and len(dsh.ctxs) == 3)
        ctx3 = dsh.ctxs[2]
        assert ctx3.trigger_session_id == "dsh-fallback-0001" and ctx3.last_delivered_seq == 4
        assert ctx3.context_cache_index_path and ctx3.context_cache_latest_seq == 5
        p3 = _audits(settings, rid, "dispatch_completed")[-1]["payload"]
        assert p3["context_mode"] == "incremental" and p3["prompt_chars"] == 120
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 6
        meta = json.loads((settings.context_cache_dir / rid / "meta.json").read_text(encoding="utf-8"))
        assert meta["latest_seq"] == 6 and meta["message_count"] == 6


# ---------------------------------------------------------------------------
# DSH adapter: frozen prompt modes + invalid --session-id single bootstrap retry
# ---------------------------------------------------------------------------

def _persistent_cache(tmp_path: Path) -> tuple[Path, list[dict]]:
    msgs = [
        {"seq": 1, "msg_id": "m0001", "sender": "owner", "kind": "owner_cmd", "stage": 1, "content": "最初任务口令", "refs": []},
        {"seq": 2, "msg_id": "m0002", "sender": "xiaoyu", "kind": "proposal", "stage": 1, "content": "首轮已完成", "refs": []},
        {"seq": 3, "msg_id": "m0003", "sender": "owner", "kind": "chat", "stage": 1, "content": "增量主人新消息-未消费", "refs": []},
    ]
    cache = ContextCache(tmp_path / "context_cache")
    res = cache.sync("R-20250101-01", msgs)
    assert res.ok and res.index_path
    return res.index_path, msgs


def _headless_ctx(tmp_path: Path, *, index_path: Path, messages: list[dict], trigger: str | None, last_delivered: int | None, **kwargs) -> DispatchContext:
    return DispatchContext(
        dispatch_id=kwargs.pop("dispatch_id", "disp-t10"),
        room_id="R-20250101-01",
        room={"id": "R-20250101-01", "title": "DSH 两级上下文", "room_type": "chat", "current_stage": 1, "burst_limit": 1},
        messages=messages,
        agent="xiaoyu",
        other_agent="xiaoqi",
        turn_no=2,
        timeout_sec=kwargs.pop("timeout_sec", 10.0),
        trigger_session_id=trigger,
        workspace_dir=tmp_path / "rooms" / "R-20250101-01" / "workspace",
        permission_mode="read_only",
        current_stage=1,
        last_delivered_seq=last_delivered,
        session_meta={"mode": "persistent", "stage": 1, "created_at": "2026-12-26T20:00:00+08:00"} if trigger else {},
        context_cache_index_path=index_path,
        context_cache_latest_seq=3,
        session_lifecycle_managed=True,
        **kwargs,
    )


RETRY_CLI = r'''
import json, os, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
with open(os.environ["FAKE_RETRY_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "prompt": prompt}, ensure_ascii=False) + "\n")
mode = os.environ.get("FAKE_RETRY_MODE", "invalid")
sid = "new-session-0001"
if "--session-id" in argv:
    idx = argv.index("--session-id")
    sid = argv[idx + 1] if idx + 1 < len(argv) else "?"
    if mode == "invalid" and sid != "new-session-0001":
        print(json.dumps({"type": "error", "message": f'session \\"{sid}\\" does not exist; omit --session-id to start a new Session'}), flush=True)
        print(f'dsh: session "{sid}" does not exist; omit --session-id to start a new Session', file=sys.stderr, flush=True)
        sys.exit(1)
    if mode == "api":
        print("upstream API error 503 service unavailable", file=sys.stderr, flush=True)
        sys.exit(2)
meta = {"kind": "chat", "reply_to": None, "refs": [], "mentions": ["owner"]}
answer = "无效会话已自愈重启或增量续聊成功\n\n```coral-control\n" + json.dumps(meta, ensure_ascii=False) + "\n```"
print(json.dumps({"type": "session", "sessionId": sid}), flush=True)
print(json.dumps({"type": "final", "sessionId": sid, "reason": {"kind": "completed"}, "text": answer}, ensure_ascii=False), flush=True)
'''


def test_headless_prompt_modes_and_invalid_session_single_bootstrap_retry(tmp_path):
    index_path, msgs = _persistent_cache(tmp_path)
    script = tmp_path / "fake_retry_cli.py"
    script.write_text(RETRY_CLI, encoding="utf-8")
    log = tmp_path / "retry_log.jsonl"
    adapter = HeadlessCliAdapter(
        api_key="test-key-retry", dsh_home=tmp_path / "dsh_home", rooms_dir=tmp_path / "rooms",
        command=[sys.executable, str(script)], extra_env={"FAKE_RETRY_LOG": str(log), "FAKE_RETRY_MODE": "invalid"},
    )
    # Prompt mode selection passes ctx fields through to the shared protocol builder.
    ctx_bootstrap = _headless_ctx(tmp_path, index_path=index_path, messages=msgs, trigger=None, last_delivered=None)
    res_bootstrap = adapter._build_prompt_result(ctx_bootstrap)
    assert res_bootstrap.context_mode == "bootstrap_indexed"
    assert "## 房间历史索引缓存（冷层按需查阅）" in res_bootstrap.prompt
    assert str(index_path) in res_bootstrap.prompt and res_bootstrap.prompt_chars == len(res_bootstrap.prompt)
    ctx_inc = _headless_ctx(tmp_path, index_path=index_path, messages=msgs, trigger="old-session-1234", last_delivered=2)
    res_inc = adapter._build_prompt_result(ctx_inc)
    assert res_inc.context_mode == "incremental"
    assert "持久续聊增量回合" in res_inc.prompt and "增量主人新消息-未消费" in res_inc.prompt
    assert "最初任务口令" not in res_inc.prompt
    assert res_inc.prompt_chars == len(res_inc.prompt)
    assert res_bootstrap.prompt_chars == len(res_bootstrap.prompt)
    assert res_inc.prompt_chars < res_bootstrap.prompt_chars

    # Invalid --session-id: retries exactly once without --session-id and returns bootstrap_indexed.
    ctx = _headless_ctx(tmp_path, index_path=index_path, messages=msgs, trigger="old-session-1234", last_delivered=2)
    result = asyncio.run(adapter.dispatch(ctx))
    assert result.session_id == "new-session-0001" and result.session_restarted is True
    assert result.context_mode == "bootstrap_indexed" and result.prompt_chars > 0
    assert result.window_size >= 1 and result.cache_latest_seq == 3
    assert result.resolved_model == ""
    assert result.session_meta and result.session_meta["mode"] == "persistent"
    assert result.session_meta["stage"] == 1 and result.session_meta["archived"] is False
    assert result.session_meta["created_at"] != "2026-12-26T20:00:00+08:00"
    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(entries) == 2
    first, second = entries
    assert "--session-id" in first["argv"] and "old-session-1234" in first["argv"]
    assert "--session-id" not in second["argv"]
    for entry in entries:
        argv = entry["argv"]
        assert argv[:2] == ["--profile", "headless"] and "--json" in argv
        assert "--permission-mode" in argv and argv[argv.index("--permission-mode") + 1] == "read-only"
        assert "--approval-policy" in argv and argv[argv.index("--approval-policy") + 1] == "never"
    assert "持久续聊增量回合" in first["prompt"]
    assert "## 房间历史索引缓存（冷层按需查阅）" in second["prompt"]
    assert "增量主人新消息-未消费" in second["prompt"]
    assert result.prompt_chars == len(second["prompt"])

    # Generic API/network error with a session id: no retry, fail-closed to Hub PAUSED_ERROR.
    log2 = tmp_path / "retry_log_api.jsonl"
    adapter2 = HeadlessCliAdapter(
        api_key="test-key-retry", dsh_home=tmp_path / "dsh_home2", rooms_dir=tmp_path / "rooms",
        command=[sys.executable, str(script)], extra_env={"FAKE_RETRY_LOG": str(log2), "FAKE_RETRY_MODE": "api"},
    )
    ctx2 = _headless_ctx(tmp_path, index_path=index_path, messages=msgs, trigger="old-session-1234", last_delivered=2, dispatch_id="disp-t10-api")
    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(adapter2.dispatch(ctx2))
    assert "503" in str(exc_info.value)
    entries2 = [json.loads(line) for line in log2.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(entries2) == 1 and "--session-id" in entries2[0]["argv"]


def test_headless_invalid_session_self_heal_through_hub_then_incremental(tmp_path, monkeypatch):
    script = tmp_path / "fake_retry_cli.py"
    script.write_text(RETRY_CLI, encoding="utf-8")
    log = tmp_path / "hub_retry_log.jsonl"
    monkeypatch.setenv("FAKE_RETRY_LOG", str(log))
    monkeypatch.setenv("FAKE_RETRY_MODE", "invalid")
    with open_hub(
        tmp_path / "hub_retry", api_key="test-key-hub-retry",
        dsh_cli_command=[sys.executable, str(script)],
    ) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="DSH 无效会话 Hub 自愈", room_type="chat", max_turns=0, burst_limit=1,
            starter="xiaoyu", adapter_xiaoqi="manual", adapter_xiaoyu="headless",
            initial_prompt="请先自愈无效会话", auto_start=False,
        )
        rid = created["room"]["id"]
        _seed_state(settings, rid, {
            "xiaoyu": "old-session-1234",
            "last_delivered_seq": {"xiaoyu": 1},
            "session_meta": {"xiaoyu": {
                "mode": "persistent", "stage": 1, "invalidated": False, "archived": False,
                "created_at": "2026-12-26T20:00:00+08:00",
            }},
        })
        start_room(client, headers, rid)
        wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda r, _d: r["turn_count"] == 1 and r["waiting_for_owner"],
            timeout=10,
        )
        st = _state(settings, rid)
        assert st["xiaoyu"] == "new-session-0001" and st["last_delivered_seq"]["xiaoyu"] == 2
        assert st["session_meta"]["xiaoyu"]["mode"] == "persistent" and st["session_meta"]["xiaoyu"]["archived"] is False
        p1 = _audits(settings, rid, "dispatch_completed")[-1]["payload"]
        assert p1["context_mode"] == "bootstrap_indexed" and p1["session_restarted"] is True
        assert p1["prompt_chars"] > 0 and p1["cache_latest_seq"] == 1
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(entries) == 2
        assert "--session-id" in entries[0]["argv"] and "old-session-1234" in entries[0]["argv"]
        assert "--session-id" not in entries[1]["argv"]
        assert "持久续聊增量回合" in entries[0]["prompt"]
        assert "## 房间历史索引缓存（冷层按需查阅）" in entries[1]["prompt"]

        # Next turn uses the newly adopted session id incrementally and does not retry/restart.
        r = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "自愈后下一轮增量", "mentions": ["xiaoyu"]},
        )
        assert r.status_code == 200, r.text
        wait_room(
            client, headers, rid, status="RUNNING",
            predicate=lambda rm, _d: rm["turn_count"] == 2 and rm["waiting_for_owner"],
            timeout=10,
        )
        st2 = _state(settings, rid)
        assert st2["xiaoyu"] == "new-session-0001" and st2["last_delivered_seq"]["xiaoyu"] == 4
        p2 = _audits(settings, rid, "dispatch_completed")[-1]["payload"]
        assert p2["context_mode"] == "incremental" and p2["session_restarted"] is False
        entries2 = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(entries2) == 3
        assert "--session-id" in entries2[2]["argv"] and "new-session-0001" in entries2[2]["argv"]
        assert "持久续聊增量回合" in entries2[2]["prompt"]
