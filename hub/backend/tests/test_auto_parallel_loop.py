"""T-20261227-12 Stage B: SYNC <-> auto-parallel loop, atomic open, gates & invalidation tests."""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import threading
from typing import Any

from backend.adapters import AdapterError, BaseAdapter, DispatchContext, DispatchResult

from conftest import create_room, get_messages, get_room, open_hub, start_room, wait_for, wait_room


class Gated:
    def __init__(self, step: Any, release: threading.Event):
        self.step = step
        self.release = release


class LaneAdapter(BaseAdapter):
    """Deterministic scripted adapter: function/gated/exception/result per dispatch."""

    def __init__(self, name: str, agent: str, steps: list[Any] | None = None):
        self.name = name
        self.agent = agent
        self.steps: list[Any] = list(steps or [])
        self.ctxs: list[DispatchContext] = []
        self.started = 0
        self.task_cancelled = 0
        self.cancel_calls = 0
        self.closed: list[tuple[str, str]] = []

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.ctxs.append(ctx)
        self.started += 1
        step = self.steps.pop(0) if self.steps else None
        if step is None:
            raise AdapterError(f"no scripted step for {self.agent}")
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
    reply_to: str | None = None,
    parallel_spec: dict[str, Any] | None = None,
    session_id: str | None = None,
):
    def _fn(ctx: DispatchContext) -> DispatchResult:
        use_kind = kind or ("review" if agent == "xiaoqi" else "proposal")
        rt = reply_to
        if use_kind == "approved_done":
            ready = [
                m for m in ctx.messages
                if m.get("kind") == "ready_to_finish"
                and int(m.get("stage") or 1) == int(ctx.current_stage or 1)
            ]
            assert ready, "approved_done requires ready_to_finish in current stage"
            rt = ready[-1]["msg_id"]
        elif use_kind == "approve_parallel":
            ready = [
                m for m in ctx.messages
                if m.get("kind") == "ready_to_parallel"
                and int(m.get("stage") or 1) == int(ctx.current_stage or 1)
            ]
            assert ready, "approve_parallel requires ready_to_parallel in current stage"
            rt = ready[-1]["msg_id"]
        sid = session_id or f"{agent}-auto-session"
        meta: dict[str, Any] = {
            "mode": "persistent",
            "stage": int(ctx.current_stage or 1),
            "invalidated": False,
            "archived": False,
        }
        if agent == "xiaoqi":
            meta.update({"model": "flash", "resolved_model": "gemini-4-hydrogen-tiered-high"})
        if ctx.trigger_session_id and isinstance(ctx.last_delivered_seq, int):
            context_mode = "incremental"
        elif ctx.context_cache_index_path is not None:
            context_mode = "bootstrap_indexed"
        else:
            context_mode = "full_legacy"
        return DispatchResult(
            kind=use_kind,
            content=content,
            mentions=["xiaoyu"] if agent == "xiaoqi" else ["xiaoqi"],
            reply_to=rt if kind is None or use_kind == kind else rt,
            refs=[],
            session_id=sid,
            runtime_backend=("antigravity_q1:flash" if agent == "xiaoqi" else "dsh-headless-cli"),
            backend_note="test",
            session_meta=meta,
            session_restarted=False,
            prompt_chars=120 if context_mode == "incremental" else 600,
            context_mode=context_mode,
            window_size=1,
            cache_latest_seq=int(ctx.context_cache_latest_seq or 0),
            resolved_model=("gemini-4-hydrogen-tiered-high" if agent == "xiaoqi" else ""),
            parallel_spec=dict(parallel_spec) if parallel_spec is not None and use_kind == "ready_to_parallel" else None,
        )

    return _fn


def _default_adapters():
    return LaneAdapter("antigravity_q1", "xiaoqi"), LaneAdapter("headless", "xiaoyu")


def _overrides(q1: LaneAdapter, dsh: LaneAdapter):
    return {("xiaoqi", "antigravity_q1"): q1, ("xiaoyu", "headless"): dsh}


def _enable_auto(client, headers, rid: str, enabled: bool = True):
    return client.post(
        f"/api/rooms/{rid}/auto-parallel",
        headers=headers["owner"],
        json={"enabled": enabled},
    )


