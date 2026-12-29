from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import psutil
import pytest

from backend.adapters import (
    AdapterError,
    AdapterProtocolError,
    AdapterTimeout,
    AdapterUnavailable,
    DispatchContext,
    HeadlessCliAdapter,
)
from backend.adapters import headless as headless_mod
from backend.adapters.headless import parse_headless_ndjson

FAKE_CLI = Path(__file__).with_name("fake_headless_cli.py")


def make_ctx(
    tmp_path: Path,
    *,
    timeout: float = 5.0,
    trigger_session_id: str | None = None,
    dispatch_id: str = "disp-1",
    messages: list[dict] | None = None,
) -> DispatchContext:
    return DispatchContext(
        dispatch_id=dispatch_id,
        room_id="R-TEST-01",
        room={
            "id": "R-TEST-01", "title": "Headless 单元测试", "task_mode": "discuss",
            "max_turns": 6, "stop_criteria": "完成测试", "initial_prompt": "验证 NDJSON 与权限参数",
        },
        messages=messages if messages is not None else [{"seq": 1, "sender": "owner", "kind": "owner_cmd", "content": "验证 NDJSON 与权限参数"}],
        agent="xiaoyu",
        other_agent="xiaoqi",
        turn_no=1,
        timeout_sec=timeout,
        trigger_session_id=trigger_session_id,
        workspace_dir=tmp_path / "rooms" / "R-TEST-01" / "workspace",
        write_scope=[],
    )


def make_adapter(tmp_path: Path, *, api_key: str = "test-key-plain", extra_env: dict | None = None) -> HeadlessCliAdapter:
    return HeadlessCliAdapter(
        api_key=api_key,
        dsh_home=tmp_path / "dsh_home",
        rooms_dir=tmp_path / "rooms",
        command=[sys.executable, str(FAKE_CLI)],
        extra_env=extra_env or {},
    )


def _alive(pid: int) -> bool:
    try:
        proc = psutil.Process(pid)
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def test_parse_headless_ndjson_fields():
    stdout = "\n".join([
        json.dumps({"type": "session", "sessionId": "sid-1", "cwd": "C:/ws"}),
        json.dumps({"type": "status", "phase": "turn_start", "turn": 1}),
        json.dumps({"type": "thinking", "text": "hidden reasoning"}),
        json.dumps({"type": "text", "text": "draft"}),
        json.dumps({"type": "final", "sessionId": "sid-1", "reason": {"kind": "completed"}, "text": "最终答案"}),
    ]) + "\n"
    parsed = parse_headless_ndjson(stdout)
    assert parsed["session_id"] == "sid-1"
    assert parsed["final"]["text"] == "最终答案"
    assert parsed["final"]["reason"]["kind"] == "completed"
    assert len(parsed["events"]) == 5
    with pytest.raises(AdapterProtocolError):
        parse_headless_ndjson("not json\n")
    with pytest.raises(AdapterProtocolError):
        parse_headless_ndjson("[1,2,3]\n")


def test_fake_cli_success_args_permissions_and_session_resume(tmp_path):
    args_log = tmp_path / "args.jsonl"
    adapter = make_adapter(tmp_path, extra_env={"FAKE_DSH_ARGS_LOG": str(args_log), "FAKE_DSH_SESSION_ID": "session-fake-001"})
    result = asyncio.run(adapter.dispatch(make_ctx(tmp_path)))
    assert result.kind == "chat" and result.reply_to is None
    assert result.session_id == "session-fake-001" and result.runtime_backend == "dsh-headless-cli"
    assert "最终" not in result.content and "Fake DSH" in result.content and "fake committed draft" not in result.content
    entry = json.loads(args_log.read_text(encoding="utf-8").splitlines()[0])
    argv = entry["argv"]
    assert argv[:2] == ["--profile", "headless"]
    assert "--profile" in argv and argv[argv.index("--profile") + 1] == "headless"
    assert "--json" in argv
    assert argv[argv.index("--permission-mode") + 1] == "read-only"
    assert argv[argv.index("--approval-policy") + 1] == "never"
    assert argv[-1] == "-"
    assert "--session-id" not in argv
    assert entry["has_api_key"] is True
    assert entry["dsh_home"] == str(tmp_path / "dsh_home")
    assert entry["cwd"] == str(tmp_path / "rooms" / "R-TEST-01" / "workspace")
    assert "test-key-plain" not in json.dumps(entry)
    assert (tmp_path / "rooms" / "R-TEST-01" / "workspace").is_dir()
    assert (tmp_path / "dsh_home").is_dir()

    # Second call resumes the exact persisted session id.
    result2 = asyncio.run(adapter.dispatch(make_ctx(tmp_path, trigger_session_id=result.session_id, dispatch_id="disp-2")))
    assert result2.session_id == "session-fake-001"
    second = json.loads(args_log.read_text(encoding="utf-8").splitlines()[1])["argv"]
    assert second[second.index("--session-id") + 1] == "session-fake-001"


