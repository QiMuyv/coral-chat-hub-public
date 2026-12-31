"""Unit tests for T-20261226-10 shared two-tier context protocol (`build_turn_prompt_ex`)."""
from __future__ import annotations

from pathlib import Path
import json

from backend.protocol_gate import validate_ownership_manifest
from xiaoqi_adapter.protocol import (
    PromptBuildResult,
    build_turn_prompt,
    build_turn_prompt_ex,
    normalize_parallel_spec,
    parse_structured_reply,
)


def _sample_room(room_type: str = "task") -> dict:
    return {
        "id": "R-20261226-10",
        "title": "两级上下文协议单测",
        "room_type": room_type,
        "task_mode": "discuss",
        "max_turns": 0 if room_type == "chat" else 10,
        "burst_limit": 2,
        "stop_criteria": "双签结案",
        "current_stage": 2,
    }


def test_protocol_incremental_mode_delta_report_filter_and_dedup(tmp_path: Path) -> None:
    index_path = tmp_path / "context_cache" / "R-20261226-10" / "index.md"
    long_owner = "主人暂停后超长需求：" + ("A" * 2400) + "【OWNER-END】"
    long_sys = "系统超长诊断日志：" + ("S" * 700) + "【SYS-TAIL】"
    messages = [
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd", "content": "旧历史1", "stage": 1},
        {"seq": 2, "msg_id": "m2", "sender": "xiaoyu", "kind": "proposal", "content": "旧历史2", "stage": 1},
        {"seq": 3, "msg_id": "m3", "sender": "xiaoqi", "kind": "review", "content": "旧历史3", "stage": 1},
        {"seq": 4, "msg_id": "m4", "sender": "system", "kind": "report", "content": "超长旧结案报告" + ("R" * 3000), "stage": 1},
        {"seq": 5, "msg_id": "m5", "sender": "system", "kind": "system", "content": "--- 进入 Stage 2 ---", "stage": 2},
        {"seq": 6, "msg_id": "m6", "sender": "system", "kind": "system", "content": long_sys, "stage": 2},
        {"seq": 7, "msg_id": "m7", "sender": "xiaoyu", "kind": "proposal", "content": "小雨增量提案", "stage": 2},
        {"seq": 8, "msg_id": "m8", "sender": "owner", "kind": "chat", "content": long_owner, "stage": 2},
    ]

    res = build_turn_prompt_ex(
        agent="xiaoqi",
        room=_sample_room("task"),
        messages=messages,
        turn_no=4,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        unconsumed_owner_anchor_seq=7,
        pause_boundary_seq=7,
        current_stage=2,
        has_active_session=True,
        last_delivered_seq=3,
        context_cache_index_path=index_path,
        context_cache_latest_seq=8,
    )
    assert isinstance(res, PromptBuildResult)
    assert res.context_mode == "incremental"
    assert res.cache_latest_seq == 8
    assert res.prompt_chars == len(res.prompt)

    # Prior seq <= 3 must NOT be re-sent in incremental mode.
    assert "旧历史1" not in res.prompt
    assert "旧历史2" not in res.prompt
    assert "旧历史3" not in res.prompt
    # Report (seq=4) must be filtered out from verbatim prompt.
    assert "超长旧结案报告" not in res.prompt
    # Short system Stage marker (seq=5) preserved; long system (seq=6) summarized without tail.
    assert "--- 进入 Stage 2 ---" in res.prompt
    assert "【SYS-TAIL】" not in res.prompt
    assert "完整原文共" in res.prompt
    # Delta peer message (seq=7) included.
    assert "小雨增量提案" in res.prompt
    # Unconsumed owner message (seq=8) preserved untruncated in priority bucket and NOT pasted twice!
    assert "【OWNER-END】" in res.prompt
    assert res.prompt.count("【OWNER-END】") == 1
    assert str(index_path) in res.prompt
    # window_size counts embedded non-priority delta messages (seq=5, 6, 7).
    assert res.window_size == 3

    # Verify incremental prompt is dramatically smaller than full_legacy on same room.
    legacy = build_turn_prompt_ex(
        agent="xiaoqi",
        room=_sample_room("task"),
        messages=messages,
        turn_no=4,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        unconsumed_owner_anchor_seq=7,
        pause_boundary_seq=7,
        current_stage=2,
        has_active_session=False,
        last_delivered_seq=None,
        context_cache_index_path=None,
    )
    assert legacy.context_mode == "full_legacy"
    assert res.prompt_chars < legacy.prompt_chars