def _rows(settings, table: str, rid: str) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path), timeout=5)
    con.row_factory = sqlite3.Row
    try:
        key = "id" if table == "rooms" else "room_id"
        return [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE {key}=?", (rid,)).fetchall()]
    finally:
        con.close()


def _audits(settings, rid: str, event_type: str) -> list[dict]:
    rows = _rows(settings, "audit_events", rid)
    out = []
    for r in rows:
        if r["event_type"] == event_type:
            out.append({**r, "payload": json.loads(r["payload_json"] or "{}")})
    return out


def _state(settings, rid: str) -> dict:
    row = _rows(settings, "rooms", rid)[0]
    return json.loads(row["adapter_state_json"] or "{}")


def _prepare_room(client, headers, *, max_turns: int = 16, starter: str = "xiaoyu", **overrides):
    return create_room(
        client, headers,
        title="T12 自动并行循环",
        room_type="task", task_mode="discuss", starter=starter, max_turns=max_turns,
        adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
        initial_prompt="请串行对齐后双签自动开启并行",
        auto_start=False,
        **overrides,
    )


def _service_slots(client, rid: str) -> list[tuple[str, str, Any]]:
    return client.app.state.service._slot_entries(rid)


# ---------------------------------------------------------------------------
# 1. Full SYNC -> dual-sign -> ASYNC W-1 -> SYNC -> W-2 -> COMPLETED loop
# ---------------------------------------------------------------------------
def test_auto_parallel_full_two_window_loop_and_finish(tmp_path):
    q1, dsh = _default_adapters()
    with open_hub(tmp_path / "autoloop", overrides=_overrides(q1, dsh)) as (client, _t, headers, settings):
        created = _prepare_room(client, headers, max_turns=16)
        rid = created["room"]["id"]
        assert created["room"]["auto_parallel_enabled"] is False
        assert _enable_auto(client, headers, rid, True).status_code == 200
        assert client.post(
            f"/api/rooms/{rid}/auto-parallel", headers=headers["owner"], json={"enabled": "yes"}
        ).status_code == 422
        assert client.post(
            f"/api/rooms/{rid}/auto-parallel", headers=headers["xiaoqi"], json={"enabled": True}
        ).status_code == 403
        enabled_room = get_room(client, headers, rid)["room"]
        assert enabled_room["auto_parallel_enabled"] is True
        assert enabled_room["collab_mode"] == "sync" and enabled_room["active_speakers"] == []
        assert len(q1.ctxs) == 0 and len(dsh.ctxs) == 0  # enabling policy never cold-starts parallel

        release_yu1, release_qi1 = threading.Event(), threading.Event()
        release_closer1 = threading.Event()
        release_yu2, release_qi2 = threading.Event(), threading.Event()
        dsh.steps.extend([
            make_result("xiaoyu", "分工与写边界已对齐，申请开启 W-1", kind="ready_to_parallel",
                        parallel_spec={"required_agents": ["xiaoqi", "xiaoyu"], "integrator": "xiaoqi", "barrier_id": "B-101"}),
            Gated(make_result("xiaoyu", "W-1 小雨交付", kind="evidence"), release_yu1),
            make_result("xiaoyu", "申请开启 W-2", kind="ready_to_parallel",
                        parallel_spec={"required_agents": ["xiaoqi", "xiaoyu"], "integrator": "xiaoqi", "barrier_id": "B-102"}),
            Gated(make_result("xiaoyu", "W-2 小雨交付", kind="evidence"), release_yu2),
            make_result("xiaoyu", "W-2 联合验收通过", kind="review"),
            make_result("xiaoyu", "复核通过，批准结案", kind="approved_done"),
        ])
        q1.steps.extend([
            make_result("xiaoqi", "同意开启 W-1", kind="approve_parallel"),
            Gated(make_result("xiaoqi", "W-1 小七交付", kind="proposal"), release_qi1),
            Gated(make_result("xiaoqi", "W-1 联合验收通过，准备 W-2", kind="review"), release_closer1),
            make_result("xiaoqi", "同意开启 W-2", kind="approve_parallel"),
            Gated(make_result("xiaoqi", "W-2 小七交付", kind="proposal"), release_qi2),
            make_result("xiaoqi", "全部完成，申请结案", kind="ready_to_finish"),
        ])
        start_room(client, headers, rid)

        # W-1 auto-opened by dual-sign; both async slots start in parallel.
        wait_for(
            lambda: len(dsh.ctxs) >= 2 and len(q1.ctxs) >= 2
            and get_room(client, headers, rid)["room"]["collab_state"]["window_id"] == "W-1",
            timeout=8, message="W-1 async slots did not start",
        )
        w1_room = get_room(client, headers, rid)["room"]
        assert w1_room["collab_mode"] == "async_window"
        assert set(w1_room["active_speakers"]) == {"xiaoqi", "xiaoyu"}
        assert w1_room["collab_state"]["awaiting_closer"] is False
        assert w1_room["collab_state"]["pending_parallel"] is None
        w1_msgs = get_messages(client, headers, rid)
        ready1 = next(m for m in w1_msgs if m["kind"] == "ready_to_parallel" and m["content"].startswith("分工与写边界"))
        approve1 = next(m for m in w1_msgs if m["kind"] == "approve_parallel" and m["reply_to"] == ready1["msg_id"])
        sys1 = next(m for m in w1_msgs if m["kind"] == "system" and "双签通过，自动开启异步并行窗口 W-1" in m["content"])
        assert sys1["seq"] == approve1["seq"] + 1
        # Cursor correctness: approver cursor = approve seq; requester cursor = ready seq.
        yu_w1_ctx, qi_w1_ctx = dsh.ctxs[1], q1.ctxs[1]
        assert yu_w1_ctx.last_delivered_seq == ready1["seq"]
        assert qi_w1_ctx.last_delivered_seq == approve1["seq"]
        # Xiaoqi nail #1: trigger_session_id resolved from freshly merged approve state.
        assert yu_w1_ctx.trigger_session_id == "xiaoyu-auto-session"
        assert qi_w1_ctx.trigger_session_id == "xiaoqi-auto-session"
        assert yu_w1_ctx.auto_parallel_enabled is True and qi_w1_ctx.auto_parallel_enabled is True
        assert yu_w1_ctx.collab_mode == "async_window" and qi_w1_ctx.collab_mode == "async_window"
        assert yu_w1_ctx.collab_state.get("window_id") == "W-1"

        # Deliver W-1: xiaoyu first, xiaoqi last -> barrier closer = xiaoqi.
        release_yu1.set()
        wait_for(lambda: any(m["content"] == "W-1 小雨交付" for m in get_messages(client, headers, rid)), timeout=6)
        release_qi1.set()
        wait_for(
            lambda: any(m["kind"] == "system" and "Barrier B-101 已汇合（后到者 xiaoqi" in m["content"]
                        for m in get_messages(client, headers, rid)),
            timeout=6, message="W-1 barrier did not close",
        )
        assert get_room(client, headers, rid)["room"]["collab_mode"] == "sync"
        assert any(a["payload"].get("window_id") == "W-1" for a in _audits(settings, rid, "barrier_closed"))
        release_closer1.set()

        # Closer xiaoqi review -> xiaoyu ready W-2 -> xiaoqi approve -> auto W-2.
        wait_for(
            lambda: len(dsh.ctxs) >= 4 and len(q1.ctxs) >= 5
            and get_room(client, headers, rid)["room"]["collab_state"]["window_id"] == "W-2",
            timeout=8, message="W-2 async slots did not start",
        )
        w2_msgs = get_messages(client, headers, rid)
        ready2 = next(m for m in w2_msgs if m["kind"] == "ready_to_parallel" and m["content"].startswith("申请开启 W-2"))
        approve2 = next(m for m in w2_msgs if m["kind"] == "approve_parallel" and m["reply_to"] == ready2["msg_id"])
        assert approve2["seq"] == ready2["seq"] + 1
        assert any("双签通过，自动开启异步并行窗口 W-2" in m["content"] for m in w2_msgs)
        w2_room = get_room(client, headers, rid)["room"]
        assert w2_room["collab_mode"] == "async_window" and set(w2_room["active_speakers"]) == {"xiaoqi", "xiaoyu"}

        # Deliver W-2: xiaoqi first, xiaoyu last -> barrier closer = xiaoyu.
        release_qi2.set()
        wait_for(lambda: any(m["content"] == "W-2 小七交付" for m in get_messages(client, headers, rid)), timeout=6)
        release_yu2.set()
        wait_for(
            lambda: any(m["kind"] == "system" and "Barrier B-102 已汇合（后到者 xiaoyu" in m["content"]
                        for m in get_messages(client, headers, rid)),
            timeout=6, message="W-2 barrier did not close",
        )
        done = wait_room(client, headers, rid, status="COMPLETED", timeout=10)
        assert done["room"]["collab_mode"] == "sync"
        assert done["room"]["auto_parallel_enabled"] is True
        assert done["room"]["turn_count"] == 12
        assert done["latest_report"]["final_status"] == "COMPLETED"
        final_msgs = get_messages(client, headers, rid)
        assert not any(m["kind"] == "report" for m in final_msgs)
        assert done["room"]["expected_seq"] == final_msgs[-1]["seq"]
        assert [m["kind"] for m in final_msgs].count("ready_to_parallel") == 2
        assert [m["kind"] for m in final_msgs].count("approve_parallel") == 2
        assert sum(1 for m in final_msgs if m["kind"] == "system" and "双签通过，自动开启异步并行窗口" in m["content"]) == 2
        opened = _audits(settings, rid, "auto_parallel_window_opened")
        assert [a["payload"]["window_id"] for a in opened] == ["W-1", "W-2"]
        assert all(a["payload"]["source"] == "auto_dispatch" for a in opened)
        state = json.loads(_rows(settings, "rooms", rid)[0]["collab_state_json"])
        assert state["pending_parallel"] is None
        assert ready1["msg_id"] in state["consumed_parallel_ready_ids"]
        assert ready2["msg_id"] in state["consumed_parallel_ready_ids"]
        wait_for(lambda: not _service_slots(client, rid), timeout=4)
        ready_finish = next(m for m in final_msgs if m["kind"] == "ready_to_finish")
        final_state = _state(settings, rid)
        assert final_state["last_delivered_seq"]["xiaoyu"] == final_msgs[-1]["seq"]
        assert final_state["last_delivered_seq"]["xiaoqi"] == ready_finish["seq"]


# ---------------------------------------------------------------------------
# 2. Atomic-open race regression: no ghost slot / no missed async dispatch
# ---------------------------------------------------------------------------
def test_auto_parallel_atomic_open_no_ghost_slot_under_broadcast_trigger(tmp_path):
    q1, dsh = _default_adapters()
    with open_hub(tmp_path / "atomicrace", overrides=_overrides(q1, dsh)) as (client, _t, headers, settings):
        created = _prepare_room(client, headers, max_turns=5)
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        dsh.steps.extend([
            make_result("xiaoyu", "申请并行", kind="ready_to_parallel"),
            make_result("xiaoyu", "race-yu-done", kind="proposal"),
            make_result("xiaoyu", "race-yu-closer", kind="review"),
        ])
        q1.steps.extend([
            make_result("xiaoqi", "批准并行", kind="approve_parallel"),
            make_result("xiaoqi", "race-qi-done", kind="proposal"),
            make_result("xiaoqi", "race-qi-closer", kind="review"),
        ])
        service = client.app.state.service
        orig_broadcast = service.events.broadcast
        snapshot: dict[str, Any] = {}

        async def spy_broadcast(room_id, event):
            if (
                "checked" not in snapshot
                and event.get("event") == "message_created"
                and (event.get("message") or {}).get("kind") == "approve_parallel"
            ):
                snapshot["checked"] = True
                con = sqlite3.connect(str(settings.db_path), timeout=5)
                con.row_factory = sqlite3.Row
                try:
                    rows = [dict(r) for r in con.execute(
                        "SELECT id, agent, status, window_id FROM dispatches WHERE room_id=? AND window_id='W-1'",
                        (rid,),
                    ).fetchall()]
                    room_row = dict(con.execute("SELECT * FROM rooms WHERE id=?", (rid,)).fetchone())
                finally:
                    con.close()
                cstate = json.loads(room_row["collab_state_json"] or "{}")
                slot_ids = {did for _a, did, _t in service._slot_entries(rid)}
                snapshot["db_dispatch_ids"] = {r["id"] for r in rows}
                snapshot["db_agents"] = {r["agent"] for r in rows}
                snapshot["db_statuses"] = {r["status"] for r in rows}
                snapshot["slot_ids"] = slot_ids
                snapshot["active_speakers"] = cstate.get("active_speakers")
                snapshot["ensure_ret"] = service._ensure_dispatch(rid)
                snapshot["rows_after_ensure"] = [dict(r) for r in _rows(settings, "dispatches", rid) if r["window_id"] == "W-1"]
            return await orig_broadcast(room_id, event)

        service.events.broadcast = spy_broadcast
        try:
            start_room(client, headers, rid)
            wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=10)
        finally:
            service.events.broadcast = orig_broadcast

        assert snapshot.get("checked") is True
        assert snapshot["db_agents"] == {"xiaoqi", "xiaoyu"}
        assert snapshot["db_statuses"] <= {"pending", "running"}
        assert len(snapshot["db_dispatch_ids"]) == 2
        # Both async tasks already registered and sync slot already dropped before first broadcast.
        assert snapshot["slot_ids"] == snapshot["db_dispatch_ids"]
        assert sorted(snapshot["active_speakers"]) == ["xiaoqi", "xiaoyu"]
        # Re-entrant _ensure_dispatch at the earliest broadcast point is a pure no-op (no ghost/duplicate).
        assert snapshot["ensure_ret"] is None
        assert len(snapshot["rows_after_ensure"]) == 2
        msgs = get_messages(client, headers, rid)
        assert any(m["content"] == "race-yu-done" for m in msgs)
        assert any(m["content"] == "race-qi-done" for m in msgs)
        assert any(m["kind"] == "system" and "Barrier B-001 已汇合" in m["content"] for m in msgs)
        assert len(_audits(settings, rid, "auto_parallel_window_opened")) == 1
        assert len([r for r in _rows(settings, "dispatches", rid) if r["window_id"] == "W-1"]) == 2


