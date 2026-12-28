"""T-20261227-11 Stage B: sync/async dual-slot collaboration, cursors, gate & ownership tests."""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from backend.adapters import AdapterError, AdapterTimeout, BaseAdapter, DispatchContext, DispatchResult, HeadlessCliAdapter
from backend.protocol_gate import check_closing_stale_gate, compute_sha256, validate_room_workspace

from conftest import create_room, get_messages, get_room, open_hub, start_room, wait_for, wait_room

BLOCK = object()


class Gated:
    def __init__(self, step: Any, release: threading.Event):
        self.step = step
        self.release = release


class LaneAdapter(BaseAdapter):
    """Deterministic test double with Event-gated overlap and cancellation accounting."""

    def __init__(self, name: str, agent: str, steps: list[Any] | None = None):
        self.name = name
        self.agent = agent
        self.steps: list[Any] = list(steps or [])
        self.ctxs: list[DispatchContext] = []
        self.started = 0
        self.in_block = False
        self.task_cancelled = 0
        self.cancel_calls = 0
        self.closed: list[tuple[str, str]] = []

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.ctxs.append(ctx)
        self.started += 1
        step = self.steps.pop(0) if self.steps else None
        if step is None:
            raise AdapterError(f"no scripted step for {self.agent}")
        if step is BLOCK:
            self.in_block = True
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.task_cancelled += 1
                raise
            raise AdapterError("blocking step unexpectedly returned")
        if isinstance(step, Gated):
            try:
                while not step.release.is_set():
                    await asyncio.sleep(0.005)
            except asyncio.CancelledError:
                self.task_cancelled += 1
                raise
            step = step.step
        if callable(step):
            step = step(ctx)
            if inspect.isawaitable(step):
                step = await step
        if isinstance(step, BaseException):
            raise step
        assert isinstance(step, DispatchResult)
        return step

    async def cancel(self, dispatch_id: str) -> None:
        self.cancel_calls += 1

    async def close_session(self, session_id: str, *, reason: str = "") -> bool:
        self.closed.append((session_id, reason))
        return True


def make_result(
    agent: str,
    content: str,
    *,
    kind: str | None = None,
    session_id: str | None = None,
    needs_owner_input: bool = False,
    owner_question: str | None = None,
    mentions: list[str] | None = None,
    refs: list[str] | None = None,
    reply_latest_ready: bool = False,
    on_call=None,
):
    def _fn(ctx: DispatchContext) -> DispatchResult:
        if on_call is not None:
            on_call(ctx)
        use_kind = kind or ("review" if agent == "xiaoqi" else "proposal")
        use_mentions = list(mentions) if mentions is not None else (
            ["xiaoyu"] if agent == "xiaoqi" else ["xiaoqi"]
        )
        reply_to = None
        if use_kind == "approved_done" or reply_latest_ready:
            ready = [
                m for m in ctx.messages
                if m.get("kind") == "ready_to_finish" and int(m.get("stage") or 1) == int(ctx.current_stage or 1)
            ]
            assert ready, "approved_done requires ready_to_finish in current stage"
            reply_to = ready[-1]["msg_id"]
            if use_kind == "approved_done":
                use_mentions = ["owner"]
        meta: dict[str, Any] = {
            "mode": "persistent", "stage": int(ctx.current_stage or 1),
            "invalidated": False, "archived": False,
        }
        if agent == "xiaoqi":
            meta.update({"model": "flash", "resolved_model": "gemini-4-hydrogen-tiered-high"})
        if isinstance(ctx.trigger_session_id, str) and isinstance(ctx.last_delivered_seq, int):
            context_mode = "incremental"
        elif ctx.context_cache_index_path is not None:
            context_mode = "bootstrap_indexed"
        else:
            context_mode = "full_legacy"
        sid = session_id or f"{agent}-session-main"
        return DispatchResult(
            kind=use_kind,
            content=content,
            mentions=use_mentions,
            reply_to=reply_to,
            refs=list(refs or []),
            session_id=sid,
            runtime_backend=("antigravity_q1:flash" if agent == "xiaoqi" else "dsh-headless-cli"),
            backend_note=("host_model=gemini-4-hydrogen-tiered-high" if agent == "xiaoqi" else "control_parsed=True"),
            needs_owner_input=needs_owner_input,
            owner_question=owner_question,
            session_meta=meta,
            session_restarted=False,
            prompt_chars=120 if context_mode == "incremental" else 600,
            context_mode=context_mode,
            window_size=2,
            cache_latest_seq=int(ctx.context_cache_latest_seq or 0),
            resolved_model=("gemini-4-hydrogen-tiered-high" if agent == "xiaoqi" else ""),
        )

    return _fn


def _state(settings, rid: str) -> dict:
    con = sqlite3.connect(str(settings.db_path), timeout=5)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute("SELECT * FROM rooms WHERE id=?", (rid,)).fetchone()
        assert row is not None
        return json.loads(row["adapter_state_json"] or "{}")
    finally:
        con.close()


def _room_row(settings, rid: str) -> dict:
    con = sqlite3.connect(str(settings.db_path), timeout=5)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute("SELECT * FROM rooms WHERE id=?", (rid,)).fetchone()
        assert row is not None
        return dict(row)
    finally:
        con.close()


def _audits(settings, rid: str, event_type: str | None = None) -> list[dict]:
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


def _prepare_paused_async_room(client, headers, q1: LaneAdapter, dsh: LaneAdapter, *, max_turns: int = 8) -> str:
    """Create a task room, run one blocking sync turn, pause it -> PAUSED_BY_OWNER, turn budget intact."""
    created = create_room(
        client, headers, title="T11 并发测试", room_type="task", task_mode="discuss",
        starter="xiaoyu", max_turns=max_turns,
        adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
        initial_prompt="并发协作测试开始", auto_start=False,
    )
    rid = created["room"]["id"]
    dsh.steps.append(BLOCK)
    start_room(client, headers, rid)
    wait_for(lambda: dsh.in_block and len(dsh.ctxs) == 1, timeout=6, message="blocking sync dispatch did not start")
    paused = client.post(f"/api/rooms/{rid}/pause", headers=headers["owner"], json={"reason": "prepare async"})
    assert paused.status_code == 200, paused.text
    wait_room(client, headers, rid, status="PAUSED_BY_OWNER")
    # Remove the pause report effect from later step accounting only; messages remain for cursor checks.
    return rid


def _enable_async(client, headers, rid: str, **overrides):
    payload = {"mode": "async_window", "auto_dispatch": True, **overrides}
    resp = client.post(f"/api/rooms/{rid}/collab-mode", headers=headers["owner"], json=payload)
    return resp