def test_protocol_bootstrap_indexed_mode_hot_tail_and_compact_persona(tmp_path: Path) -> None:
    index_path = tmp_path / "context_cache" / "R-20261226-10" / "index.md"
    messages = []
    for i in range(1, 21):
        messages.append(
            {
                "seq": i,
                "msg_id": f"m{i}",
                "sender": "xiaoyu" if i % 2 else "xiaoqi",
                "kind": "report" if i == 19 else "chat",
                "content": f"消息正文-{i}-" + ("X" * (2500 if i == 19 else 20)),
                "stage": 1,
            }
        )
    owner_long = "未消费超长主人指令：" + ("O" * 2400) + "【KEEP-FULL】"
    messages.append(
        {
            "seq": 21,
            "msg_id": "m21",
            "sender": "owner",
            "kind": "chat",
            "content": owner_long,
            "stage": 1,
        }
    )

    res = build_turn_prompt_ex(
        agent="xiaoqi",
        room=_sample_room("chat"),
        messages=messages,
        turn_no=1,
        bootstrap_recent_messages=8,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1", "CORAL_Q1_COMPACT_PERSONA": "1"},
        unconsumed_owner_anchor_seq=20,
        pause_boundary_seq=20,
        current_stage=1,
        has_active_session=False,
        last_delivered_seq=None,
        context_cache_index_path=index_path,
        context_cache_latest_seq=21,
    )
    assert res.context_mode == "bootstrap_indexed"
    assert res.window_size == 8
    assert res.cache_latest_seq == 21
    assert str(index_path) in res.prompt
    assert "xiaoqi-persona" in res.prompt
    # Report (seq=19) excluded from hot tail; early seq=1 excluded from hot tail (available via index.md).
    assert "消息正文-19-" not in res.prompt
    assert "消息正文-1-" not in res.prompt
    # Latest 8 eligible non-report, non-unconsumed messages are seq 11..18 + 20 -> 12..18, 20.
    assert "消息正文-20-" in res.prompt
    assert "消息正文-12-" in res.prompt
    assert "消息正文-11-" not in res.prompt
    # Unconsumed owner message kept verbatim, untruncated, and only once!
    assert res.prompt.count("【KEEP-FULL】") == 1


def test_protocol_full_legacy_wrapper_compat() -> None:
    msgs = [
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd", "content": "开始吧", "stage": 1},
    ]
    res = build_turn_prompt_ex(
        agent="xiaoyu",
        room=_sample_room("task"),
        messages=msgs,
        turn_no=1,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
    )
    assert res.context_mode == "full_legacy"
    assert res.window_size == 1
    legacy_str = build_turn_prompt(
        agent="xiaoyu",
        room=_sample_room("task"),
        messages=msgs,
        turn_no=1,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
    )
    assert legacy_str == res.prompt