# ---------------------------------------------------------------------------
# 3. Hub authoritative downgrade (policy disabled / chat room)
# ---------------------------------------------------------------------------
def test_auto_parallel_disabled_policy_hub_downgrades_and_chat_normalizes(tmp_path):
    q1, dsh = _default_adapters()
    with open_hub(tmp_path / "disabled", overrides=_overrides(q1, dsh)) as (client, _t, headers, settings):
        created = _prepare_room(client, headers, max_turns=2)
        rid = created["room"]["id"]
        dsh.steps.append(make_result("xiaoyu", "申请并行", kind="ready_to_parallel"))
        q1.steps.append(make_result("xiaoqi", "也申请并行", kind="ready_to_parallel"))
        start_room(client, headers, rid)
        done = wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "proposal", "proposal"]
        assert all("自动并行门禁拦截" in m["content"] for m in msgs[1:])
        assert done["room"]["collab_mode"] == "sync" and done["room"]["auto_parallel_enabled"] is False
        assert done["room"]["collab_state"]["window_id"] is None
        blocked = _audits(settings, rid, "auto_parallel_blocked")
        assert len(blocked) == 2 and all(a["payload"]["reason_code"] == "POLICY_DISABLED" for a in blocked)

    q1c, dshc = _default_adapters()
    with open_hub(tmp_path / "chatdisabled", overrides=_overrides(q1c, dshc)) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="chat auto parallel", room_type="chat", burst_limit=1, max_turns=0,
            starter="xiaoyu", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless", auto_start=False,
        )
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 409
        assert client.post(
            f"/api/rooms/{rid}/messages", headers=headers["xiaoyu"],
            json={"kind": "ready_to_parallel", "content": "聊天室不应出现并行双签"},
        ).status_code in (400, 409)
        dshc.steps.append(make_result("xiaoyu", "聊天室申请并行", kind="ready_to_parallel"))
        start_room(client, headers, rid)
        wait_for(lambda: get_room(client, headers, rid)["room"]["waiting_for_owner"], timeout=6)
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "chat"]
        assert get_room(client, headers, rid)["room"]["auto_parallel_enabled"] is False
        assert get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"] is None