def test_missing_key_fails_closed_without_spawning(tmp_path):
    args_log = tmp_path / "args_should_not_exist.jsonl"
    adapter = make_adapter(tmp_path, api_key="", extra_env={"FAKE_DSH_ARGS_LOG": str(args_log)})
    assert adapter.available() is False
    with pytest.raises(AdapterUnavailable) as ei:
        asyncio.run(adapter.dispatch(make_ctx(tmp_path)))
    assert "DEEPSEEK_API_KEY" in str(ei.value)
    assert not args_log.exists()


def test_command_resolution_bundled_cli_fallback_and_env_isolation(tmp_path, monkeypatch):
    import shutil as _shutil

    fake_install = tmp_path / "install"
    (fake_install / "lib").mkdir(parents=True)
    bin_js = fake_install / "lib" / "bin.js"
    bin_js.write_text("// stub\n", encoding="utf-8")
    monkeypatch.setattr("backend.adapters.headless.shutil.which", lambda _name: None)
    monkeypatch.setenv("DSH_NODE_EXECUTABLE", sys.executable)
    monkeypatch.setenv("DSH_INSTALL_DIR", str(fake_install))
    monkeypatch.setenv("DSH_PROFILE", "desktop")
    monkeypatch.setenv("DSH_WEB_URL", "http://127.0.0.1:9999")
    adapter = HeadlessCliAdapter(api_key="unit-test-key", dsh_home=tmp_path / "dsh_home", rooms_dir=tmp_path / "rooms")
    cmd, env, note = adapter._resolve_command()
    assert cmd == [sys.executable, str(bin_js)]
    assert env == {"ELECTRON_RUN_AS_NODE": "1"}
    assert "bundled" in note
    child_env = adapter._build_env(env)
    assert child_env["ELECTRON_RUN_AS_NODE"] == "1"
    assert child_env["DSH_HOME"] == str(tmp_path / "dsh_home")
    assert child_env["BILI_SESSIONS_DIR"] == str(
        (tmp_path / "dsh_home" / "billion_context_sessions").resolve(strict=False)
    )
    assert child_env["DEEPSEEK_API_KEY"] == "unit-test-key"
    assert "DSH_PROFILE" not in child_env and "DSH_WEB_URL" not in child_env

    # Explicit app.asar CLI command also gets ELECTRON_RUN_AS_NODE automatically.
    explicit = HeadlessCliAdapter(
        api_key="unit-test-key", dsh_home=tmp_path / "h2", rooms_dir=tmp_path / "r2",
        command=[sys.executable, r"C:\tools\resources\app.asar\dsh\lib\bin.js"],
    )
    _cmd, explicit_env, _note = explicit._resolve_command()
    assert explicit_env == {"ELECTRON_RUN_AS_NODE": "1"}


def test_nonzero_exit_and_malformed_stream_are_rejected_and_secrets_redacted(tmp_path):
    secret = "sk-test-super-secret-key-1234567890"
    adapter = make_adapter(tmp_path, api_key=secret, extra_env={"FAKE_DSH_MODE": "fail_exit"})
    with pytest.raises(AdapterError) as ei:
        asyncio.run(adapter.dispatch(make_ctx(tmp_path)))
    msg = str(ei.value)
    assert "exited with code 2" in msg
    assert secret not in msg and "sk-not-a-real-key-abcdef123" not in msg and "sk-" not in msg

    bad = make_adapter(tmp_path / "bad", extra_env={"FAKE_DSH_MODE": "bad_json"})
    with pytest.raises(AdapterProtocolError):
        asyncio.run(bad.dispatch(make_ctx(tmp_path / "bad")))

    incomplete = make_adapter(tmp_path / "incomplete", extra_env={"FAKE_DSH_MODE": "incomplete_final"})
    with pytest.raises(AdapterError):
        asyncio.run(incomplete.dispatch(make_ctx(tmp_path / "incomplete")))