def test_protocol_t11_async_window_and_barrier_closer_notices(tmp_path: Path) -> None:
    index_path = tmp_path / "context_cache" / "R-20261227-11" / "index.md"
    msgs = [
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd", "content": "开始并行开发", "stage": 1},
    ]
    # 1. async_window injects parallel notice & ignores secret/internal fields
    res_async = build_turn_prompt_ex(
        agent="xiaoqi",
        room=_sample_room("task"),
        messages=msgs,
        turn_no=2,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        context_cache_index_path=index_path,
        context_cache_latest_seq=1,
        collab_mode="async_window",
        collab_state={
            "window_id": "W-1",
            "barrier_id": "B-001",
            "integrator": "xiaoqi",
            "required_agents": ["xiaoqi", "xiaoyu"],
            "arrived": {"xiaoyu": {"seq": 2}},
            "secret_internal_token": "DO-NOT-LEAK-999",
        },
    )
    assert "## 🔀 当前处于异步并行窗口（`W-1`｜Barrier `B-001`）" in res_async.prompt
    assert "严禁单方结案" in res_async.prompt
    assert "DO-NOT-LEAK-999" not in res_async.prompt

    # 2. Barrier Closer notice appears ONLY for the designated closer when awaiting_closer=True
    closer_state = {
        "window_id": None,
        "barrier_id": "B-001",
        "closer": "xiaoqi",
        "awaiting_closer": True,
    }
    res_closer = build_turn_prompt_ex(
        agent="xiaoqi",
        room=_sample_room("task"),
        messages=msgs,
        turn_no=4,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        has_active_session=True,
        last_delivered_seq=0,
        collab_mode="sync",
        collab_state=closer_state,
    )
    assert "## 🏁 Barrier `B-001` 汇合：你是最后一棒（Closer）" in res_closer.prompt

    res_peer = build_turn_prompt_ex(
        agent="xiaoyu",
        room=_sample_room("task"),
        messages=msgs,
        turn_no=4,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        has_active_session=True,
        last_delivered_seq=0,
        collab_mode="sync",
        collab_state=closer_state,
    )
    assert "你是最后一棒（Closer）" not in res_peer.prompt

    # 3. Chat rooms never inject async/barrier notices
    res_chat = build_turn_prompt_ex(
        agent="xiaoqi",
        room=_sample_room("chat"),
        messages=msgs,
        turn_no=2,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        collab_mode="async_window",
        collab_state={"window_id": "W-1", "barrier_id": "B-001"},
    )
    assert "异步并行窗口" not in res_chat.prompt


def test_protocol_t12_parallel_dual_sign_parse_and_downgrades() -> None:
    # 1. Valid ready_to_parallel when auto_parallel_enabled=True in SYNC
    raw_ready = (
        "分工与写边界已对齐，申请自动开启并行窗口。\n"
        "```coral-control\n"
        '{"kind": "ready_to_parallel", "reply_to": null, "refs": ["00_plan.md"], '
        '"mentions": ["xiaoyu"], "needs_owner_input": false, '
        '"parallel_spec": {"required_agents": ["xiaoqi", "xiaoyu"], "integrator": "xiaoyu", "barrier_id": "B-007"}}\n'
        "```"
    )
    parsed = parse_structured_reply(
        raw_ready,
        agent="xiaoqi",
        messages=[],
        room_type="task",
        current_stage=1,
        auto_parallel_enabled=True,
        collab_mode="sync",
        collab_state={},
    )
    assert parsed.kind == "ready_to_parallel"
    assert parsed.parallel_spec == {
        "required_agents": ["xiaoqi", "xiaoyu"],
        "integrator": "xiaoyu",
        "barrier_id": "B-007",
    }

    # 2. Disabled policy -> downgrade to proposal and clear parallel_spec
    parsed_off = parse_structured_reply(
        raw_ready,
        agent="xiaoqi",
        messages=[],
        room_type="task",
        current_stage=1,
        auto_parallel_enabled=False,
        collab_mode="sync",
        collab_state={},
    )
    assert parsed_off.kind == "proposal"
    assert parsed_off.parallel_spec is None
    assert "auto_parallel_disabled" in (parsed_off.downgrade_reason or "")

    # 3. Chat room / needs_owner_input / async_window / awaiting_closer -> all downgrade cleanly
    parsed_chat = parse_structured_reply(
        raw_ready, agent="xiaoqi", messages=[], room_type="chat", auto_parallel_enabled=True
    )
    assert parsed_chat.kind == "chat" and parsed_chat.parallel_spec is None

    parsed_async = parse_structured_reply(
        raw_ready,
        agent="xiaoqi",
        messages=[],
        room_type="task",
        auto_parallel_enabled=True,
        collab_mode="async_window",
    )
    assert parsed_async.kind == "proposal" and parsed_async.parallel_spec is None

    parsed_closer = parse_structured_reply(
        raw_ready,
        agent="xiaoqi",
        messages=[],
        room_type="task",
        auto_parallel_enabled=True,
        collab_mode="sync",
        collab_state={"awaiting_closer": True, "closer": "xiaoqi"},
    )
    assert parsed_closer.kind == "review" and parsed_closer.parallel_spec is None

    # 4. Valid approve_parallel targeting fresh peer ready_to_parallel
    msgs_fresh = [
        {"seq": 1, "msg_id": "m-owner", "sender": "owner", "kind": "owner_cmd", "stage": 1, "content": "干活"},
        {"seq": 2, "msg_id": "m-ready", "sender": "xiaoqi", "kind": "ready_to_parallel", "stage": 1, "content": "开并行"},
    ]
    raw_approve = (
        "分工确认无误，批准开启并行！\n"
        "```coral-control\n"
        '{"kind": "approve_parallel", "reply_to": "m-ready", "refs": [], "mentions": ["xiaoqi"], "needs_owner_input": false}\n'
        "```"
    )
    ok_app = parse_structured_reply(
        raw_approve,
        agent="xiaoyu",
        messages=msgs_fresh,
        room_type="task",
        current_stage=1,
        auto_parallel_enabled=True,
        collab_mode="sync",
        collab_state={"pending_parallel": {"ready_msg_id": "m-ready", "sender": "xiaoqi", "seq": 2, "stage": 1}},
    )
    assert ok_app.kind == "approve_parallel"
    assert ok_app.reply_to == "m-ready"
    assert ok_app.parallel_spec is None

    # 5. Self-approval forbidden
    self_app = parse_structured_reply(
        raw_approve,
        agent="xiaoqi",
        messages=msgs_fresh,
        room_type="task",
        current_stage=1,
        auto_parallel_enabled=True,
        collab_mode="sync",
    )
    assert self_app.kind == "review" and self_app.reply_to is None

    # 6. Newer owner message invalidates ready_to_parallel
    msgs_owner_interjected = msgs_fresh + [
        {"seq": 3, "msg_id": "m-owner-2", "sender": "owner", "kind": "chat", "stage": 1, "content": "先改需求"},
    ]
    stale_app = parse_structured_reply(
        raw_approve,
        agent="xiaoyu",
        messages=msgs_owner_interjected,
        room_type="task",
        current_stage=1,
        auto_parallel_enabled=True,
        collab_mode="sync",
        collab_state={"pending_parallel": {"ready_msg_id": "m-ready", "sender": "xiaoqi", "seq": 2, "stage": 1}},
    )
    assert stale_app.kind == "review" and stale_app.reply_to is None

    # 7. normalize_parallel_spec fail-safe defaults
    assert normalize_parallel_spec({"required_agents": ["bad"], "integrator": "evil", "barrier_id": "bad id"}) == {
        "required_agents": ["xiaoqi", "xiaoyu"],
        "integrator": "xiaoqi",
        "barrier_id": None,
    }