# ---------------------------------------------------------------------------
# 4. Pending invalidation by new formal message and by owner interjection
# ---------------------------------------------------------------------------
def test_auto_parallel_pending_invalidated_by_formal_message_and_owner(tmp_path):
    q1, dsh = _default_adapters()
    with open_hub(tmp_path / "formal-inval", overrides=_overrides(q1, dsh)) as (client, _t, headers, settings):
        created = _prepare_room(client, headers, max_turns=3)
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        dsh.steps.extend([
            make_result("xiaoyu", "第一版并行申请", kind="ready_to_parallel"),
            make_result("xiaoyu", "过期批准（应降级）", kind="approve_parallel"),
        ])
        q1.steps.append(make_result("xiaoqi", "需先修改分工，暂不批准并行", kind="review"))
        start_room(client, headers, rid)
        done = wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "ready_to_parallel", "review", "review"]
        assert "自动并行门禁拦截" in msgs[-1]["content"] and "当前没有有效" in msgs[-1]["content"]
        assert done["room"]["collab_mode"] == "sync" and done["room"]["collab_state"]["pending_parallel"] is None
        assert not any(m["kind"] == "approve_parallel" for m in msgs)
        blocked = _audits(settings, rid, "auto_parallel_blocked")
        assert len(blocked) == 1 and blocked[0]["payload"]["reason_code"] == "NO_PENDING"
        assert _audits(settings, rid, "auto_parallel_window_opened") == []

    q1o, dsho = _default_adapters()
    with open_hub(tmp_path / "owner-inval", overrides=_overrides(q1o, dsho)) as (client, _t, headers, settings):
        created = _prepare_room(client, headers, max_turns=2)
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        release_gate = threading.Event()
        dsho.steps.append(make_result("xiaoyu", "等待主人确认的并行申请", kind="ready_to_parallel"))
        q1o.steps.extend([
            Gated(make_result("xiaoqi", "迟到的批准", kind="approve_parallel"), release_gate),
            make_result("xiaoqi", "收到主人新指示，重新串行对齐", kind="review"),
        ])
        start_room(client, headers, rid)
        wait_for(
            lambda: len(q1o.ctxs) == 1
            and get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"] is not None,
            timeout=6, message="pending_parallel/q1 approve dispatch did not start",
        )
        posted = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["owner"],
            json={"kind": "chat", "content": "主人新指令：先暂停并行计划，重新对齐"},
        )
        assert posted.status_code == 200, posted.text
        done = wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        release_gate.set()
        assert q1o.cancel_calls >= 1 and q1o.task_cancelled >= 1
        assert done["room"]["collab_mode"] == "sync"
        assert done["room"]["collab_state"]["pending_parallel"] is None
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "ready_to_parallel", "chat", "review"]
        assert not any(m["kind"] == "approve_parallel" for m in msgs)
        assert any("主人新指令" in m["content"] for m in msgs)
        assert any("主人新指令" in m["content"] for m in q1o.ctxs[-1].messages)
        assert len(_audits(settings, rid, "owner_interjection")) >= 1
        assert _audits(settings, rid, "auto_parallel_window_opened") == []
        wait_for(lambda: not _service_slots(client, rid), timeout=4)