def test_timeout_kills_process_tree(tmp_path):
    parent_pid_file = tmp_path / "parent.pid"
    child_pid_file = tmp_path / "child.pid"
    adapter = make_adapter(
        tmp_path,
        extra_env={
            "FAKE_DSH_MODE": "hang",
            "FAKE_DSH_PARENT_PID_FILE": str(parent_pid_file),
            "FAKE_DSH_CHILD_PID_FILE": str(child_pid_file),
        },
    )

    async def scenario():
        task = asyncio.create_task(adapter.dispatch(make_ctx(tmp_path, timeout=1.5, dispatch_id="disp-timeout")))
        deadline = time.time() + 4.0
        while time.time() < deadline and not (parent_pid_file.exists() and child_pid_file.exists()):
            await asyncio.sleep(0.05)
        assert parent_pid_file.exists() and child_pid_file.exists(), "fake CLI did not start/spawn child before timeout"
        parent_pid = int(parent_pid_file.read_text())
        child_pid = int(child_pid_file.read_text())
        with pytest.raises(AdapterTimeout) as ei:
            await task
        assert "timed out" in str(ei.value).lower()
        return parent_pid, child_pid

    parent_pid, child_pid = asyncio.run(scenario())
    assert _wait_dead(parent_pid), f"parent {parent_pid} still alive"
    assert _wait_dead(child_pid), f"grandchild {child_pid} still alive"
    assert not adapter._procs


def test_cancel_kills_process_tree(tmp_path):
    parent_pid_file = tmp_path / "parent_cancel.pid"
    child_pid_file = tmp_path / "child_cancel.pid"
    adapter = make_adapter(
        tmp_path,
        extra_env={
            "FAKE_DSH_MODE": "hang",
            "FAKE_DSH_PARENT_PID_FILE": str(parent_pid_file),
            "FAKE_DSH_CHILD_PID_FILE": str(child_pid_file),
        },
    )

    async def scenario():
        ctx = make_ctx(tmp_path, timeout=30.0, dispatch_id="disp-cancel")
        task = asyncio.create_task(adapter.dispatch(ctx))
        deadline = time.time() + 4.0
        while time.time() < deadline and not (parent_pid_file.exists() and child_pid_file.exists()):
            await asyncio.sleep(0.05)
        assert parent_pid_file.exists() and child_pid_file.exists()
        pids = (int(parent_pid_file.read_text()), int(child_pid_file.read_text()))
        await adapter.cancel(ctx.dispatch_id)
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except BaseException:
            pass
        return pids

    parent_pid, child_pid = asyncio.run(scenario())
    assert _wait_dead(parent_pid) and _wait_dead(child_pid)
    assert not adapter._procs


def test_headless_structured_coral_control_and_fail_safe(tmp_path):
    ready_msg = {"seq": 2, "msg_id": "a" * 32, "sender": "xiaoqi", "kind": "ready_to_finish", "content": "小七提交交付"}
    # 1) ready_to_finish emitted by Xiao Yu.
    raw_ready = (
        "小雨已完成交付，申请双签。\n\n```coral-control\n"
        '{"kind": "ready_to_finish", "reply_to": null, "refs": ["C:\\\\CoralChatHub\\\\tasks\\\\out.md"], "mentions": ["xiaoqi"]}\n```'
    )
    a1 = make_adapter(tmp_path / "ready", extra_env={"FAKE_DSH_FINAL_TEXT": raw_ready, "FAKE_DSH_MODE": "success"})
    r1 = asyncio.run(a1.dispatch(make_ctx(tmp_path / "ready")))
    assert r1.kind == "ready_to_finish" and r1.reply_to is None
    assert r1.refs == ["C:\\CoralChatHub\\tasks\\out.md"] and r1.mentions == ["xiaoqi"]
    assert "coral-control" not in r1.content and "小雨已完成交付" in r1.content
    assert "control_parsed=True" in r1.backend_note

    # 2) valid cross-agent approved_done binds to the other agent's ready msg_id.
    raw_approve = (
        "独立复核通过，双签结案。\n\n```coral-control\n"
        f'{{"kind": "approved_done", "reply_to": "{ready_msg["msg_id"]}", "mentions": ["owner"]}}\n```'
    )
    a2 = make_adapter(tmp_path / "approve", extra_env={"FAKE_DSH_FINAL_TEXT": raw_approve, "FAKE_DSH_MODE": "success"})
    r2 = asyncio.run(a2.dispatch(make_ctx(tmp_path / "approve", messages=[ready_msg])))
    assert r2.kind == "approved_done" and r2.reply_to == ready_msg["msg_id"]
    assert r2.mentions == ["owner"] and "coral-control" not in r2.content

    # 3) malformed coral-control JSON degrades to plain chat (never crashes the room).
    raw_bad = "普通回复，控制块坏掉了。\n\n```coral-control\n{broken json\n```"
    a3 = make_adapter(tmp_path / "badctl", extra_env={"FAKE_DSH_FINAL_TEXT": raw_bad, "FAKE_DSH_MODE": "success"})
    r3 = asyncio.run(a3.dispatch(make_ctx(tmp_path / "badctl")))
    assert r3.kind == "chat" and r3.reply_to is None and "普通回复" in r3.content
    assert "invalid_control_json" in r3.backend_note

    # 4) self-approval attempt degrades to review with no reply_to.
    self_ready = {**ready_msg, "msg_id": "b" * 32, "sender": "xiaoyu"}
    raw_self = "自己批一下自己。\n\n```coral-control\n" + f'{{"kind": "approved_done", "reply_to": "{self_ready["msg_id"]}"}}\n```'
    a4 = make_adapter(tmp_path / "selfap", extra_env={"FAKE_DSH_FINAL_TEXT": raw_self, "FAKE_DSH_MODE": "success"})
    r4 = asyncio.run(a4.dispatch(make_ctx(tmp_path / "selfap", messages=[self_ready])))
    assert r4.kind == "review" and r4.reply_to is None and "self-approval" in r4.backend_note