def test_collab_mode_api_validation_switch_sync_cancels_late_results(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "modeapi", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        # Auth & chat/task status validation.
        chat = create_room(client, headers, title="chat collab", room_type="chat", burst_limit=1, max_turns=0,
                           starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless")
        chat_id = chat["room"]["id"]
        assert client.post(f"/api/rooms/{chat_id}/collab-mode", json={"mode": "async_window"}, headers=headers["xiaoqi"]).status_code == 403
        assert client.post(f"/api/rooms/{chat_id}/collab-mode", json={"mode": "async_window"}).status_code == 401
        assert client.post(f"/api/rooms/{chat_id}/collab-mode", json={"mode": "async_window"}, headers=headers["owner"]).status_code == 409
        assert client.post(f"/api/rooms/NO-SUCH/collab-mode", json={"mode": "async_window"}, headers=headers["owner"]).status_code == 404
        assert client.get(f"/api/rooms/NO-SUCH/protocol-gate", headers=headers["owner"]).status_code == 404

        task = create_room(client, headers, title="task draft", room_type="task", max_turns=8, starter="xiaoyu",
                           adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless")
        tid = task["room"]["id"]
        # DRAFT async rejected; sync idempotent allowed.
        assert _enable_async(client, headers, tid).status_code == 409
        sync_same = client.post(f"/api/rooms/{tid}/collab-mode", json={"mode": "sync", "next_speaker": "xiaoyu"}, headers=headers["owner"])
        assert sync_same.status_code == 200 and sync_same.json()["collab_mode"] == "sync" and sync_same.json()["window_id"] is None
        # Param validation.
        assert client.post(f"/api/rooms/{tid}/collab-mode", json={"mode": "async_window", "required_agents": []}, headers=headers["owner"]).status_code == 422
        assert client.post(f"/api/rooms/{tid}/collab-mode", json={"mode": "async_window", "required_agents": ["nobody"]}, headers=headers["owner"]).status_code == 422
        assert client.post(f"/api/rooms/{tid}/collab-mode", json={"mode": "async_window", "integrator": "xiaoqi", "required_agents": ["xiaoyu"]}, headers=headers["owner"]).status_code == 422
        assert client.post(f"/api/rooms/{tid}/collab-mode", json={"mode": "async_window", "barrier_id": "bad barrier"}, headers=headers["owner"]).status_code == 422
        # Manual required agent rejected.
        manual_room = create_room(client, headers, title="manual async reject", room_type="task", max_turns=8, starter="xiaoyu",
                                  adapter_xiaoqi="manual", adapter_xiaoyu="headless")
        mid = manual_room["room"]["id"]
        # adapter_xiaoyu literal only accepts antigravity_q1? create_room may accept arbitrary override adapter name; ensure manual xiaoqi enough
        resp_m = _enable_async(client, headers, mid)
        assert resp_m.status_code == 409

        # Running sync in-flight -> async open 409.
        created = create_room(client, headers, title="sync in flight", room_type="task", max_turns=8, starter="xiaoyu",
                              adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless", auto_start=False)
        rid = created["room"]["id"]
        dsh.steps.append(BLOCK)
        start_room(client, headers, rid)
        wait_for(lambda: dsh.in_block, timeout=6)
        conflict = _enable_async(client, headers, rid)
        assert conflict.status_code == 409
        # Pause, open async with gated both, verify overlap state and switch back sync cancels both.
        assert client.post(f"/api/rooms/{rid}/pause", headers=headers["owner"], json={}).status_code == 200
        wait_room(client, headers, rid, status="PAUSED_BY_OWNER")
        # Budget hard check on a non-DRAFT room: max_turns=2, cur_turns=0 < required(2)+1 -> 409 /extend.
        con = sqlite3.connect(str(settings.db_path)); con.execute("UPDATE rooms SET max_turns=2 WHERE id=?", (rid,)); con.commit(); con.close()
        budget = _enable_async(client, headers, rid)
        assert budget.status_code == 409 and "extend" in budget.text.lower()
        con = sqlite3.connect(str(settings.db_path)); con.execute("UPDATE rooms SET max_turns=8 WHERE id=?", (rid,)); con.commit(); con.close()
        release1, release2 = threading.Event(), threading.Event()
        dsh.steps.append(Gated(make_result("xiaoyu", "late xiaoyu async", kind="proposal"), release1))
        q1.steps.append(Gated(make_result("xiaoqi", "late xiaoqi async", kind="review"), release2))
        opened = _enable_async(client, headers, rid)
        assert opened.status_code == 200, opened.text
        assert set(opened.json()) == {"room", "collab_mode", "window_id", "cancelled_dispatches"}
        assert opened.json()["collab_mode"] == "async_window" and opened.json()["window_id"] == "W-1" and opened.json()["cancelled_dispatches"] == 0
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6, message="both async slots did not start")
        mid_room = get_room(client, headers, rid)["room"]
        assert mid_room["collab_mode"] == "async_window"
        assert mid_room["active_speakers"] == ["xiaoqi", "xiaoyu"] and mid_room["active_speaker"] is None
        assert mid_room["waiting_for_owner"] is False
        assert mid_room["collab_state"]["barrier_id"] == "B-001" and mid_room["collab_state"]["integrator"] == "xiaoqi"
        assert mid_room["collab_state"]["window_seq"] == 1 and mid_room["collab_state"]["required_agents"] == ["xiaoqi", "xiaoyu"]
        # Second open rejected; switch sync cancels both in-flight tasks.
        assert _enable_async(client, headers, rid).status_code == 409
        prior_turns = mid_room["turn_count"]
        switched = client.post(f"/api/rooms/{rid}/collab-mode", json={"mode": "sync", "auto_dispatch": False, "next_speaker": "xiaoyu"}, headers=headers["owner"])
        assert switched.status_code == 200, switched.text
        assert switched.json()["cancelled_dispatches"] == 2
        sw_room = switched.json()["room"]
        assert sw_room["collab_mode"] == "sync" and sw_room["collab_state"]["window_id"] is None
        assert sw_room["active_speakers"] == [] and sw_room["active_speaker"] is None and sw_room["next_speaker"] == "xiaoyu"
        assert sw_room["turn_count"] == prior_turns
        assert q1.cancel_calls >= 1 and dsh.cancel_calls >= 1
        release1.set(); release2.set()
        time.sleep(0.15)
        msgs = get_messages(client, headers, rid)
        assert all("late xiaoqi async" not in m["content"] and "late xiaoyu async" not in m["content"] for m in msgs)
        assert all(d["status"] in ("completed", "aborted", "failed", "unknown") for d in _dispatch_rows(settings, rid))
        # GET protocol-gate read-only; no workspace dir created.
        gate = client.get(f"/api/rooms/{rid}/protocol-gate", headers=headers["xiaoqi"])
        assert gate.status_code == 200 and gate.json()["ok"] is True and gate.json()["has_protocol_files"] is False
        assert not (settings.rooms_dir / rid / "workspace").exists()


def _dispatch_rows(settings, rid: str) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path), timeout=5)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM dispatches WHERE room_id=? ORDER BY created_at, rowid", (rid,)).fetchall()]
    finally:
        con.close()


def test_async_true_overlap_first_commit_cursor_barrier_closer_auto_wake(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "asyncbarrier", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        rid = _prepare_paused_async_room(client, headers, q1, dsh, max_turns=3)
        pre_state = _state(settings, rid)
        pre_room = _room_row(settings, rid)
        release_yu, release_qi = threading.Event(), threading.Event()
        dsh.steps.append(Gated(make_result("xiaoyu", "xiaoyu-async-output", kind="proposal"), release_yu))
        q1.steps.extend([
            Gated(make_result("xiaoqi", "xiaoqi-async-output", kind="review"), release_qi),
            make_result("xiaoqi", "closer-joint-validation", kind="review"),
        ])
        opened = _enable_async(client, headers, rid, required_agents=["xiaoqi", "xiaoyu"], integrator="xiaoqi", barrier_id="B-101")
        assert opened.status_code == 200, opened.text
        assert opened.json()["window_id"] == "W-1" and opened.json()["room"]["collab_mode"] == "async_window"
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6, message="both async lanes did not overlap")
        # Both adapters are still inside their Gated step -> proof of true overlap before any commit.
        msgs_mid = get_messages(client, headers, rid)
        assert not any("async-output" in m["content"] for m in msgs_mid)
        assert len([d for d in _dispatch_rows(settings, rid) if d["status"] in ("pending", "running")]) == 2

        # First arrival: xiaoyu commits seq4; cursor advances to its reply; T-09 anchor is preserved.
        release_yu.set()
        wait_for(
            lambda: any(m["content"] == "xiaoyu-async-output" for m in get_messages(client, headers, rid)),
            timeout=6, message="first async commit did not land",
        )
        half = _state(settings, rid)
        half_room = _room_row(settings, rid)
        assert half_room["collab_mode"] == "async_window" and half_room["status"] == "RUNNING" and half_room["active_speaker"] is None
        assert half_room["paused_at_seq"] == pre_room["paused_at_seq"]  # T-09 anchor preserved during half-commit
        assert half_room["last_consumed_owner_seq"] == pre_room["last_consumed_owner_seq"]
        cstate_half = json.loads(half_room["collab_state_json"])
        assert cstate_half["active_speakers"] == ["xiaoqi"]
        assert cstate_half["arrived"]["xiaoyu"]["seq"] == 3
        assert "xiaoqi" not in cstate_half["arrived"]
        assert half["last_delivered_seq"]["xiaoyu"] == 3  # first arriver saw all prior messages
        assert "xiaoqi" not in half["last_delivered_seq"]
        yu_first = dsh.ctxs[1]
        assert yu_first.trigger_session_id is None and yu_first.last_delivered_seq is None
        assert yu_first.collab_mode == "async_window" and yu_first.collab_state.get("window_id") == "W-1"

        # Second arrival: xiaoqi commits seq5; old cursor stayed at window start (3) to avoid missing xiaoyu's seq4.
        release_qi.set()
        wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        st = _state(settings, rid)
        assert st["last_delivered_seq"] == {"xiaoqi": 6, "xiaoyu": 3}
        assert st["session_meta"]["xiaoqi"]["mode"] == "persistent" and st["session_meta"]["xiaoyu"]["mode"] == "persistent"
        msgs = get_messages(client, headers, rid)
        by_sender_content = [(m["seq"], m["sender"], m["kind"], m["content"]) for m in msgs]
        yu_seq = next(s for s, sender, _k, c in by_sender_content if c == "xiaoyu-async-output")
        qi_seq = next(s for s, sender, _k, c in by_sender_content if c == "xiaoqi-async-output")
        sys_barrier = next(m for m in msgs if m["kind"] == "system" and " Barrier B-101 已汇合" in m["content"])
        closer_msg = next(m for m in msgs if m["content"] == "closer-joint-validation")
        assert yu_seq == 3 and qi_seq == 4 and sys_barrier["seq"] == 5
        assert sys_barrier["sender"] == "system" and sys_barrier["kind"] == "system"
        assert "后到者 xiaoqi" in sys_barrier["content"] and closer_msg["seq"] == 6
        assert len(q1.ctxs) == 2  # async reply + auto-woken Closer sync turn
        closer_ctx = q1.ctxs[1]
        assert closer_ctx.agent == "xiaoqi"
        assert closer_ctx.collab_mode == "sync"
        assert closer_ctx.collab_state.get("awaiting_closer") is True
        assert closer_ctx.collab_state.get("closer") == "xiaoqi"
        assert closer_ctx.trigger_session_id == "xiaoqi-session-main"
        assert closer_ctx.last_delivered_seq == 2  # must catch up xiaoyu seq3 + own seq4 + barrier seq5
        assert closer_ctx.context_cache_latest_seq == 5
        assert any(m["content"] == "xiaoyu-async-output" for m in closer_ctx.messages)
        assert q1.ctxs[0].last_delivered_seq is None and q1.ctxs[0].trigger_session_id is None
        assert len(dsh.ctxs) == 2  # xiaoyu was NOT re-dispatched

        final_row = _room_row(settings, rid)
        final_state = json.loads(final_row["collab_state_json"])
        assert final_row["collab_mode"] == "sync" and final_row["status"] == "PAUSED_LIMIT"
        assert final_state["closer"] == "xiaoqi" and final_state["awaiting_closer"] is False
        assert final_state["arrived"]["xiaoyu"]["seq"] == 3 and final_state["arrived"]["xiaoqi"]["seq"] == 4
        assert final_state["active_speakers"] == [] and final_row["active_speaker"] is None
        assert final_row["turn_count"] == 3 and final_row["paused_at_seq"] == 6
        assert final_row["last_consumed_owner_seq"] == 6
        # Closer async prompt audit: two async dispatch_completed should be incremental/bootstrap? First each bootstrap; closer uses owner's normal sync branch.
        comp = [a["payload"] for a in _audits(settings, rid, "dispatch_completed")]
        assert len(comp) == 3
        assert all("context_mode" in p and "window_size" in p for p in comp)
        barrier_audits = _audits(settings, rid, "barrier_closed")
        assert len(barrier_audits) == 1 and barrier_audits[0]["payload"]["closer"] == "xiaoqi" and barrier_audits[0]["payload"]["sys_seq"] == 5
        # No unilateral verdict kinds escaped from the async window.
        assert not any(m["kind"] in ("ready_to_finish", "approved_done") for m in msgs)
        # Helper tie/missing rule: tie or missing seq -> integrator; unique max -> last arriver.
        service = client.app.state.service
        assert service._pick_barrier_closer({"xiaoqi": {"seq": 5}, "xiaoyu": {"seq": 5}}, ["xiaoqi", "xiaoyu"], "xiaoqi") == "xiaoqi"
        assert service._pick_barrier_closer({"xiaoqi": {"seq": 5}, "xiaoyu": {"seq": 5}}, ["xiaoqi", "xiaoyu"], "xiaoyu") == "xiaoyu"
        assert service._pick_barrier_closer({"xiaoqi": {"seq": 5}, "xiaoyu": {}}, ["xiaoqi", "xiaoyu"], "xiaoyu") == "xiaoyu"
        assert service._pick_barrier_closer({"xiaoqi": {"seq": 5}, "xiaoyu": {"seq": 6}}, ["xiaoqi", "xiaoyu"], "xiaoqi") == "xiaoyu"


def test_async_failure_preserves_arrived_and_resume_only_unarrived(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "asyncfail", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        rid = _prepare_paused_async_room(client, headers, q1, dsh, max_turns=3)
        release_yu, release_qi = threading.Event(), threading.Event()
        dsh.steps.append(Gated(make_result("xiaoyu", "arrived-before-failure", kind="proposal"), release_yu))
        q1.steps.extend([
            Gated(AdapterError("simulated q1 outage in async window"), release_qi),
            make_result("xiaoqi", "retry-arrival-after-failure", kind="review"),
            make_result("xiaoqi", "closer-after-retry", kind="review"),
        ])
        assert _enable_async(client, headers, rid).status_code == 200
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6)
        release_yu.set()
        wait_for(lambda: any(m["content"] == "arrived-before-failure" for m in get_messages(client, headers, rid)), timeout=6)
        half_room = _room_row(settings, rid)
        half_state = json.loads(half_room["collab_state_json"])
        assert half_state["arrived"]["xiaoyu"]["seq"] == 3 and half_state["active_speakers"] == ["xiaoqi"]
        release_qi.set()
        wait_room(client, headers, rid, status="PAUSED_ERROR", timeout=8)
        failed_room = _room_row(settings, rid)
        failed_state = json.loads(failed_room["collab_state_json"])
        assert failed_room["collab_mode"] == "async_window" and failed_room["active_speaker"] is None
        assert failed_state["active_speakers"] == [] and failed_state["arrived"]["xiaoyu"]["seq"] == 3
        assert "xiaoqi" not in failed_state["arrived"]
        assert failed_room["paused_at_seq"] is not None
        # Sibling aborted/failure rows: the failed q1 dispatch is failed, no late message from q1.
        msgs = get_messages(client, headers, rid)
        assert not any("retry-arrival" in m["content"] for m in msgs)
        assert failed_room["turn_count"] == 1
        assert dsh.started == 2 and len(dsh.ctxs) == 2  # blocking sync + first async only

        # Resume async from PAUSED_ERROR: budget check allows 1 unarrived + 1 Closer; only xiaoqi is dispatched.
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        assert dsh.started == 2 and len(dsh.ctxs) == 2  # already-arrived xiaoyu is NOT re-dispatched
        assert len(q1.ctxs) == 3  # failed attempt + retry arrival + closer sync turn
        msgs2 = get_messages(client, headers, rid)
        assert any(m["content"] == "retry-arrival-after-failure" for m in msgs2)
        assert any(m["content"] == "closer-after-retry" for m in msgs2)
        final_room = _room_row(settings, rid)
        final_state = json.loads(final_room["collab_state_json"])
        assert final_room["collab_mode"] == "sync" and final_room["status"] == "PAUSED_LIMIT"
        assert final_state["closer"] == "xiaoqi" and final_state["awaiting_closer"] is False
        assert final_state["arrived"]["xiaoyu"]["seq"] == 3 and final_state["arrived"]["xiaoqi"]["seq"] == 4
        assert final_room["turn_count"] == 3
        assert final_room["active_speaker"] is None and final_state["active_speakers"] == []
        # xiaoyu cursor still 4; never jumps to 6/7/8 without seeing xiaoqi's later outputs.
        assert _state(settings, rid)["last_delivered_seq"]["xiaoyu"] == 3
        closer_ctx = q1.ctxs[2]
        # Retry ran in bootstrap mode after seeing xiaoyu's seq3, so its cursor is its own seq4;
        # the Closer sync turn must still carry awaiting_closer + the newer Barrier system line (seq5).
        assert closer_ctx.collab_state.get("awaiting_closer") is True and closer_ctx.last_delivered_seq == 4


def test_async_failure_cancels_still_blocked_sibling_zero_orphans(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "sibling", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        rid = _prepare_paused_async_room(client, headers, q1, dsh, max_turns=5)
        release_qi = threading.Event()
        release_yu = threading.Event()  # never released: must be cancelled by q1 failure
        dsh.steps.append(Gated(make_result("xiaoyu", "should-never-commit", kind="proposal"), release_yu))
        q1.steps.append(Gated(AdapterError("boom while sibling running"), release_qi))
        assert _enable_async(client, headers, rid).status_code == 200
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6)
        release_qi.set()
        wait_room(client, headers, rid, status="PAUSED_ERROR", timeout=8)
        assert dsh.cancel_calls >= 1
        wait_for(lambda: dsh.task_cancelled >= 1, timeout=5, message="sibling task was not cancelled/awaited")
        rows = _dispatch_rows(settings, rid)
        latest = sorted(rows, key=lambda r: r["created_at"])[-2:]
        assert {r["agent"]: r["status"] for r in latest} == {"xiaoqi": "failed", "xiaoyu": "aborted"}
        room = _room_row(settings, rid)
        state = json.loads(room["collab_state_json"])
        assert room["status"] == "PAUSED_ERROR" and room["active_speaker"] is None
        assert state["active_speakers"] == [] and state["arrived"] == {}
        assert not any(m["content"] == "should-never-commit" for m in get_messages(client, headers, rid))
        assert not service_has_pending_slots(client, rid)


def service_has_pending_slots(client, rid: str) -> bool:
    service = client.app.state.service
    return any(not task.done() for _a, _d, task in service._slot_entries(rid))


def test_async_needs_owner_input_cancels_sibling_and_preserves_arrived(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "needinput", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        rid = _prepare_paused_async_room(client, headers, q1, dsh, max_turns=5)
        release_yu = threading.Event()
        release_qi = threading.Event()  # never released: sibling must be aborted
        dsh.steps.append(Gated(make_result("xiaoyu", "need-owner-guidance", kind="proposal", needs_owner_input=True, owner_question="请主人选择方案"), release_yu))
        q1.steps.append(Gated(make_result("xiaoqi", "blocked-sibling", kind="review"), release_qi))
        assert _enable_async(client, headers, rid).status_code == 200
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6)
        release_yu.set()
        wait_room(client, headers, rid, status="PAUSED_NEEDS_OWNER_INPUT", timeout=8)
        assert q1.cancel_calls >= 1
        wait_for(lambda: q1.task_cancelled >= 1, timeout=5, message="q1 sibling was not cancelled after needs_owner_input")
        room = get_room(client, headers, rid)["room"]
        assert room["waiting_for_owner"] is True and room["owner_input_asker"] == "xiaoyu"
        assert room["owner_question"] == "请主人选择方案"
        assert room["active_speaker"] is None and room["active_speakers"] == []
        state = json.loads(_room_row(settings, rid)["collab_state_json"])
        assert state["active_speakers"] == [] and state["arrived"] == {}
        msgs = get_messages(client, headers, rid)
        assert any(m["content"] == "need-owner-guidance" for m in msgs)
        assert not any(m["content"] == "blocked-sibling" for m in msgs)
        assert not service_has_pending_slots(client, rid)


def test_async_pause_after_first_arrival_resume_via_start_only_unarrived(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "pausemid", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        rid = _prepare_paused_async_room(client, headers, q1, dsh, max_turns=3)
        release_yu, release_qi = threading.Event(), threading.Event()
        dsh.steps.append(Gated(make_result("xiaoyu", "mid-arrived-xiaoyu", kind="proposal"), release_yu))
        q1.steps.append(Gated(make_result("xiaoqi", "must-be-cancelled-mid", kind="review"), release_qi))
        assert _enable_async(client, headers, rid, auto_dispatch=True).status_code == 200
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6)
        release_yu.set()
        wait_for(lambda: any(m["content"] == "mid-arrived-xiaoyu" for m in get_messages(client, headers, rid)), timeout=6)
        mid_state = json.loads(_room_row(settings, rid)["collab_state_json"])
        assert mid_state["arrived"]["xiaoyu"]["seq"] == 3 and mid_state["active_speakers"] == ["xiaoqi"]
        paused = client.post(f"/api/rooms/{rid}/pause", headers=headers["owner"], json={"reason": "pause mid async"})
        assert paused.status_code == 200, paused.text
        wait_room(client, headers, rid, status="PAUSED_BY_OWNER", timeout=6)
        wait_for(lambda: q1.task_cancelled >= 1, timeout=5, message="q1 was not cancelled by pause")
        paused_state = json.loads(_room_row(settings, rid)["collab_state_json"])
        paused_row = _room_row(settings, rid)
        assert paused_row["collab_mode"] == "async_window" and paused_row["active_speaker"] is None
        assert paused_state["active_speakers"] == [] and paused_state["arrived"]["xiaoyu"]["seq"] == 3
        assert paused_state["window_id"] == "W-1"
        assert not any(m["content"] == "must-be-cancelled-mid" for m in get_messages(client, headers, rid))
        # Resume via /start: only the unarrived q1 lane is dispatched; xiaoyu is not re-run.
        q1.steps.extend([
            make_result("xiaoqi", "q1-after-pause-resume", kind="review"),
            make_result("xiaoqi", "closer-after-pause-resume", kind="review"),
        ])
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        assert len(dsh.ctxs) == 2  # blocking sync + first async; never re-dispatched after resume
        assert len(q1.ctxs) == 3  # cancelled first + retry arrival + closer
        msgs = get_messages(client, headers, rid)
        assert not any(m["content"] == "must-be-cancelled-mid" for m in msgs)
        assert any(m["content"] == "q1-after-pause-resume" for m in msgs)
        assert any(m["content"] == "closer-after-pause-resume" for m in msgs)
        final_state = json.loads(_room_row(settings, rid)["collab_state_json"])
        assert final_state["arrived"]["xiaoyu"]["seq"] == 3 and final_state["arrived"]["xiaoqi"]["seq"] == 4
        assert final_state["closer"] == "xiaoqi" and final_state["awaiting_closer"] is False
        assert final_state["active_speakers"] == [] and _room_row(settings, rid)["active_speaker"] is None


def test_async_last_arrival_hits_limit_paaused_limit_extend_wakes_closer_once(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "limitcloser", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        rid = _prepare_paused_async_room(client, headers, q1, dsh, max_turns=3)
        release_yu, release_qi = threading.Event(), threading.Event()
        dsh.steps.append(Gated(make_result("xiaoyu", "limit-first-arrival", kind="proposal"), release_yu))
        q1.steps.extend([
            Gated(make_result("xiaoqi", "limit-last-arrival", kind="review"), release_qi),
            make_result("xiaoqi", "closer-woken-by-extend", kind="review"),
        ])
        assert _enable_async(client, headers, rid, auto_dispatch=True).status_code == 200
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6)
        # Simulate the documented edge where last arrival exactly consumes the final budget:
        # after opening (budget was valid), tighten max_turns to 2 before commits.
        con = sqlite3.connect(str(settings.db_path)); con.execute("UPDATE rooms SET max_turns=2 WHERE id=?", (rid,)); con.commit(); con.close()
        release_yu.set()
        wait_for(lambda: any(m["content"] == "limit-first-arrival" for m in get_messages(client, headers, rid)), timeout=6)
        release_qi.set()
        wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        room = _room_row(settings, rid)
        state = json.loads(room["collab_state_json"])
        assert room["collab_mode"] == "sync" and room["status"] == "PAUSED_LIMIT"
        assert state["closer"] == "xiaoqi" and state["awaiting_closer"] is True
        assert state["arrived"]["xiaoyu"]["seq"] == 3 and state["arrived"]["xiaoqi"]["seq"] == 4
        assert state["active_speakers"] == [] and len(q1.ctxs) == 1  # Closer NOT dispatched yet while PAUSED_LIMIT
        assert room["next_speaker"] == "xiaoqi" and room["active_speaker"] is None
        # /extend(auto_resume=True) must honor the one-shot closer exception and auto-wake q1.
        ext = client.post(f"/api/rooms/{rid}/extend", headers=headers["owner"], json={"add_turns": 1, "auto_resume": True})
        assert ext.status_code == 200, ext.text
        wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        assert len(q1.ctxs) == 2  # closer woken exactly once
        assert len(dsh.ctxs) == 2
        closer_ctx = q1.ctxs[1]
        assert closer_ctx.collab_mode == "sync" and closer_ctx.collab_state.get("awaiting_closer") is True
        assert closer_ctx.collab_state.get("closer") == "xiaoqi"
        assert any(m["content"] == "closer-woken-by-extend" for m in get_messages(client, headers, rid))
        final_state = json.loads(_room_row(settings, rid)["collab_state_json"])
        assert final_state["awaiting_closer"] is False and final_state["closer"] == "xiaoqi"
        assert _room_row(settings, rid)["turn_count"] == 3
        assert not service_has_pending_slots(client, rid)


def test_owner_interjection_in_async_cancels_both_and_redispatches_unarrived(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "interject", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        rid = _prepare_paused_async_room(client, headers, q1, dsh, max_turns=3)
        release_yu, release_qi = threading.Event(), threading.Event()
        dsh.steps.append(Gated(make_result("xiaoyu", "cancelled-by-owner", kind="proposal"), release_yu))
        q1.steps.append(Gated(make_result("xiaoqi", "cancelled-by-owner-q1", kind="review"), release_qi))
        assert _enable_async(client, headers, rid, auto_dispatch=True).status_code == 200
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6)
        # New steps for the re-dispatch after owner interjection (old gated tasks get cancelled).
        q1.steps.extend([
            make_result("xiaoqi", "redispatch-after-owner-q1", kind="review"),
            make_result("xiaoqi", "closer-after-owner-interjection", kind="review"),
        ])
        dsh.steps.extend([
            make_result("xiaoyu", "redispatch-after-owner-yu", kind="proposal"),
            make_result("xiaoyu", "closer-after-owner-interjection-yu", kind="proposal"),
        ])
        posted = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "主人新指令：请按新范围重新并行"},
        )
        assert posted.status_code == 200, posted.text
        wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        wait_for(lambda: q1.task_cancelled >= 1 and dsh.task_cancelled >= 1, timeout=5,
                 message="owner interjection did not cancel both old async slots")
        # Old gated slots must never have committed; both unarrived lanes were re-dispatched with new context.
        # Blocking sync + old async pair + re-dispatched pair + exactly one auto-woken Closer.
        assert len(dsh.ctxs) + len(q1.ctxs) == 6 and len(dsh.ctxs) >= 3 and len(q1.ctxs) >= 2
        new_yu_ctx = dsh.ctxs[2]
        new_qi_ctx = q1.ctxs[1]
        assert any(m["content"].startswith("主人新指令") for m in new_yu_ctx.messages)
        assert any(m["content"].startswith("主人新指令") for m in new_qi_ctx.messages)
        msgs = get_messages(client, headers, rid)
        assert not any("cancelled-by-owner" in m["content"] for m in msgs)
        assert any(m["content"] == "redispatch-after-owner-yu" for m in msgs)
        assert any(m["content"] == "redispatch-after-owner-q1" for m in msgs)
        assert any(m["content"].startswith("closer-after-owner-interjection") for m in msgs)
        assert any(a["event_type"] == "owner_interjection" for a in _audits(settings, rid))
        final_state = json.loads(_room_row(settings, rid)["collab_state_json"])
        assert final_state["active_speakers"] == [] and final_state["awaiting_closer"] is False
        assert len(final_state["arrived"]) == 2
        assert not service_has_pending_slots(client, rid)