# ---------------------------------------------------------------------------
# 5. Budget and ownership manifest gates
# ---------------------------------------------------------------------------
def test_auto_parallel_budget_and_ownership_manifest_gates(tmp_path):
    q1, dsh = _default_adapters()
    with open_hub(tmp_path / "budgetgate", overrides=_overrides(q1, dsh)) as (client, _t, headers, settings):
        created = _prepare_room(client, headers, max_turns=2)
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        dsh.steps.append(make_result("xiaoyu", "申请并行但预算不足", kind="ready_to_parallel"))
        q1.steps.append(make_result("xiaoqi", "批准并行（应被预算拦截）", kind="approve_parallel"))
        start_room(client, headers, rid)
        done = wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "ready_to_parallel", "review"]
        assert "剩余回合不足" in msgs[-1]["content"] and "自动并行门禁拦截" in msgs[-1]["content"]
        assert done["room"]["collab_mode"] == "sync"
        assert done["room"]["collab_state"]["pending_parallel"] is None
        blocked = _audits(settings, rid, "auto_parallel_blocked")
        assert len(blocked) == 1 and blocked[0]["payload"]["reason_code"] == "BUDGET_INSUFFICIENT"
        assert _audits(settings, rid, "auto_parallel_window_opened") == []

    q1m, dshm = _default_adapters()
    with open_hub(tmp_path / "manifestgate", overrides=_overrides(q1m, dshm)) as (client, _t, headers, settings):
        created = _prepare_room(client, headers, max_turns=5)
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        ws = settings.rooms_dir / rid / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "ownership_manifest.json").write_text("{corrupt manifest", encoding="utf-8")
        dshm.steps.extend([
            make_result("xiaoyu", "申请并行但清单损坏", kind="ready_to_parallel"),
            make_result("xiaoyu", "看到门禁提示，继续串行", kind="chat"),
            make_result("xiaoyu", "串行收尾", kind="chat"),
        ])
        q1m.steps.extend([
            make_result("xiaoqi", "批准并行（应被清单门禁拦截）", kind="approve_parallel"),
            make_result("xiaoqi", "串行复核", kind="review"),
        ])
        start_room(client, headers, rid)
        done = wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd", "ready_to_parallel", "review", "chat", "review", "chat"]
        assert "所有权清单校验未通过" in msgs[2]["content"] and "自动并行门禁拦截" in msgs[2]["content"]
        assert done["room"]["collab_mode"] == "sync"
        assert done["room"]["collab_state"]["pending_parallel"] is None
        blocked = _audits(settings, rid, "auto_parallel_blocked")
        assert len(blocked) == 1 and blocked[0]["payload"]["reason_code"] == "OWNERSHIP_MANIFEST_BLOCKED"
        assert _audits(settings, rid, "auto_parallel_window_opened") == []