def test_headless_chat_room_structured_dual_sign_is_downgraded(tmp_path):
    ready_msg = {"seq": 2, "msg_id": "c" * 32, "sender": "xiaoqi", "kind": "ready_to_finish", "content": "小七提交交付"}
    raw = (
        "闲聊室里不该结案。\n\n```coral-control\n"
        + json.dumps({"kind": "approved_done", "reply_to": ready_msg["msg_id"], "mentions": ["owner"]})
        + "\n```"
    )
    args_log = tmp_path / "chat_args.jsonl"
    adapter = make_adapter(
        tmp_path / "chatchat",
        extra_env={"FAKE_DSH_FINAL_TEXT": raw, "FAKE_DSH_MODE": "success", "FAKE_DSH_ARGS_LOG": str(args_log)},
    )
    ctx = make_ctx(tmp_path / "chatchat", messages=[ready_msg])
    ctx.room["room_type"] = "chat"
    ctx.room["burst_limit"] = 2
    result = asyncio.run(adapter.dispatch(ctx))
    assert result.kind == "chat" and result.reply_to is None
    assert "coral-control" not in result.content and "闲聊室里不该结案" in result.content
    assert "chat_room_no_dual_sign" in result.backend_note
    assert "permission-mode=read-only" in result.backend_note and "approval-policy=never" in result.backend_note
    argv = json.loads(args_log.read_text(encoding="utf-8").splitlines()[0])["argv"]
    assert argv[0] == "--profile" and argv[argv.index("--permission-mode") + 1] == "read-only"
    assert argv[argv.index("--approval-policy") + 1] == "never"