def test_protocol_t12_full_legacy_filters_report_and_auto_parallel_prompt() -> None:
    msgs = [
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd", "content": "任务开始", "stage": 1},
        {"seq": 2, "msg_id": "m2", "sender": "system", "kind": "report", "content": "OLD-GIANT-ARCHIVE-BODY", "stage": 1},
        {"seq": 3, "msg_id": "m3", "sender": "xiaoqi", "kind": "ready_to_parallel", "content": "申请并行", "stage": 1},
    ]
    res = build_turn_prompt_ex(
        agent="xiaoyu",
        room=_sample_room("task"),
        messages=msgs,
        turn_no=2,
        current_stage=1,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        collab_mode="sync",
        collab_state={"pending_parallel": {"ready_msg_id": "m3", "sender": "xiaoqi", "seq": 3, "stage": 1}},
        auto_parallel_enabled=True,
    )
    assert res.context_mode == "full_legacy"
    assert "OLD-GIANT-ARCHIVE-BODY" not in res.prompt
    assert "待双签开启并行窗口" in res.prompt
    assert "approve_parallel" in res.prompt
    assert "m3" in res.prompt


def test_validate_ownership_manifest_self_contained_tmp_path(tmp_path: Path) -> None:
    # 1. Missing manifest -> ok=True, has_protocol_files=False (legacy compatible)
    r_missing = validate_ownership_manifest(tmp_path)
    assert r_missing.ok is True
    assert r_missing.has_protocol_files is False

    # 2. Valid realistic manifest with AGENTS, from/to, Barrier Closer, WP owner, immutable
    (tmp_path / "board").mkdir()
    (tmp_path / "board" / "xiaoqi.json").write_text(
        json.dumps({"agent": "xiaoqi", "wps": [{"id": "WP-A", "owner": "xiaoqi", "outputs": ["deliverables/a.py"]}]}),
        encoding="utf-8",
    )
    (tmp_path / "board" / "xiaoyu.json").write_text(
        json.dumps({"agent": "xiaoyu", "wps": [{"id": "WP-B", "owner": "xiaoyu", "outputs": ["deliverables/b.py"]}]}),
        encoding="utf-8",
    )
    valid_manifest = {
        "single_writer": True,
        "lease_enabled": False,
        "integrator": "xiaoqi",
        "paths": [
            {"pattern": "00_plan.md", "owner": "shared", "mode": "immutable"},
            {"pattern": "board/xiaoqi.json", "owner": "xiaoqi", "mode": "single-writer"},
            {"pattern": "board/xiaoyu.json", "owner": "xiaoyu", "mode": "single-writer"},
            {"pattern": "handoffs/H-<from>-*", "owner": "from", "mode": "single-writer"},
            {"pattern": "handoffs/H-<from>-*.resp.json", "owner": "to", "mode": "single-writer"},
            {"pattern": "evidence/barrier_*", "owner": "Barrier Closer (Last-Arriver-Commits)", "mode": "single-writer"},
            {"pattern": "deliverables/**", "owner": "按 WP owner", "mode": "single-writer"},
        ],
    }
    (tmp_path / "ownership_manifest.json").write_text(json.dumps(valid_manifest), encoding="utf-8")
    r_ok = validate_ownership_manifest(tmp_path)
    assert r_ok.ok is True, r_ok.errors
    assert r_ok.has_protocol_files is True

    # 3. Direct cross-owner writable conflict -> CONFLICT
    conflict_manifest = {
        "single_writer": True,
        "lease_enabled": False,
        "paths": [
            {"pattern": "src/**", "owner": "xiaoqi", "mode": "single-writer"},
            {"pattern": "src/main.py", "owner": "xiaoyu", "mode": "single-writer"},
        ],
    }
    (tmp_path / "ownership_manifest.json").write_text(json.dumps(conflict_manifest), encoding="utf-8")
    r_conflict = validate_ownership_manifest(tmp_path)
    assert r_conflict.ok is False
    assert "CONFLICT" in r_conflict.error_codes

    # 4. Unsafe traversal / blacklisted path -> PATH_UNSAFE
    unsafe_manifest = {
        "single_writer": True,
        "lease_enabled": False,
        "paths": [{"pattern": "../outside.txt", "owner": "xiaoqi", "mode": "single-writer"}],
    }
    (tmp_path / "ownership_manifest.json").write_text(json.dumps(unsafe_manifest), encoding="utf-8")
    r_unsafe = validate_ownership_manifest(tmp_path)
    assert r_unsafe.ok is False
    assert "PATH_UNSAFE" in r_unsafe.error_codes

    # 5. Board WP-owner conflict on same deliverable -> CONFLICT
    (tmp_path / "board" / "xiaoyu.json").write_text(
        json.dumps({"agent": "xiaoyu", "wps": [{"id": "WP-B", "owner": "xiaoyu", "outputs": ["deliverables/a.py"]}]}),
        encoding="utf-8",
    )
    (tmp_path / "ownership_manifest.json").write_text(json.dumps(valid_manifest), encoding="utf-8")
    r_wp_conflict = validate_ownership_manifest(tmp_path)
    assert r_wp_conflict.ok is False
    assert "CONFLICT" in r_wp_conflict.error_codes