# ---------------------------------------------------------------------------
# 6. Closer cannot skip sync acceptance to open the next parallel window
# ---------------------------------------------------------------------------
def test_auto_parallel_closer_cannot_skip_sync_verification(tmp_path):
    q1, dsh = _default_adapters()
    with open_hub(tmp_path / "closergate", overrides=_overrides(q1, dsh)) as (client, _t, headers, settings):
        created = _prepare_room(client, headers, max_turns=5)
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        release_qi = threading.Event()
        dsh.steps.extend([
            make_result("xiaoyu", "申请 W-1", kind="ready_to_parallel"),
            make_result("xiaoyu", "W-1 小雨交付", kind="proposal"),
        ])
        q1.steps.extend([
            make_result("xiaoqi", "同意 W-1", kind="approve_parallel"),
            Gated(make_result("xiaoqi", "W-1 小七交付", kind="proposal"), release_qi),
            make_result("xiaoqi", "Closer 试图跳过验收直接开 W-2", kind="ready_to_parallel"),
        ])
        start_room(client, headers, rid)
        wait_for(lambda: len(dsh.ctxs) >= 2 and len(q1.ctxs) >= 2, timeout=6)
        wait_for(lambda: any(m["content"] == "W-1 小雨交付" for m in get_messages(client, headers, rid)), timeout=6)
        release_qi.set()
        done = wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        msgs = get_messages(client, headers, rid)
        closer_attempt = next(m for m in msgs if "Closer 试图跳过验收" in m["content"])
        assert closer_attempt["kind"] == "proposal"
        assert "Closer 联合验收轮尚未完成" in closer_attempt["content"]
        assert "自动并行门禁拦截" in closer_attempt["content"]
        assert done["room"]["collab_mode"] == "sync"
        state = json.loads(_rows(settings, "rooms", rid)[0]["collab_state_json"])
        assert state["window_id"] == "W-1" and state["window_seq"] == 1
        assert state["pending_parallel"] is None
        assert len(_audits(settings, rid, "auto_parallel_window_opened")) == 1
        blocked = _audits(settings, rid, "auto_parallel_blocked")
        assert len(blocked) == 1 and blocked[0]["payload"]["reason_code"] == "AWAITING_CLOSER"