def test_headless_write_grant_switches_to_workspace_write_and_default_stays_read_only(tmp_path):
    args_log = tmp_path / "grant_args.jsonl"
    adapter = make_adapter(
        tmp_path / "grant",
        extra_env={"FAKE_DSH_ARGS_LOG": str(args_log), "FAKE_DSH_MODE": "success"},
    )

    # Authorized turn: non-empty effective_write_scope -> workspace-write, never danger-full-access.
    ctx = make_ctx(tmp_path / "grant", dispatch_id="disp-grant", messages=[
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd",
         "content": "请在授权 workspace 内写入一份测试文件。"}
    ])
    ctx.workspace_dir.mkdir(parents=True, exist_ok=True)
    ctx.effective_write_scope = [str(ctx.workspace_dir)]
    ctx.active_approval_id = "grant-test-1234"
    prompt = adapter._build_prompt(ctx)
    assert "已获主人临时写入授权" in prompt and "进程级 `workspace-write`" in prompt
    assert str(ctx.workspace_dir) in prompt
    result = asyncio.run(adapter.dispatch(ctx))
    assert result.kind == "chat"
    assert "permission-mode=workspace-write; approval-policy=never; write-grant=grant-test-1234" in result.backend_note
    assert str(ctx.workspace_dir) not in result.backend_note
    entry = json.loads(args_log.read_text(encoding="utf-8").splitlines()[0])
    argv = entry["argv"]
    assert argv[argv.index("--permission-mode") + 1] == "workspace-write"
    assert argv[argv.index("--approval-policy") + 1] == "never"
    assert "danger-full-access" not in argv
    assert entry["cwd"] == str(ctx.workspace_dir)
    saved = json.loads((args_log.read_text(encoding="utf-8").splitlines()[0]))
    assert saved["has_api_key"] is True

    # Fail-closed default: approval id alone without an effective scope must stay strictly read-only.
    ctx2 = make_ctx(tmp_path / "grant", dispatch_id="disp-no-grant")
    ctx2.effective_write_scope = []
    ctx2.active_approval_id = "grant-but-no-scope"
    prompt_ro = adapter._build_prompt(ctx2)
    assert "严格只读（read-only）" in prompt_ro and "已获主人临时写入授权" not in prompt_ro
    result_ro = asyncio.run(adapter.dispatch(ctx2))
    assert "permission-mode=read-only; approval-policy=never" in result_ro.backend_note
    assert "write-grant=" not in result_ro.backend_note
    argv_ro = json.loads(args_log.read_text(encoding="utf-8").splitlines()[1])["argv"]
    assert argv_ro[argv_ro.index("--permission-mode") + 1] == "read-only"
    assert argv_ro[argv_ro.index("--approval-policy") + 1] == "never"
    assert "workspace-write" not in argv_ro and "danger-full-access" not in argv_ro


def test_headless_permission_modes_three_tiers_and_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("CORAL_DISABLE_MEMORY_INJECTION", "1")
    args_log = tmp_path / "tiers_args.jsonl"
    base = tmp_path / "tiers"
    adapter = make_adapter(base, extra_env={"FAKE_DSH_ARGS_LOG": str(args_log), "FAKE_DSH_MODE": "success"})

    def run(idx, mode, scope, approval_id=None, expect_prompt=None):
        ctx = make_ctx(base, dispatch_id=f"tier-{idx}")
        ctx.workspace_dir.mkdir(parents=True, exist_ok=True)
        ctx.permission_mode = mode
        ctx.effective_write_scope = scope(ctx.workspace_dir) if callable(scope) else list(scope)
        ctx.active_approval_id = approval_id
        prompt = adapter._build_prompt(ctx)
        if expect_prompt:
            for text in expect_prompt:
                assert text in prompt, f"missing {text!r} for mode {mode!r}"
        result = asyncio.run(adapter.dispatch(ctx))
        entry = json.loads(args_log.read_text(encoding="utf-8").splitlines()[idx])
        argv = entry["argv"]
        return ctx, result, argv

    # 1) read_only -> read-only, approval never.
    ctx, res, argv = run(0, "read_only", [], None, ["严格只读（read-only）"])
    assert argv[argv.index("--permission-mode") + 1] == "read-only"
    assert argv[argv.index("--approval-policy") + 1] == "never"
    assert res.backend_note.endswith("permission-mode=read-only; approval-policy=never")
    assert "workspace-write" not in argv and "danger-full-access" not in argv

    # 2) workspace_rw WITH effective scope -> workspace-write + write-grant ID (no path in note).
    ctx, res, argv = run(
        1, "workspace_rw", lambda ws: [str(ws)], "grant-ws-123",
        ["仅工作区读写", "workspace_rw", "进程级 `workspace-write`", "OS temp 例外"],
    )
    assert str(ctx.workspace_dir) in adapter._build_prompt(ctx)
    assert argv[argv.index("--permission-mode") + 1] == "workspace-write"
    assert argv[argv.index("--approval-policy") + 1] == "never"
    assert "permission-mode=workspace-write; approval-policy=never; write-grant=grant-ws-123" in res.backend_note
    assert str(ctx.workspace_dir) not in res.backend_note
    assert "danger-full-access" not in argv

    # 3) workspace_rw WITHOUT effective scope -> fail-closed read-only.
    ctx, res, argv = run(2, "workspace_rw", [], "grant-without-scope", ["严格只读（read-only）"])
    assert argv[argv.index("--permission-mode") + 1] == "read-only"
    assert argv[argv.index("--approval-policy") + 1] == "never"
    assert res.backend_note.endswith("permission-mode=read-only; approval-policy=never")
    assert "write-grant=" not in res.backend_note and "workspace-write" not in argv

    # 4) full_rw -> danger-full-access + approval never + honest no-os-blacklist note.
    ctx, res, argv = run(
        3, "full_rw", [], None,
        ["高风险完全读写模式", "full_rw", "danger-full-access", "无 OS 级黑名单硬拦截"],
    )
    assert argv[argv.index("--permission-mode") + 1] == "danger-full-access"
    assert argv[argv.index("--approval-policy") + 1] == "never"
    assert res.backend_note.endswith(
        "permission-mode=danger-full-access; approval-policy=never; no-os-blacklist"
    )
    assert "workspace-write" not in argv

    # 5) Missing / invalid / wrong-type permission_mode fail-closed even if stray scope exists.
    for i, bad in enumerate([None, "", "bogus", "danger-full-access", 123], start=4):
        ctx, res, argv = run(i, bad, lambda ws: [str(ws)], "stray-grant", ["严格只读（read-only）"])
        assert argv[argv.index("--permission-mode") + 1] == "read-only", f"bad mode {bad!r}"
        assert argv[argv.index("--approval-policy") + 1] == "never"
        assert res.backend_note.endswith("permission-mode=read-only; approval-policy=never")
        assert "write-grant=" not in res.backend_note
        assert "workspace-write" not in argv and "danger-full-access" not in argv