def test_parse_structured_reply_clears_invalid_reply_to_on_non_approval_kinds() -> None:
    msgs = [
        {"seq": 1, "msg_id": "owner-real-1", "sender": "owner", "kind": "chat", "content": "hi", "stage": 1},
        {"seq": 2, "msg_id": "yu-real-2", "sender": "xiaoyu", "kind": "proposal", "content": "p", "stage": 1},
    ]

    # Invalid reply_to on free chat -> cleared to None + downgrade_reason logged.
    raw_chat = (
        "收到啦\n```coral-control\n"
        '{"kind": "chat", "reply_to": "hallucinated-id-999", "refs": [], "mentions": ["owner"]}\n```'
    )
    parsed_chat = parse_structured_reply(raw_chat, agent="xiaoqi", messages=msgs, room_type="chat")
    assert parsed_chat.kind == "chat"
    assert parsed_chat.reply_to is None
    assert parsed_chat.downgrade_reason == "invalid_reply_to_cleared:chat"

    # Invalid reply_to on task review -> cleared to None too.
    raw_rev = (
        "补充意见\n```coral-control\n"
        '{"kind": "review", "reply_to": "missing-id", "refs": [], "mentions": ["xiaoyu"]}\n```'
    )
    parsed_rev = parse_structured_reply(raw_rev, agent="xiaoqi", messages=msgs, room_type="task")
    assert parsed_rev.kind == "review"
    assert parsed_rev.reply_to is None
    assert parsed_rev.downgrade_reason == "invalid_reply_to_cleared:review"

    # Valid reply_to pointing to a real message in room history -> preserved.
    raw_ok = (
        "回应小雨提案\n```coral-control\n"
        '{"kind": "review", "reply_to": "yu-real-2", "refs": [], "mentions": ["xiaoyu"]}\n```'
    )
    parsed_ok = parse_structured_reply(raw_ok, agent="xiaoqi", messages=msgs, room_type="task")
    assert parsed_ok.kind == "review"
    assert parsed_ok.reply_to == "yu-real-2"
    assert parsed_ok.downgrade_reason is None

    # Dual-sign approved_done remains strict (downgraded to review + reply_to cleared).
    raw_bad_app = (
        "approve\n```coral-control\n"
        '{"kind": "approved_done", "reply_to": "yu-real-2", "refs": [], "mentions": ["owner"]}\n```'
    )
    parsed_app = parse_structured_reply(raw_bad_app, agent="xiaoqi", messages=msgs, room_type="task", current_stage=1)
    assert parsed_app.kind == "review"
    assert parsed_app.reply_to is None
    assert parsed_app.downgrade_reason and parsed_app.downgrade_reason.startswith("downgraded_approved_done:")

    # Incremental free-chat prompt explicitly warns reply_to must stay null.
    inc = build_turn_prompt_ex(
        agent="xiaoqi",
        room=_sample_room("chat"),
        messages=msgs,
        turn_no=3,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        has_active_session=True,
        last_delivered_seq=1,
    )
    assert '"reply_to": null' in inc.prompt
    assert "切勿填写或猜测" in inc.prompt