# ---------------------------------------------------------------------------
# 7. Manual post approve_parallel uses the same atomic open path
# ---------------------------------------------------------------------------
def test_auto_parallel_manual_post_approve_opens_window_atomically(tmp_path):
    dsh = LaneAdapter("mock", "xiaoyu")
    with open_hub(tmp_path / "manualopen", overrides={("xiaoyu", "mock"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="manual approve 原子开窗", room_type="task", task_mode="discuss",
            starter="xiaoyu", max_turns=4, adapter_xiaoqi="manual", adapter_xiaoyu="mock", auto_start=False,
        )
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        dsh.steps.extend([
            make_result("xiaoyu", "申请单槽并行", kind="ready_to_parallel",
                        parallel_spec={"required_agents": ["xiaoyu"], "integrator": "xiaoyu", "barrier_id": "B-202"}),
            make_result("xiaoyu", "lanedone", kind="proposal"),
            make_result("xiaoyu", "closerdone", kind="review"),
        ])
        start_room(client, headers, rid)
        wait_for(
            lambda: get_room(client, headers, rid)["room"]["next_speaker"] == "xiaoqi"
            and get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"] is not None,
            timeout=6, message="manual room did not reach pending_parallel",
        )
        pending = get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"]
        assert set(pending) == {
            "ready_msg_id", "sender", "seq", "stage", "required_agents", "integrator", "barrier_id"
        }
        assert pending["sender"] == "xiaoyu" and pending["required_agents"] == ["xiaoyu"]
        ready_id = pending["ready_msg_id"]
        posted = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["xiaoqi"],
            json={"kind": "approve_parallel", "content": "手工批准开窗", "reply_to": ready_id},
        )
        assert posted.status_code == 200, posted.text
        body = posted.json()
        assert body["message"]["kind"] == "approve_parallel" and body["message"]["reply_to"] == ready_id
        assert body["room"]["collab_mode"] == "async_window"
        assert body["room"]["active_speakers"] == ["xiaoyu"]
        assert body["room"]["collab_state"]["window_id"] == "W-1"
        assert body["room"]["collab_state"]["pending_parallel"] is None
        done = wait_room(client, headers, rid, status="PAUSED_LIMIT", timeout=8)
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == [
            "owner_cmd", "ready_to_parallel", "approve_parallel", "system", "proposal", "system", "review"
        ]
        assert any("双签通过，自动开启异步并行窗口 W-1｜Barrier B-202" in m["content"] for m in msgs)
        assert any("Barrier B-202 已汇合（后到者 xiaoyu" in m["content"] for m in msgs)
        assert not any(m["kind"] == "report" for m in msgs)
        assert done["room"]["turn_count"] == 4
        opened = _audits(settings, rid, "auto_parallel_window_opened")
        assert len(opened) == 1 and opened[0]["payload"]["source"] == "manual_post"
        disps = [r for r in _rows(settings, "dispatches", rid) if r["window_id"] == "W-1"]
        assert len(disps) == 1 and disps[0]["agent"] == "xiaoyu"
        assert all(r["status"] == "completed" for r in disps)


# ---------------------------------------------------------------------------
# 8. Manual adapter gate + toggling policy off clears pending without dispatch
# ---------------------------------------------------------------------------
def test_auto_parallel_manual_gate_and_toggle_clears_pending(tmp_path):
    dsh = LaneAdapter("mock", "xiaoyu")
    with open_hub(tmp_path / "manualgate", overrides={("xiaoyu", "mock"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="manual adapter gate", room_type="task", task_mode="discuss",
            starter="xiaoyu", max_turns=4, adapter_xiaoqi="manual", adapter_xiaoyu="mock", auto_start=False,
        )
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        dsh.steps.extend([
            make_result("xiaoyu", "申请并行（含 manual agent）", kind="ready_to_parallel"),
            make_result("xiaoyu", "再次申请并行", kind="ready_to_parallel"),
        ])
        start_room(client, headers, rid)
        wait_for(
            lambda: get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"] is not None,
            timeout=6,
        )
        assert len(dsh.ctxs) == 1
        # Turning policy off clears pending immediately; no dispatch/abort is triggered.
        off = _enable_auto(client, headers, rid, False)
        assert off.status_code == 200 and off.json()["auto_parallel_enabled"] is False
        room_off = off.json()["room"]
        assert room_off["collab_mode"] == "sync"
        assert room_off["collab_state"]["pending_parallel"] is None
        assert len(dsh.ctxs) == 1
        assert [r for r in _rows(settings, "dispatches", rid) if r["window_id"]] == []
        assert not [r for r in _rows(settings, "dispatches", rid) if r["status"] in ("pending", "running")]
        on = _enable_auto(client, headers, rid, True)
        assert on.status_code == 200 and on.json()["auto_parallel_enabled"] is True
        assert on.json()["room"]["collab_state"]["pending_parallel"] is None
        assert len(dsh.ctxs) == 1
        assert [r for r in _rows(settings, "dispatches", rid) if r["window_id"]] == []
        # Manual xiaoqi sends a sync chat -> xiaoyu requests again -> xiaoqi manual approve gets 409 (manual required).
        chat = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["xiaoqi"],
            json={"kind": "chat", "content": "继续串行对齐"},
        )
        assert chat.status_code == 200, chat.text
        wait_for(lambda: len(dsh.ctxs) == 2, timeout=6)
        wait_for(
            lambda: get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"] is not None,
            timeout=6,
        )
        pending = get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"]
        rejected = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["xiaoqi"],
            json={"kind": "approve_parallel", "content": "尝试批准", "reply_to": pending["ready_msg_id"]},
        )
        assert rejected.status_code == 409 and "manual" in rejected.text.lower()
        room_after = get_room(client, headers, rid)["room"]
        assert room_after["collab_mode"] == "sync"
        assert room_after["collab_state"]["pending_parallel"] is not None
        assert room_after["collab_state"]["window_id"] is None
        assert _audits(settings, rid, "auto_parallel_window_opened") == []


# ---------------------------------------------------------------------------
# 9. auto_parallel_enabled persists across new-stage while mode restarts in sync
# ---------------------------------------------------------------------------
def test_auto_parallel_persists_across_new_stage_and_starts_sync(tmp_path):
    with open_hub(tmp_path / "stagepersist") as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="自动并行跨阶段沿用", max_turns=6, starter="xiaoyu", auto_start=False,
        )
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        start_room(client, headers, rid)
        done = wait_room(client, headers, rid, status="COMPLETED", timeout=8)
        assert done["room"]["auto_parallel_enabled"] is True
        resp = client.post(
            f"/api/rooms/{rid}/new-stage", headers=headers["owner"],
            json={"add_turns": 6, "starter": "xiaoyu", "auto_resume": False},
        )
        assert resp.status_code == 200, resp.text
        room2 = resp.json()["room"]
        assert room2["current_stage"] == 2
        assert room2["auto_parallel_enabled"] is True
        assert room2["collab_mode"] == "sync"
        assert room2["collab_state"]["window_id"] is None
        assert room2["collab_state"]["pending_parallel"] is None
        assert room2["active_speakers"] == []