def test_delete_async_room_with_inflight_slots_cancels_both_zero_orphans(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "deleteasync", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        rid = _prepare_paused_async_room(client, headers, q1, dsh, max_turns=6)
        release_yu, release_qi = threading.Event(), threading.Event()
        dsh.steps.append(Gated(make_result("xiaoyu", "delete-late-yu", kind="proposal"), release_yu))
        q1.steps.append(Gated(make_result("xiaoqi", "delete-late-q1", kind="review"), release_qi))
        assert _enable_async(client, headers, rid, auto_dispatch=True).status_code == 200
        wait_for(lambda: len(q1.ctxs) == 1 and len(dsh.ctxs) == 2, timeout=6)
        # Without force -> 409 because slots are in flight.
        assert client.delete(f"/api/rooms/{rid}", headers=headers["owner"]).status_code == 409
        deleted = client.delete(f"/api/rooms/{rid}", headers=headers["owner"], params={"force": "true"})
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True
        assert q1.cancel_calls >= 1 and dsh.cancel_calls >= 1
        wait_for(lambda: q1.task_cancelled >= 1 and dsh.task_cancelled >= 1, timeout=5,
                 message="forced delete did not cancel/await both async slots")
        assert client.app.state.service._slot_entries(rid) == []
        assert client.get(f"/api/rooms/{rid}", headers=headers["owner"]).status_code == 404


def _write_closing_handoff(ws: Path, hid: str, ref_rel: str, digest: str) -> dict:
    handoff = {
        "schema_version": "0.2", "hid": hid, "revision": 1, "type": "closing",
        "from": "xiaoyu", "to": "xiaoqi", "wp_id": None, "scope": "结案双签测试",
        "done": ["完成交付"], "remaining": ["等待小七复核双签"], "request": "finish",
        "refs": [ref_rel], "ref_hashes": {ref_rel: digest}, "acceptance": ["全部校验通过"],
        "due_turn": 6, "barrier": None, "status": "OPEN",
        "reject_counts": {"defect": 0, "dispute": 0},
    }
    hp = ws / "handoffs" / f"{hid}.json"
    hp.parent.mkdir(parents=True, exist_ok=True)
    hp.write_text(json.dumps(handoff, ensure_ascii=False, indent=2), encoding="utf-8")
    return handoff


def test_gate_auto_downgrade_stale_approved_done_and_manual_409_audit(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "gatedowngrade", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(client, headers, title="STALE 自动降级", room_type="task", max_turns=2, starter="xiaoyu",
                              adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless", auto_start=False)
        rid = created["room"]["id"]
        ws = settings.rooms_dir / rid / "workspace"
        ref_dir = ws / "deliverables"; ref_dir.mkdir(parents=True, exist_ok=True)
        ref_file = ref_dir / "out.md"
        ref_file.write_text("v1-signed-delivery\n", encoding="utf-8")
        hpath = ws / "handoffs" / "H-xiaoyu-002.json"
        handoff = _write_closing_handoff(ws, "H-xiaoyu-002", "deliverables/out.md", compute_sha256(ref_file))
        handoff_before = hpath.read_bytes()
        q1.steps.append(make_result("xiaoqi", "approve-after-stale-edit", kind="approved_done",
                                    on_call=lambda _ctx: ref_file.write_text("v2-tampered-after-ready\n", encoding="utf-8")))
        dsh.steps.append(make_result("xiaoyu", "ready-for-closing", kind="ready_to_finish", refs=["deliverables/out.md"]))
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        data = get_room(client, headers, rid)
        room = data["room"]
        assert room["status"] == "PAUSED_LIMIT" and room["turn_count"] == 2 and data["latest_report"]["final_status"] == "PAUSED_LIMIT"
        msgs = get_messages(client, headers, rid)
        ready = next(m for m in msgs if m["kind"] == "ready_to_finish")
        downgraded = next(m for m in msgs if m["sender"] == "xiaoqi")
        assert downgraded["kind"] == "review" and downgraded["reply_to"] == ready["msg_id"]
        assert "STALE_REF" in downgraded["content"] and "H-xiaoyu-002" in downgraded["content"]
        assert "已自动降级为 review" in downgraded["content"]
        assert not any(m["kind"] == "approved_done" for m in msgs)
        assert not any(m["kind"] == "report" and "COMPLETED" in m["content"] for m in msgs)
        # Handoff file itself was never rewritten by the gate; audit and last_gate_result recorded.
        assert hpath.read_bytes() == handoff_before
        g_audits = _audits(settings, rid, "protocol_gate_blocked")
        assert len(g_audits) == 1
        payload = g_audits[0]["payload"]
        assert "STALE_REF" in payload["error_codes"] and "H-xiaoyu-002" in payload["stale_hids"]
        state = json.loads(_room_row(settings, rid)["collab_state_json"])
        assert state["last_gate_result"]["ok"] is False and "STALE_REF" in state["last_gate_result"]["error_codes"]
        comp = _audits(settings, rid, "dispatch_completed")[-1]["payload"]
        assert "protocol_gate_blocked" in comp["backend_note"] and "STALE_REF" in comp["backend_note"]
        assert room["collab_state"]["last_gate_result"]["has_protocol_files"] is True
        # Room stages not falsely approved.
        stages = client.get(f"/api/rooms/{rid}/stages", headers=headers["owner"]).json()["stages"]
        assert stages[0]["approved_msg_id"] is None and stages[0]["completed_at"] is None

    # Manual / API approved_done: stale -> 409 + independent audit, no message/turn mutation; then repair -> COMPLETED.
    with open_hub(tmp_path / "gatemanual", overrides={}) as (client, _t, headers, settings):
        created = create_room(client, headers, title="手动 STALE 拦截", room_type="task", max_turns=6, starter="xiaoyu",
                              adapter_xiaoqi="manual", adapter_xiaoyu="manual", auto_start=False)
        rid = created["room"]["id"]
        ws = settings.rooms_dir / rid / "workspace"
        ref_dir = ws / "deliverables"; ref_dir.mkdir(parents=True, exist_ok=True)
        ref_file = ref_dir / "out.md"
        ref_file.write_text("manual-v1\n", encoding="utf-8")
        _write_closing_handoff(ws, "H-xiaoyu-002", "deliverables/out.md", compute_sha256(ref_file))
        start_room(client, headers, rid)
        r_ready = client.post(f"/api/rooms/{rid}/messages", headers=headers["xiaoyu"],
                              json={"kind": "ready_to_finish", "content": "请小七双签结案", "refs": ["deliverables/out.md"]})
        assert r_ready.status_code == 200, r_ready.text
        ready_id = r_ready.json()["message"]["msg_id"]
        # ready_to_finish observation refreshed last_gate_result (ok True).
        st_obs = json.loads(_room_row(settings, rid)["collab_state_json"])
        # ready_to_finish only observes the full workspace validator (non-blocking); this minimal
        # protocol workspace has handoffs so has_protocol_files must be recorded truthfully.
        assert st_obs["last_gate_result"]["has_protocol_files"] is True and st_obs["last_gate_result"]["checked_at"]
        before_msgs = get_messages(client, headers, rid)
        before_room = _room_row(settings, rid)
        ref_file.write_text("manual-v2-tampered\n", encoding="utf-8")
        blocked = client.post(f"/api/rooms/{rid}/messages", headers=headers["xiaoqi"],
                              json={"kind": "approved_done", "content": "同意结案", "reply_to": ready_id})
        assert blocked.status_code == 409, blocked.text
        assert "STALE_REF" in blocked.text and "H-xiaoyu-002" in blocked.text
        assert get_messages(client, headers, rid) == before_msgs
        after_room = _room_row(settings, rid)
        assert after_room["turn_count"] == before_room["turn_count"] and after_room["status"] == "RUNNING"
        g_audits = _audits(settings, rid, "protocol_gate_blocked")
        assert len(g_audits) == 1 and "STALE_REF" in g_audits[0]["payload"]["error_codes"]
        st_blocked = json.loads(after_room["collab_state_json"])
        assert st_blocked["last_gate_result"]["ok"] is False
        # Restore signed content -> manual approval succeeds and completes the room.
        ref_file.write_text("manual-v1\n", encoding="utf-8")
        ok = client.post(f"/api/rooms/{rid}/messages", headers=headers["xiaoqi"],
                         json={"kind": "approved_done", "content": "已恢复签名，同意结案", "reply_to": ready_id})
        assert ok.status_code == 200, ok.text
        assert ok.json()["room"]["status"] == "COMPLETED"
        assert _audits(settings, rid, "protocol_gate_blocked") == g_audits  # no new block
        assert any(m["kind"] == "approved_done" for m in get_messages(client, headers, rid))


def test_ownership_manifest_intersection_applied_to_effective_write_scope(tmp_path):
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(tmp_path / "ownership", overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(client, headers, title="ownership 写白名单", room_type="chat", burst_limit=1, max_turns=0,
                              starter="xiaoqi", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
                              write_scope=["@workspace"], auto_start=False)
        rid = created["room"]["id"]
        ws = settings.rooms_dir / rid / "workspace"; ws.mkdir(parents=True, exist_ok=True)
        manifest = {
            "schema_version": "0.2",
            "single_writer": True,
            "lease_enabled": False,
            "integrator": "xiaoqi",
            "paths": [
                {"pattern": "scripts/**", "owner": "xiaoqi", "mode": "single-writer"},
                {"pattern": "tests/**", "owner": "xiaoqi", "mode": "single-writer"},
                {"pattern": "board/xiaoqi.json", "owner": "xiaoqi", "mode": "single-writer"},
                {"pattern": "board/xiaoyu.json", "owner": "xiaoyu", "mode": "single-writer"},
                {"pattern": "evidence/xiaoqi_*", "owner": "xiaoqi", "mode": "single-writer"},
                {"pattern": "evidence/xiaoyu_*", "owner": "xiaoyu", "mode": "single-writer"},
                {"pattern": "evidence/barrier_B-001_report.md", "owner": "Barrier Closer (tie: xiaoqi)", "mode": "single-writer"},
                {"pattern": "handoffs/H-<from>-*", "owner": "from", "mode": "single-writer"},
                {"pattern": "handoffs/H-<from>-*.resp.json", "owner": "to", "mode": "single-writer"},
                {"pattern": "deliverables/**", "owner": "按 WP owner", "mode": "single-writer"},
                {"pattern": "proposal_sync_async_v0.1.md", "owner": "xiaoyu", "mode": "immutable"},
                {"pattern": "review_xiaoqi_sync_async_v0.1.md", "owner": "xiaoyu", "mode": "immutable"},
                {"pattern": "proposal_sync_async_v0.2.md", "owner": "xiaoyu", "mode": "single-writer"},
                {"pattern": "schemas/**", "owner": "xiaoyu", "mode": "single-writer"},
                {"pattern": "fixtures/**", "owner": "xiaoyu", "mode": "single-writer"},
            ],
        }
        (ws / "ownership_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        # Create board xiaoyu to exercise deliverables/** WP-owner resolution.
        (ws / "board").mkdir(exist_ok=True)
        (ws / "board" / "xiaoyu.json").write_text(json.dumps({
            "agent": "xiaoyu", "wps": [{"id": "WP-1", "owner": "xiaoyu", "outputs": ["deliverables/out.md"]}]
        }), encoding="utf-8")
        ws_abs = str(ws.resolve())
        app = client.post(f"/api/rooms/{rid}/approvals", headers=headers["owner"], json={"scope": ["@workspace"], "ttl_sec": 600})
        assert app.status_code == 200, app.text
        q1.steps.append(make_result("xiaoqi", "xiaoqi-manifest-turn", kind="chat"))
        dsh.steps.append(make_result("xiaoyu", "xiaoyu-manifest-turn", kind="chat"))
        start_room(client, headers, rid)
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda r, _d: r["waiting_for_owner"] and len(q1.ctxs) == 1)
        qi_scope = q1.ctxs[0].effective_write_scope
        assert q1.ctxs[0].permission_mode == "workspace_rw"
        assert qi_scope, "expected ownership manifest rules to grant xiaoqi some writable paths"
        assert all("windows\\system32" not in p.lower() for p in qi_scope)
        qi_norm = [p.replace("/", "\\").lower() for p in qi_scope]
        # xiaoqi owns scripts/tests/board/xiaoqi/evidence/xiaoqi_*; never immutable or xiaoyu-owned or .resp of own request.
        assert any(p.endswith("\\scripts") for p in qi_norm)
        assert any(p.endswith("\\tests") for p in qi_norm)
        assert any(p.endswith("\\board\\xiaoqi.json") for p in qi_norm)
        assert not any(p == ws_abs.lower() for p in qi_norm)  # never widened to whole workspace
        assert not any("proposal_sync_async_v0.1.md" in p or "review_xiaoqi_sync_async_v0.1.md" in p for p in qi_norm)
        assert not any("board\\xiaoyu.json" in p for p in qi_norm)
        assert any("evidence\\barrier_b-001_report.md" in p for p in qi_norm)  # integrator/closer fallback
        assert any("handoffs\\h-xiaoqi-" in p for p in qi_norm)  # own handoff requests
        # Second wave to xiaoyu.
        r = client.post(f"/api/rooms/{rid}/messages", headers=headers["owner"], json={"kind": "chat", "content": "轮到小雨", "mentions": ["xiaoyu"]})
        assert r.status_code == 200, r.text
        wait_room(client, headers, rid, status="RUNNING",
                  predicate=lambda rm, _d: rm["waiting_for_owner"] and len(dsh.ctxs) == 1)
        yu_scope = dsh.ctxs[0].effective_write_scope
        assert dsh.ctxs[0].permission_mode == "workspace_rw" and yu_scope
        yu_norm = [p.replace("/", "\\").lower() for p in yu_scope]
        assert any("proposal_sync_async_v0.2.md" in p for p in yu_norm)
        assert any("schemas" in p for p in yu_norm) and any("fixtures" in p for p in yu_norm)
        assert any("board\\xiaoyu.json" in p for p in yu_norm)
        assert any("evidence\\xiaoyu_" in p for p in yu_norm)
        assert any("deliverables\\out.md" in p for p in yu_norm)
        assert not any("proposal_sync_async_v0.1.md" in p or "review_xiaoqi_sync_async_v0.1.md" in p for p in yu_norm)
        assert not any("scripts" in p or "tests" in p or "board\\xiaoqi.json" in p for p in yu_norm)
        # xiaoyu legitimately owns responses to xiaoqi's handoffs (H-xiaoqi-*.resp.json); no need to ban that prefix here.


def test_async_startup_recovery_clears_active_speakers_preserves_arrived(tmp_path):
    root = tmp_path / "recover_async"
    q1 = LaneAdapter("antigravity_q1", "xiaoqi")
    dsh = LaneAdapter("headless", "xiaoyu")
    with open_hub(root, overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        created = create_room(client, headers, title="async recovery", room_type="task", max_turns=8, starter="xiaoyu",
                              adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless", auto_start=False)
        rid = created["room"]["id"]
        now = "2026-12-27T13:00:00+08:00"
        con = sqlite3.connect(str(settings.db_path))
        con.execute(
            "UPDATE rooms SET status='RUNNING', collab_mode='async_window', collab_state_json=?, active_speaker=NULL, expected_seq=3 WHERE id=?",
            (json.dumps({"window_seq": 1, "window_id": "W-1", "barrier_id": "B-001", "integrator": "xiaoqi",
                         "required_agents": ["xiaoqi", "xiaoyu"], "active_speakers": ["xiaoqi", "xiaoyu"],
                         "arrived": {"xiaoyu": {"seq": 2, "ts": now, "turn_no": 1}},
                         "closer": None, "awaiting_closer": False, "opened_at": now, "closed_at": None,
                         "last_gate_result": None}), rid),
        )
        con.execute(
            """INSERT INTO dispatches(id,room_id,turn_no,agent,adapter,trigger_session_id,expected_seq,window_id,idempotency_key,
               status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            ("disp-async-recover", rid, 2, "xiaoqi", "antigravity_q1", None, 3, "W-1", "idem-async-recover", "running", now),
        )
        con.commit(); con.close()
    with open_hub(root, overrides={("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}) as (client, _t, headers, settings):
        room = get_room(client, headers, rid)["room"]
        assert room["status"] == "PAUSED_ERROR" and room["active_speaker"] is None and room["active_speakers"] == []
        assert room["collab_mode"] == "async_window"
        state = json.loads(_room_row(settings, rid)["collab_state_json"])
        assert state["active_speakers"] == [] and state["arrived"]["xiaoyu"]["seq"] == 2
        rows = _dispatch_rows(settings, rid)
        row = next(r for r in rows if r["id"] == "disp-async-recover")
        assert row["status"] == "aborted" and "server restart" in (row["error"] or "")


def test_headless_forwards_collab_mode_and_closer_state_into_prompt(tmp_path):
    adapter = HeadlessCliAdapter(
        api_key="test-key-collab", dsh_home=tmp_path / "dsh_home", rooms_dir=tmp_path / "rooms",
        command=["python", "not-run-in-this-unit-test.py"],
    )
    messages = [
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd", "content": "并行开始", "stage": 1},
    ]
    room = {"id": "R-20261227-01", "title": "headless collab", "room_type": "task", "current_stage": 1, "max_turns": 6}
    ctx_async = DispatchContext(
        dispatch_id="d-async", room_id="R-20261227-01", room=room, messages=messages,
        agent="xiaoyu", other_agent="xiaoqi", turn_no=1, timeout_sec=5.0, trigger_session_id=None,
        workspace_dir=tmp_path / "ws", current_stage=1, effective_write_scope=[],
        collab_mode="async_window",
        collab_state={"window_id": "W-7", "barrier_id": "B-777", "integrator": "xiaoqi",
                      "required_agents": ["xiaoqi", "xiaoyu"], "arrived": {}, "closer": None, "awaiting_closer": False},
    )
    res_async = adapter._build_prompt_result(ctx_async)
    assert "当前处于异步并行窗口" in res_async.prompt and "W-7" in res_async.prompt and "B-777" in res_async.prompt
    assert "禁止输出 `ready_to_finish`" in res_async.prompt or "禁止" in res_async.prompt
    ctx_closer = DispatchContext(
        dispatch_id="d-closer", room_id="R-20261227-01", room=room, messages=messages,
        agent="xiaoyu", other_agent="xiaoqi", turn_no=2, timeout_sec=5.0, trigger_session_id="xiaoyu-sess",
        last_delivered_seq=1, workspace_dir=tmp_path / "ws", current_stage=1,
        collab_mode="sync",
        collab_state={"window_id": None, "barrier_id": "B-777", "integrator": "xiaoqi",
                      "required_agents": ["xiaoqi", "xiaoyu"], "arrived": {"xiaoyu": {"seq": 2}},
                      "closer": "xiaoyu", "awaiting_closer": True},
    )
    res_closer = adapter._build_prompt_result(ctx_closer)
    assert "汇合：你是最后一棒（Closer）" in res_closer.prompt and "B-777" in res_closer.prompt
    # Internal fields such as sync_dispatch_once must never leak into prompt.
    ctx_async.collab_state["sync_dispatch_once"] = True
    ctx_async.collab_state["secret_token"] = "must-not-leak"
    res_clean = adapter._build_prompt_result(ctx_async)
    assert "must-not-leak" not in res_clean.prompt and "sync_dispatch_once" not in res_clean.prompt