def test_headless_needs_owner_input_and_current_stage_passthrough(tmp_path):
    raw_owner = (
        "请主人拍板。\n\n```coral-control\n"
        + json.dumps({
            "kind": "proposal", "reply_to": None, "refs": [], "mentions": ["owner"],
            "needs_owner_input": True, "owner_question": "选 A 还是 B？",
        }, ensure_ascii=False)
        + "\n```"
    )
    adapter = make_adapter(tmp_path / "ask", extra_env={"FAKE_DSH_FINAL_TEXT": raw_owner, "FAKE_DSH_MODE": "success"})
    ctx = make_ctx(tmp_path / "ask", dispatch_id="ask-owner")
    ctx.permission_mode = "read_only"
    ctx.current_stage = 2
    res = asyncio.run(adapter.dispatch(ctx))
    assert res.kind == "proposal" and res.needs_owner_input is True
    assert res.owner_question == "选 A 还是 B？"
    assert "coral-control" not in res.content and "请主人拍板" in res.content
    assert "control_parsed=True" in res.backend_note

    # current_stage=2 must block approving a Stage-1 ready_to_finish message.
    old_ready = {"seq": 2, "msg_id": "d" * 32, "sender": "xiaoqi", "kind": "ready_to_finish", "stage": 1, "content": "阶段1交付"}
    raw_cross = (
        "试图跨阶段批准。\n\n```coral-control\n"
        + json.dumps({"kind": "approved_done", "reply_to": old_ready["msg_id"], "mentions": ["owner"]})
        + "\n```"
    )
    adapter2 = make_adapter(tmp_path / "stage", extra_env={"FAKE_DSH_FINAL_TEXT": raw_cross, "FAKE_DSH_MODE": "success"})
    ctx2 = make_ctx(tmp_path / "stage", dispatch_id="ask-stage", messages=[old_ready])
    ctx2.permission_mode = "read_only"
    ctx2.current_stage = 2
    res2 = asyncio.run(adapter2.dispatch(ctx2))
    assert res2.kind == "review" and res2.reply_to is None and res2.needs_owner_input is False
    assert "cross-stage" in res2.backend_note