# ---------------------------------------------------------------------------
# 10. Pause and explicit sync switch clear pending_parallel
# ---------------------------------------------------------------------------
def test_auto_parallel_pause_and_sync_switch_clear_pending(tmp_path):
    dsh = LaneAdapter("mock", "xiaoyu")
    with open_hub(tmp_path / "pauseclear", overrides={("xiaoyu", "mock"): dsh}) as (client, _t, headers, settings):
        created = create_room(
            client, headers, title="pause clear pending", room_type="task", task_mode="discuss",
            starter="xiaoyu", max_turns=4, adapter_xiaoqi="manual", adapter_xiaoyu="mock", auto_start=False,
        )
        rid = created["room"]["id"]
        assert _enable_auto(client, headers, rid, True).status_code == 200
        dsh.steps.extend([
            make_result("xiaoyu", "第一次申请并行", kind="ready_to_parallel"),
            make_result("xiaoyu", "第二次申请并行", kind="ready_to_parallel"),
        ])
        start_room(client, headers, rid)
        wait_for(
            lambda: get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"] is not None,
            timeout=6,
        )
        first_ready = get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"]["ready_msg_id"]
        # Explicit owner sync switch (idempotent sync -> sync) clears pending_parallel.
        sync_resp = client.post(
            f"/api/rooms/{rid}/collab-mode", headers=headers["owner"],
            json={"mode": "sync", "auto_dispatch": False},
        )
        assert sync_resp.status_code == 200, sync_resp.text
        assert sync_resp.json()["room"]["collab_state"]["pending_parallel"] is None
        # Re-create pending, then pause -> pending cleared and silent archive report_ready still emitted.
        chat = client.post(
            f"/api/rooms/{rid}/messages", headers=headers["xiaoqi"],
            json={"kind": "chat", "content": "继续对齐第二轮"},
        )
        assert chat.status_code == 200, chat.text
        wait_for(lambda: len(dsh.ctxs) == 2, timeout=6)
        wait_for(
            lambda: get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"] is not None,
            timeout=6,
        )
        second_pending = get_room(client, headers, rid)["room"]["collab_state"]["pending_parallel"]
        assert second_pending["ready_msg_id"] != first_ready
        paused = client.post(f"/api/rooms/{rid}/pause", headers=headers["owner"], json={})
        assert paused.status_code == 200, paused.text
        room = paused.json()["room"]
        assert room["status"] == "PAUSED_BY_OWNER"
        assert room["collab_state"]["pending_parallel"] is None
        msgs = get_messages(client, headers, rid)
        assert not any(m["kind"] == "report" for m in msgs)
        assert get_room(client, headers, rid)["latest_report"]["final_status"] == "PAUSED_BY_OWNER"