def test_math_format_rule_included_in_all_shared_output_templates(tmp_path: Path) -> None:
    messages = [
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "chat", "content": "主人消息", "stage": 1},
        {"seq": 2, "msg_id": "m2", "sender": "xiaoyu", "kind": "proposal", "content": "小雨消息", "stage": 1},
    ]
    common = {
        "agent": "xiaoqi",
        "messages": messages,
        "turn_no": 3,
        "memory_env": {"CORAL_DISABLE_MEMORY_INJECTION": "1"},
    }
    cache_index = tmp_path / "context_cache" / "R-20261226-10" / "index.md"
    results = {
        "incremental_chat": build_turn_prompt_ex(
            room=_sample_room("chat"),
            has_active_session=True,
            last_delivered_seq=1,
            **common,
        ),
        "incremental_task": build_turn_prompt_ex(
            room=_sample_room("task"),
            has_active_session=True,
            last_delivered_seq=1,
            **common,
        ),
        "bootstrap_chat": build_turn_prompt_ex(
            room=_sample_room("chat"),
            has_active_session=False,
            last_delivered_seq=None,
            context_cache_index_path=cache_index,
            context_cache_latest_seq=2,
            **common,
        ),
        "bootstrap_task": build_turn_prompt_ex(
            room=_sample_room("task"),
            has_active_session=False,
            last_delivered_seq=None,
            context_cache_index_path=cache_index,
            context_cache_latest_seq=2,
            **common,
        ),
    }
    expected_modes = {
        "incremental_chat": "incremental",
        "incremental_task": "incremental",
        "bootstrap_chat": "bootstrap_indexed",
        "bootstrap_task": "bootstrap_indexed",
    }
    for name, res in results.items():
        assert res.context_mode == expected_modes[name], name
        prompt = res.prompt
        assert "数学公式统一使用行内 `$...$`、块级 `$$...$$`" in prompt, name
        assert "块级公式前后保留空行、独立成段，勿放入列表缩进内" in prompt, name
        assert "请勿使用 `\\(...\\)` 或 `\\[...\\]`" in prompt, name
        assert prompt.count("请勿使用 `\\(...\\)` 或 `\\[...\\]`") == 1, name
        assert "coral-control" in prompt, name