def test_headless_prompt_injects_unconsumed_owner_messages_untruncated_and_stage(tmp_path, monkeypatch):
    monkeypatch.setenv("CORAL_DISABLE_MEMORY_INJECTION", "1")
    long_owner = "主人超长暂停期补充：" + ("A" * 2400) + "【TAIL-UNCONSUMED-OK】"
    msgs = [
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd", "content": "旧任务", "stage": 1},
        {"seq": 2, "msg_id": "m2", "sender": "xiaoyu", "kind": "proposal", "content": "旧已消费回复", "stage": 1},
        {"seq": 3, "msg_id": "m3", "sender": "owner", "kind": "chat", "content": long_owner, "stage": 1},
        {"seq": 4, "msg_id": "m4", "sender": "owner", "kind": "chat", "content": "第二条暂停消息", "stage": 1},
    ]
    for seq in range(5, 41):
        msgs.append({
            "seq": seq, "msg_id": f"h{seq}", "sender": "xiaoqi" if seq % 2 else "xiaoyu",
            "kind": "chat", "content": f"后续历史消息 {seq}", "stage": 1,
        })
    adapter = make_adapter(tmp_path / "inject")
    ctx = make_ctx(tmp_path / "inject", messages=msgs)
    ctx.permission_mode = "read_only"
    ctx.unconsumed_owner_anchor_seq = 2
    ctx.current_stage = 2
    prompt = adapter._build_prompt(ctx)
    assert "Stage 2" in prompt
    assert "暂停期间新增的主人消息（共 2 条，seq=3..4" in prompt
    assert long_owner in prompt  # >2400 chars protected from 1800-char truncation
    assert "【TAIL-UNCONSUMED-OK】" in prompt and "第二条暂停消息" in prompt
    assert prompt.index("【TAIL-UNCONSUMED-OK】") < prompt.index("第二条暂停消息")
    # seq=3/4 fell outside the last-24 window (last-24 starts at seq=17), yet are re-injected in order.
    assert "[seq=3 | id=m3 | owner | kind=chat]" in prompt
    assert "[seq=4 | id=m4 | owner | kind=chat]" in prompt
    assert prompt.index("[seq=3 | id=m3") < prompt.index("[seq=4 | id=m4")
    assert "后续历史消息 40" in prompt


def test_headless_forwards_pause_boundary_seq_for_dual_bucket_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("CORAL_DISABLE_MEMORY_INJECTION", "1")
    msgs = [
        {"seq": 1, "msg_id": "d1", "sender": "owner", "kind": "owner_cmd", "content": "最初任务-1", "stage": 1},
        {"seq": 2, "msg_id": "d2", "sender": "xiaoyu", "kind": "proposal", "content": "已消费正式回复-2", "stage": 1},
        {"seq": 3, "msg_id": "d3", "sender": "owner", "kind": "chat", "content": "暂停前未消费-3", "stage": 1},
        {"seq": 4, "msg_id": "d4", "sender": "system", "kind": "report", "content": "暂停报告-4", "stage": 1},
        {"seq": 5, "msg_id": "d5", "sender": "owner", "kind": "chat", "content": "暂停后新增-5", "stage": 1},
    ]
    adapter = make_adapter(tmp_path / "pause_dual")
    ctx = make_ctx(tmp_path / "pause_dual", messages=msgs)
    ctx.permission_mode = "read_only"
    ctx.unconsumed_owner_anchor_seq = 2
    ctx.pause_boundary_seq = 3
    ctx.current_stage = 1
    prompt = adapter._build_prompt(ctx)
    post_marker = "## ⏸️ 暂停期间新增的主人消息"
    pre_marker = "## 📌 暂停前尚未消费的主人消息"
    assert post_marker in prompt and pre_marker in prompt
    post_start = prompt.index(post_marker)
    pre_start = prompt.index(pre_marker)
    post_section = prompt[post_start:prompt.find("\n## ", post_start + len(post_marker))]
    pre_section = prompt[pre_start:prompt.find("\n## ", pre_start + len(pre_marker))]
    assert "（共 1 条，seq=5，" in post_section and "暂停后新增-5" in post_section
    assert "（共 1 条，seq=3，" in pre_section and "暂停前未消费-3" in pre_section
    assert "暂停前未消费-3" not in post_section and "暂停后新增-5" not in pre_section
    assert "最初任务-1" not in post_section and "最初任务-1" not in pre_section
    assert "已消费正式回复-2" not in post_section and "已消费正式回复-2" not in pre_section

    # Legacy single-bucket mode remains unchanged when pause_boundary_seq is None.
    ctx.pause_boundary_seq = None
    legacy_prompt = adapter._build_prompt(ctx)
    assert "暂停期间新增的主人消息（共 2 条，seq=3..5" in legacy_prompt
    assert pre_marker not in legacy_prompt


def _session_line(session_id: str) -> str:
    return json.dumps({"type": "session", "sessionId": session_id, "cwd": "C:/ws"}) + "\n"


def _final_line(session_id: str, text: str) -> str:
    return json.dumps(
        {
            "type": "final",
            "sessionId": session_id,
            "reason": {"kind": "completed"},
            "text": text,
        },
        ensure_ascii=False,
    ) + "\n"


def test_transient_stream_closed_retries_once_with_same_session(tmp_path, monkeypatch):
    monkeypatch.setattr(headless_mod, "TRANSIENT_STREAM_RETRY_DELAY_SEC", 0.01)
    adapter = make_adapter(tmp_path)
    calls: list[str | None] = []

    async def fake_invoke(ctx, **kwargs):
        calls.append(kwargs["session_id"])
        sid = kwargs["session_id"] or "session-retry-1"
        if len(calls) == 1:
            return (
                1,
                _session_line(sid),
                "STREAM_CLOSED: DeepSeek Messages stream ended before message_stop",
            )
        return 0, _session_line(sid) + _final_line(sid, "恢复后的正常回复"), ""

    monkeypatch.setattr(adapter, "_invoke_cli", fake_invoke)
    ctx = make_ctx(tmp_path, timeout=10.0, trigger_session_id="session-retry-1")
    result = asyncio.run(adapter.dispatch(ctx))
    assert calls == ["session-retry-1", "session-retry-1"]
    assert result.session_id == "session-retry-1"
    assert result.session_restarted is False
    assert "恢复后的正常回复" in result.content
    assert "transient_stream_retry=true" in result.backend_note


def test_transient_stream_regex_rejects_bare_transport_prose(tmp_path, monkeypatch):
    cls = HeadlessCliAdapter
    assert cls._is_transient_stream_error("", "STREAM_CLOSED")
    assert cls._is_transient_stream_error("", "stream ended before message_stop")
    assert cls._is_transient_stream_error("", '{"error":{"code":"TRANSPORT"}}')
    assert cls._is_transient_stream_error("", "code=TRANSPORT")
    assert not cls._is_transient_stream_error("", "warning: TRANSPORT layer initialized")
    assert not cls._is_transient_stream_error("", "normal answer mentions TRANSPORT")
    assert not cls._is_transient_stream_error(
        _session_line("sid") + _final_line("sid", "partial final answer"),
        "STREAM_CLOSED",
    )

    adapter = make_adapter(tmp_path)
    calls: list[str | None] = []

    async def fake_invoke(ctx, **kwargs):
        calls.append(kwargs["session_id"])
        return 1, _session_line("session-x"), "warning: TRANSPORT layer initialized"

    monkeypatch.setattr(adapter, "_invoke_cli", fake_invoke)
    with pytest.raises(AdapterError):
        asyncio.run(adapter.dispatch(make_ctx(tmp_path, timeout=10.0)))
    assert len(calls) == 1


def test_valid_final_prevents_transient_stream_retry(tmp_path, monkeypatch):
    adapter = make_adapter(tmp_path)
    calls: list[str | None] = []

    async def fake_invoke(ctx, **kwargs):
        calls.append(kwargs["session_id"])
        return (
            1,
            _session_line("session-x") + _final_line("session-x", "already produced partial answer"),
            "STREAM_CLOSED: stream ended before message_stop",
        )

    monkeypatch.setattr(adapter, "_invoke_cli", fake_invoke)
    with pytest.raises(AdapterError):
        asyncio.run(adapter.dispatch(make_ctx(tmp_path, timeout=10.0)))
    assert len(calls) == 1


def test_transient_stream_retry_skipped_when_deadline_too_short(tmp_path, monkeypatch):
    adapter = make_adapter(tmp_path)
    calls: list[str | None] = []

    async def fake_invoke(ctx, **kwargs):
        calls.append(kwargs["session_id"])
        return 1, _session_line("session-x"), "STREAM_CLOSED: stream ended before message_stop"

    monkeypatch.setattr(adapter, "_invoke_cli", fake_invoke)
    with pytest.raises(AdapterError):
        asyncio.run(adapter.dispatch(make_ctx(tmp_path, timeout=2.0)))
    assert len(calls) == 1


def test_transient_stream_retry_failure_is_bounded_and_redacted(tmp_path, monkeypatch):
    monkeypatch.setattr(headless_mod, "TRANSIENT_STREAM_RETRY_DELAY_SEC", 0.01)
    secret = "sk-test-super-secret-key-1234567890"
    adapter = make_adapter(tmp_path, api_key=secret)
    calls: list[str | None] = []

    async def fake_invoke(ctx, **kwargs):
        calls.append(kwargs["session_id"])
        return 1, _session_line("session-x"), f"STREAM_CLOSED: stream ended before message_stop {secret}"

    monkeypatch.setattr(adapter, "_invoke_cli", fake_invoke)
    with pytest.raises(AdapterError) as ei:
        asyncio.run(adapter.dispatch(make_ctx(tmp_path, timeout=10.0)))
    assert len(calls) == 2
    msg = str(ei.value)
    assert secret not in msg and "sk-" not in msg
