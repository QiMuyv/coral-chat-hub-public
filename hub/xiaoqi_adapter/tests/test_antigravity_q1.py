"""Offline unit & integration tests for AntigravityQ1Adapter and Structured Turn Protocol.

Spins up a local fake Connect HTTP+JSON ConversationService server on 127.0.0.1
plus a disposable brain_dir JSONL transcript writer — zero network calls, zero
paid quota usage, zero touches to real hub/data/.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from backend.adapters.base import (
    AdapterProtocolError,
    AdapterTimeout,
    AdapterUnavailable,
    DispatchContext,
)
from xiaoqi_adapter import (
    AntigravityQ1Adapter,
    build_turn_prompt,
    is_loopback_address,
    load_q1_config,
    parse_structured_reply,
    save_q1_bridge,
)


class _FakeConversationServer:
    def __init__(self, brain_dir: Path, expected_csrf: str = "fake-csrf-secret-99999"):
        self.brain_dir = brain_dir
        self.expected_csrf = expected_csrf
        self.conversations: dict[str, dict[str, Any]] = {}
        self.next_reply_text: str = "默认回复"
        self.polls_before_idle: int = 1
        self.never_idle: bool = False
        self.write_transcript: bool = True
        self.create_delay_sec: float = 0.0
        self.archived_ids: list[str] = []
        self.created_requests: list[dict[str, Any]] = []
        self._counter = 0

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                csrf = self.headers.get("x-antigravity-csrf-token", "")
                if csrf != outer.expected_csrf:
                    self._send_json(403, {"error": "invalid csrf"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path.endswith("/ListConversations"):
                    self._send_json(200, {"conversations": []})
                    return
                if self.path.endswith("/CreateConversation"):
                    outer._counter += 1
                    cid = f"fake-conv-{outer._counter:04d}"
                    outer.created_requests.append(body)
                    if outer.create_delay_sec > 0:
                        time.sleep(outer.create_delay_sec)
                    outer.conversations[cid] = {"polls": 0, "reply": outer.next_reply_text}
                    self._send_json(
                        200,
                        {"conversation": {"id": cid, "state": {"runState": "RUN_STATE_RUNNING"}}},
                    )
                    return
                if self.path.endswith("/GetConversation"):
                    cid = body.get("conversationId", "")
                    rec = outer.conversations.get(cid)
                    if not rec:
                        self._send_json(404, {"error": "not found"})
                        return
                    rec["polls"] += 1
                    if not outer.never_idle and rec["polls"] >= outer.polls_before_idle:
                        if outer.write_transcript:
                            logs_dir = outer.brain_dir / cid / ".system_generated" / "logs"
                            logs_dir.mkdir(parents=True, exist_ok=True)
                            lines = [
                                json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hi"}),
                                json.dumps(
                                    {
                                        "step_index": 1,
                                        "source": "MODEL",
                                        "type": "PLANNER_RESPONSE",
                                        "status": "DONE",
                                        "content": rec["reply"],
                                    },
                                    ensure_ascii=False,
                                ),
                            ]
                            (logs_dir / "transcript_full.jsonl").write_text(
                                "\n".join(lines) + "\n", encoding="utf-8"
                            )
                        self._send_json(200, {"id": cid, "state": {"runState": "RUN_STATE_IDLE"}})
                    else:
                        self._send_json(200, {"id": cid, "state": {"runState": "RUN_STATE_RUNNING"}})
                    return
                if self.path.endswith("/UpdateConversation"):
                    cid = body.get("conversationId", "")
                    if (body.get("annotations") or {}).get("archived") is True:
                        outer.archived_ids.append(cid)
                    self._send_json(200, {"id": cid, "annotations": body.get("annotations", {})})
                    return
                self._send_json(404, {"error": f"unknown route {self.path}"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.address = f"127.0.0.1:{self.httpd.server_address[1]}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _make_ctx(tmp_path: Path, messages: list[dict[str, Any]] | None = None, timeout_sec: float = 10.0) -> DispatchContext:
    return DispatchContext(
        dispatch_id="disp-001",
        room_id="R-20261225-99",
        room={
            "id": "R-20261225-99",
            "title": "Phase 2 双自动联调测试",
            "task_mode": "discuss",
            "max_turns": 6,
            "stop_criteria": "达成一致并双签",
        },
        messages=messages or [],
        agent="xiaoqi",
        other_agent="xiaoyu",
        turn_no=2,
        timeout_sec=timeout_sec,
        trigger_session_id=None,
        workspace_dir=tmp_path / "workspace",
        write_scope=[],
    )


def test_loopback_validation_and_bridge_secret_redaction(tmp_path: Path) -> None:
    assert is_loopback_address("localhost:2088") is True
    assert is_loopback_address("127.0.0.1:8765") is True
    assert is_loopback_address("example.com:2088") is False
    assert is_loopback_address("http://localhost:2088") is False
    assert is_loopback_address("192.168.1.5:2088") is False

    bridge = tmp_path / "q1_bridge.local.json"
    secret = "super-secret-csrf-token-xyz"
    with pytest.raises(ValueError):
        save_q1_bridge(bridge, {"ls_address": "evil.example:2088", "csrf_token": secret})

    status = save_q1_bridge(
        bridge,
        {
            "ls_address": "localhost:2088",
            "csrf_token": secret,
            "project_id": "proj-1",
            "brain_dir": str(tmp_path / "brain"),
            "model": "pro",
        },
    )
    assert status["configured"] is True
    assert status["source"] == "bridge_file"
    assert secret not in json.dumps(status)

    cfg = load_q1_config(bridge_file=bridge, env={})
    assert cfg.configured is True
    assert cfg.csrf_token == secret
    assert cfg.model == "pro"


def test_protocol_parsing_happy_and_failsafe() -> None:
    ready_msg = {
        "seq": 3,
        "msg_id": "msg-ready-1",
        "sender": "xiaoyu",
        "kind": "ready_to_finish",
        "content": "小雨交卷啦",
    }

    # Valid cross-agent approval
    raw_ok = (
        "独立核对完毕，双签通过！\n\n"
        "```coral-control\n"
        '{"kind": "approved_done", "reply_to": "msg-ready-1", "refs": ["tasks/report.md"], "mentions": ["owner"]}\n'
        "```"
    )
    parsed = parse_structured_reply(raw_ok, agent="xiaoqi", messages=[ready_msg])
    assert parsed.control_parsed is True
    assert parsed.kind == "approved_done"
    assert parsed.reply_to == "msg-ready-1"
    assert parsed.refs == ["tasks/report.md"]
    assert parsed.mentions == ["owner"]
    assert "coral-control" not in parsed.content

    # Self-approval attempt degrades safely to review instead of crashing room
    self_ready = {**ready_msg, "msg_id": "msg-self", "sender": "xiaoqi"}
    raw_self = (
        "自己给自己过一下\n```coral-control\n"
        '{"kind": "approved_done", "reply_to": "msg-self"}\n```'
    )
    parsed_self = parse_structured_reply(raw_self, agent="xiaoqi", messages=[self_ready])
    assert parsed_self.kind == "review"
    assert parsed_self.reply_to is None
    assert parsed_self.downgrade_reason and "self-approval" in parsed_self.downgrade_reason

    # Malformed JSON degrades cleanly to chat
    raw_bad = "正常内容\n```coral-control\n{broken json\n```"
    parsed_bad = parse_structured_reply(raw_bad, agent="xiaoqi", messages=[])
    assert parsed_bad.kind == "chat"
    assert parsed_bad.control_parsed is False
    assert "正常内容" in parsed_bad.content

    # Prompt includes latest ready msg hint
    prompt = build_turn_prompt(
        agent="xiaoqi",
        room={"id": "R-1", "title": "测试", "task_mode": "discuss", "max_turns": 6, "stop_criteria": "双签"},
        messages=[ready_msg],
        turn_no=4,
    )
    assert "msg-ready-1" in prompt
    assert "coral-control" in prompt


def test_q1_adapter_end_to_end_dual_sign_and_archive(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    srv = _FakeConversationServer(brain)
    try:
        bridge = tmp_path / "q1_bridge.local.json"
        save_q1_bridge(
            bridge,
            {
                "ls_address": srv.address,
                "csrf_token": srv.expected_csrf,
                "project_id": "proj-test",
                "brain_dir": str(brain),
                "model": "flash",
                "auto_archive": True,
            },
        )
        srv.polls_before_idle = 2
        srv.next_reply_text = (
            "本天才核对完了，双签通过！🐾\n\n"
            "```coral-control\n"
            '{"kind": "approved_done", "reply_to": "yu-ready-42", "refs": ["tasks/out.md"]}\n'
            "```"
        )
        adapter = AntigravityQ1Adapter(
            bridge_file=bridge, poll_interval_sec=0.02, transcript_wait_sec=1.0, env={}
        )
        ping_res = asyncio.run(adapter.ping())
        assert ping_res["reachable"] is True
        assert srv.expected_csrf not in json.dumps(ping_res)

        ctx = _make_ctx(
            tmp_path,
            messages=[
                {
                    "seq": 3,
                    "msg_id": "yu-ready-42",
                    "sender": "xiaoyu",
                    "kind": "ready_to_finish",
                    "content": "小雨准备结案",
                }
            ],
        )
        result = asyncio.run(adapter.dispatch(ctx))
        assert result.kind == "approved_done"
        assert result.reply_to == "yu-ready-42"
        assert result.refs == ["tasks/out.md"]
        assert result.runtime_backend == "antigravity_q1:flash"
        assert "coral-control" not in result.content
        assert srv.archived_ids == ["fake-conv-0001"]
        assert srv.created_requests[0]["projectId"] == "proj-test"
        assert srv.created_requests[0]["model"] == "flash"
    finally:
        srv.close()


def test_q1_adapter_fail_closed_timeout_and_cancel(tmp_path: Path) -> None:
    # Unconfigured fails closed
    adapter_empty = AntigravityQ1Adapter(bridge_file=tmp_path / "missing.json", env={})
    with pytest.raises(AdapterUnavailable):
        asyncio.run(adapter_empty.dispatch(_make_ctx(tmp_path)))

    # Bad CSRF fails closed and never leaks secret
    brain = tmp_path / "brain"
    srv = _FakeConversationServer(brain, expected_csrf="real-csrf-123")
    try:
        bridge = tmp_path / "q1_bridge.local.json"
        save_q1_bridge(
            bridge,
            {
                "ls_address": srv.address,
                "csrf_token": "wrong-csrf-secret-777",
                "brain_dir": str(brain),
            },
        )
        adapter_bad = AntigravityQ1Adapter(bridge_file=bridge, poll_interval_sec=0.02, env={})
        with pytest.raises(AdapterUnavailable) as exc_info:
            asyncio.run(adapter_bad.dispatch(_make_ctx(tmp_path)))
        assert "wrong-csrf-secret-777" not in str(exc_info.value)

        # Hot-reload bridge with valid CSRF & test timeout cleanup
        save_q1_bridge(
            bridge,
            {
                "ls_address": srv.address,
                "csrf_token": "real-csrf-123",
                "brain_dir": str(brain),
            },
        )
        srv.never_idle = True
        with pytest.raises(AdapterTimeout):
            asyncio.run(adapter_bad.dispatch(_make_ctx(tmp_path, timeout_sec=0.12)))
        assert "fake-conv-0001" in srv.archived_ids

        # Missing transcript raises AdapterProtocolError
        srv.never_idle = False
        srv.write_transcript = False
        adapter_fast = AntigravityQ1Adapter(
            bridge_file=bridge, poll_interval_sec=0.02, transcript_wait_sec=0.15, env={}
        )
        with pytest.raises(AdapterProtocolError):
            asyncio.run(adapter_fast.dispatch(_make_ctx(tmp_path, timeout_sec=2.0)))
    finally:
        srv.close()


def test_q1_port_drift_presend_self_heal_and_generation_bump(tmp_path: Path) -> None:
    import socket

    # Allocate a guaranteed-closed loopback port to simulate stale port after reboot.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    dead_port = sock.getsockname()[1]
    sock.close()

    brain = tmp_path / "brain"
    srv = _FakeConversationServer(brain, expected_csrf="new-rotated-csrf-after-reboot")
    try:
        bridge = tmp_path / "q1_bridge.local.json"
        save_q1_bridge(
            bridge,
            {
                "ls_address": f"127.0.0.1:{dead_port}",
                "csrf_token": "stale-old-csrf-before-reboot",
                "brain_dir": str(brain),
                "model": "pro",
            },
        )
        srv.next_reply_text = "端口漂移自愈成功！\n```coral-control\n{\"kind\": \"chat\"}\n```"
        rediscover_calls = []

        def _simulate_hook_refresh() -> None:
            rediscover_calls.append(1)
            save_q1_bridge(
                bridge,
                {
                    "ls_address": srv.address,
                    "csrf_token": srv.expected_csrf,
                    "brain_dir": str(brain),
                    "model": "pro",
                },
            )

        adapter = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            retry_backoff_sec=0.01,
            env={},
            on_rediscover=_simulate_hook_refresh,
        )
        result = asyncio.run(adapter.dispatch(_make_ctx(tmp_path)))
        assert result.kind == "chat"
        assert "端口漂移自愈成功" in result.content
        assert len(rediscover_calls) == 1
        assert len(srv.created_requests) == 1  # zero ghost conversations!

        disc = adapter.discovery_status()
        assert disc["discovery"] == "ok"
        assert disc["generation"] >= 2
        assert disc["last_refresh_at"] is not None
        assert "ls_address" not in disc
        assert srv.expected_csrf not in json.dumps(disc)
        assert srv.address not in json.dumps(disc)
    finally:
        srv.close()


def test_q1_rotated_csrf_and_post_send_timeout_no_ghost_session(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    srv = _FakeConversationServer(brain, expected_csrf="fresh-csrf-2026")
    try:
        bridge = tmp_path / "q1_bridge.local.json"
        save_q1_bridge(
            bridge,
            {
                "ls_address": srv.address,
                "csrf_token": "old-csrf-2025",
                "brain_dir": str(brain),
                "model": "flash",
            },
        )
        srv.next_reply_text = "刷新凭据后一次通过"

        def _refresh_csrf() -> None:
            save_q1_bridge(
                bridge,
                {
                    "ls_address": srv.address,
                    "csrf_token": srv.expected_csrf,
                    "brain_dir": str(brain),
                    "model": "flash",
                },
            )

        adapter = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            retry_backoff_sec=0.0,
            rpc_timeout_sec=2.0,
            env={},
            on_rediscover=_refresh_csrf,
        )
        res = asyncio.run(adapter.dispatch(_make_ctx(tmp_path)))
        assert res.content == "刷新凭据后一次通过"
        assert len(srv.created_requests) == 1

        # Post-send timeout MUST NOT retry CreateConversation (no ghost session!).
        srv.created_requests.clear()
        srv.create_delay_sec = 0.6
        adapter_timeout = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            retry_backoff_sec=0.0,
            rpc_timeout_sec=2.0,
            env={},
        )
        # Override rpc_timeout directly below server delay to trigger httpx.TimeoutException
        adapter_timeout.rpc_timeout_sec = 0.15
        with pytest.raises(AdapterTimeout) as exc_info:
            asyncio.run(adapter_timeout.dispatch(_make_ctx(tmp_path, timeout_sec=5.0)))
        assert getattr(exc_info.value, "retryable", False) is False
        assert len(srv.created_requests) == 1
        assert srv.address not in str(exc_info.value)
        assert srv.expected_csrf not in str(exc_info.value)
    finally:
        srv.close()


def test_hook_sync_q1_idempotent_and_gated(tmp_path: Path) -> None:
    from xiaoqi_adapter.hook_sync_q1 import sync_from_env

    bridge = tmp_path / "q1_bridge.local.json"
    env1 = {
        "ANTIGRAVITY_LS_ADDRESS": "localhost:6779",
        "ANTIGRAVITY_CSRF_TOKEN": "hook-csrf-secret-1",
        "ANTIGRAVITY_PROJECT_ID": "proj-1",
        "CORAL_XIAOQI_MODEL": "flash",
    }
    # First SessionStart writes bridge
    assert sync_from_env(bridge_file=bridge, env=env1, hook_payload={"hookEventName": "SessionStart"}) is True
    assert load_q1_config(bridge_file=bridge, env={}).ls_address == "localhost:6779"
    assert load_q1_config(bridge_file=bridge, env={}).model == "flash"

    # Identical env skips disk write
    assert sync_from_env(bridge_file=bridge, env=env1, hook_payload={"hookEventName": "SessionStart"}) is False

    # PreInvocation with invocationNum > 0 is debounced
    env2 = {**env1, "ANTIGRAVITY_LS_ADDRESS": "localhost:7880", "ANTIGRAVITY_CSRF_TOKEN": "hook-csrf-secret-2"}
    assert sync_from_env(bridge_file=bridge, env=env2, hook_payload={"hookEventName": "PreInvocation", "invocationNum": 2}) is False
    assert load_q1_config(bridge_file=bridge, env={}).ls_address == "localhost:6779"

    # PreInvocation with invocationNum == 0 syncs rotated port while preserving model
    assert sync_from_env(bridge_file=bridge, env=env2, hook_payload={"hookEventName": "PreInvocation", "invocationNum": 0}) is True
    cfg2 = load_q1_config(bridge_file=bridge, env={})
    assert cfg2.ls_address == "localhost:7880"
    assert cfg2.csrf_token == "hook-csrf-secret-2"
    assert cfg2.model == "flash"


def test_t09_dual_bucket_pause_highlight_and_legacy_compat() -> None:
    from backend.turns import partition_unconsumed_owner_messages
    from xiaoqi_adapter.protocol import build_turn_prompt

    long_pre = "暂停前未消费超长消息：" + ("P" * 2300) + "【PRE-TAIL-OK】"
    long_post = "暂停期间新增超长消息：" + ("N" * 2300) + "【POST-TAIL-OK】"
    messages = [
        {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd", "content": "历史已消费", "stage": 1},
        {"seq": 5, "msg_id": "m5", "sender": "xiaoyu", "kind": "proposal", "content": "正式回复", "stage": 1},
        {"seq": 6, "msg_id": "m6", "sender": "owner", "kind": "chat", "content": long_pre, "stage": 1},
        {"seq": 7, "msg_id": "m7", "sender": "owner", "kind": "chat", "content": long_post, "stage": 1},
        {"seq": 8, "msg_id": "m8", "sender": "owner", "kind": "chat", "content": "暂停后第二条", "stage": 1},
    ]
    pre, post = partition_unconsumed_owner_messages(messages, unconsumed_anchor_seq=5, pause_boundary_seq=6)
    assert [m["seq"] for m in pre] == [6]
    assert [m["seq"] for m in post] == [7, 8]

    room = {"id": "R-20261226-09", "title": "双桶测试", "room_type": "task", "task_mode": "discuss", "max_turns": 6}
    prompt_dual = build_turn_prompt(
        agent="xiaoqi",
        room=room,
        messages=messages,
        turn_no=2,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        unconsumed_owner_anchor_seq=5,
        pause_boundary_seq=6,
    )
    assert "## ⏸️ 暂停期间新增的主人消息（共 2 条，seq=7..8" in prompt_dual
    assert "## 📌 暂停前尚未消费的主人消息（共 1 条，seq=6" in prompt_dual
    assert "【POST-TAIL-OK】" in prompt_dual and "【PRE-TAIL-OK】" in prompt_dual
    assert "历史已消费" not in prompt_dual.split("## 群聊上下文")[0]

    # When only post-pause exists, pre-pause bucket stays hidden.
    prompt_post_only = build_turn_prompt(
        agent="xiaoqi",
        room=room,
        messages=messages,
        turn_no=2,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        unconsumed_owner_anchor_seq=6,
        pause_boundary_seq=6,
    )
    assert "## ⏸️ 暂停期间新增的主人消息（共 2 条，seq=7..8" in prompt_post_only
    assert "## 📌 暂停前尚未消费的主人消息" not in prompt_post_only

    # Legacy single-bucket compatibility (pause_boundary_seq=None).
    prompt_legacy = build_turn_prompt(
        agent="xiaoqi",
        room=room,
        messages=messages,
        turn_no=2,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
        unconsumed_owner_anchor_seq=5,
        pause_boundary_seq=None,
    )
    assert "## ⏸️ 暂停期间新增的主人消息（共 3 条，seq=6..8" in prompt_legacy
    assert "## 📌 暂停前尚未消费的主人消息" not in prompt_legacy


def test_t09_default_q1_model_is_flash(tmp_path: Path) -> None:
    cfg_default = load_q1_config(bridge_file=tmp_path / "missing.json", env={})
    assert cfg_default.model == "flash"
    saved = save_q1_bridge(
        tmp_path / "bridge.json",
        {"ls_address": "127.0.0.1:12345", "csrf_token": "tok-flash-test"},
    )
    assert saved["model"] == "flash"


# ---------------------------------------------------------------------------
# T-20261226-10 Stage A Evidence Tests: Persistent Sessions, Fake agentapi,
# Incremental Transcript + Real Host Model Extraction, Self-Heal & Guards
# ---------------------------------------------------------------------------


class _PersistentFakeConversationServer:
    """Extended fake ConversationService supporting annotations.archived, HTTP 5xx,
    multi-turn transcript appending, and per-step host `model` metadata."""

    def __init__(self, brain_dir: Path, expected_csrf: str = "fake-csrf-t10-secret"):
        self.brain_dir = brain_dir
        self.expected_csrf = expected_csrf
        self.conversations: dict[str, dict[str, Any]] = {}
        self.next_reply_text: str = "首轮回复"
        self.next_host_model: str = "gemini-helium-tiered-xhigh"
        self.force_get_status: int | None = None
        self.write_transcript: bool = True
        self.archived_ids: list[str] = []
        self.created_requests: list[dict[str, Any]] = []
        self._counter = 0

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                csrf = self.headers.get("x-antigravity-csrf-token", "")
                if csrf != outer.expected_csrf:
                    self._send_json(403, {"error": "invalid csrf"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path.endswith("/CreateConversation"):
                    outer._counter += 1
                    cid = f"persist-conv-{outer._counter:04d}"
                    outer.created_requests.append(body)
                    outer.conversations[cid] = {
                        "archived": False,
                        "step_index": 0,
                        "pending_reply": outer.next_reply_text,
                        "pending_model": outer.next_host_model,
                    }
                    self._send_json(
                        200,
                        {"conversation": {"id": cid, "state": {"runState": "RUN_STATE_RUNNING"}}},
                    )
                    return
                if self.path.endswith("/GetConversation"):
                    if outer.force_get_status is not None:
                        self._send_json(outer.force_get_status, {"error": f"forced {outer.force_get_status}"})
                        return
                    cid = body.get("conversationId", "")
                    rec = outer.conversations.get(cid)
                    if not rec:
                        self._send_json(404, {"error": "not found"})
                        return
                    if rec.get("pending_reply") is not None and outer.write_transcript:
                        outer.append_turn_transcript(
                            cid,
                            user_text="turn-input",
                            model_reply=rec["pending_reply"],
                            host_model=rec.get("pending_model", ""),
                        )
                        rec["pending_reply"] = None
                    self._send_json(
                        200,
                        {
                            "id": cid,
                            "state": {"runState": "RUN_STATE_IDLE"},
                            "annotations": {"archived": bool(rec["archived"])},
                        },
                    )
                    return
                if self.path.endswith("/UpdateConversation"):
                    cid = body.get("conversationId", "")
                    rec = outer.conversations.get(cid)
                    if not rec:
                        self._send_json(404, {"error": "not found"})
                        return
                    if (body.get("annotations") or {}).get("archived") is True:
                        rec["archived"] = True
                        outer.archived_ids.append(cid)
                    self._send_json(200, {"id": cid, "annotations": body.get("annotations", {})})
                    return
                self._send_json(404, {"error": f"unknown route {self.path}"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.address = f"127.0.0.1:{self.httpd.server_address[1]}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def append_turn_transcript(self, cid: str, *, user_text: str, model_reply: str, host_model: str) -> None:
        rec = self.conversations[cid]
        logs_dir = self.brain_dir / cid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        path = logs_dir / "transcript_full.jsonl"
        step_u = rec["step_index"]
        step_m = step_u + 1
        rec["step_index"] = step_m + 1
        lines = [
            json.dumps(
                {"step_index": step_u, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": user_text},
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "step_index": step_m,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": host_model,
                    "content": model_reply,
                },
                ensure_ascii=False,
            ),
        ]
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _write_fake_agentapi(tmp_path: Path, brain_dir: Path, log_file: Path, *, mode: str = "ok") -> list[str]:
    import sys

    script = tmp_path / f"fake_agentapi_{mode}.py"
    script.write_text(
        f"""
import json, os, sys, time
from pathlib import Path

log_file = Path({str(log_file)!r})
brain_dir = Path({str(brain_dir)!r})
mode = {mode!r}

record = {{
    "argv": sys.argv[1:],
    "antigravity_env": {{k: v for k, v in os.environ.items() if k.upper().startswith("ANTIGRAVITY_")}},
}}
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(record, ensure_ascii=False) + "\\n")

if mode == "sleep":
    time.sleep(10)
    sys.exit(0)
if mode == "fail":
    sys.stderr.write("send failed csrf=" + os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "") + "\\n")
    sys.exit(2)

# mode == "ok": append Turn 2 reply with new host model to transcript_full.jsonl
assert sys.argv[1] == "send-message"
cid = sys.argv[2]
content = sys.argv[3]
logs_dir = brain_dir / cid / ".system_generated" / "logs"
logs_dir.mkdir(parents=True, exist_ok=True)
tf = logs_dir / "transcript_full.jsonl"
existing = tf.read_text(encoding="utf-8").splitlines() if tf.is_file() else []
next_step = len(existing)
new_lines = [
    json.dumps({{"step_index": next_step, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": content}}, ensure_ascii=False),
    json.dumps({{
        "step_index": next_step + 1,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "model": "gemini-4-hydrogen-tiered-high",
        "content": "第二轮增量续聊收到！🐾\\n```coral-control\\n{{\\"kind\\": \\"chat\\"}}\\n```",
    }}, ensure_ascii=False),
]
with tf.open("a", encoding="utf-8", newline="\\n") as fh:
    fh.write("\\n".join(new_lines) + "\\n")
print("sent ok")
""".lstrip(),
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


def test_t10_persistent_session_lifecycle_fake_agentapi_and_real_model(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    srv = _PersistentFakeConversationServer(brain)
    log_file = tmp_path / "agentapi_calls.jsonl"
    fake_cmd = _write_fake_agentapi(tmp_path, brain, log_file, mode="ok")
    index_path = tmp_path / "context_cache" / "R-20261226-10" / "index.md"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("# Index\n", encoding="utf-8")

    try:
        bridge = tmp_path / "q1_bridge.local.json"
        save_q1_bridge(
            bridge,
            {
                "ls_address": srv.address,
                "csrf_token": srv.expected_csrf,
                "brain_dir": str(brain),
                "model": "flash",
                "auto_archive": True,
            },
        )
        srv.next_reply_text = '首轮 bootstrap 收到！\n```coral-control\n{"kind": "chat"}\n```'
        srv.next_host_model = "gemini-helium-tiered-xhigh"

        poisoned_env = {
            "CORAL_DISABLE_MEMORY_INJECTION": "1",
            "ANTIGRAVITY_CONVERSATION_ID": "parent-conv-must-strip",
            "ANTIGRAVITY_ROOT_CONVERSATION_ID": "root-conv-must-strip",
            "ANTIGRAVITY_EXTRA_LEAK": "leak-must-strip",
        }
        adapter = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            transcript_wait_sec=1.0,
            env=poisoned_env,
            persistent_sessions=True,
            agentapi_command=fake_cmd,
        )

        # Turn 1: bootstrap_indexed -> creates persistent session, does NOT archive it!
        msgs_t1 = [
            {"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "owner_cmd", "content": "第一句你好", "stage": 1},
        ]
        ctx1 = DispatchContext(
            dispatch_id="d-t1",
            room_id="R-20261226-10",
            room={"id": "R-20261226-10", "title": "持久会话测试", "room_type": "chat", "task_mode": "discuss", "max_turns": 0},
            messages=msgs_t1,
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=1,
            timeout_sec=10.0,
            trigger_session_id=None,
            workspace_dir=tmp_path / "ws",
            context_cache_index_path=index_path,
            context_cache_latest_seq=1,
            current_stage=1,
        )
        res1 = asyncio.run(adapter.dispatch(ctx1))
        assert res1.session_id == "persist-conv-0001"
        assert res1.context_mode == "bootstrap_indexed"
        assert res1.resolved_model == "gemini-helium-tiered-xhigh"
        assert "host_model=gemini-helium-tiered-xhigh" in res1.backend_note
        assert res1.session_meta and res1.session_meta["mode"] == "persistent"
        assert res1.session_meta["stage"] == 1
        assert res1.session_meta["archived"] is False
        assert srv.archived_ids == []
        assert len(srv.created_requests) == 1

        # Turn 2: incremental continuation via fake agentapi -> only new reply & NEW host model!
        msgs_t2 = msgs_t1 + [
            {"seq": 2, "msg_id": "m2", "sender": "xiaoqi", "kind": "chat", "content": res1.content, "stage": 1},
            {"seq": 3, "msg_id": "m3", "sender": "owner", "kind": "chat", "content": "第二句\n多行中文验证", "stage": 1},
        ]
        ctx2 = DispatchContext(
            dispatch_id="d-t2",
            room_id="R-20261226-10",
            room={"id": "R-20261226-10", "title": "持久会话测试", "room_type": "chat", "task_mode": "discuss", "max_turns": 0},
            messages=msgs_t2,
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=2,
            timeout_sec=10.0,
            trigger_session_id=res1.session_id,
            workspace_dir=tmp_path / "ws",
            last_delivered_seq=2,
            session_meta=res1.session_meta,
            context_cache_index_path=index_path,
            context_cache_latest_seq=3,
            current_stage=1,
        )
        res2 = asyncio.run(adapter.dispatch(ctx2))
        assert res2.session_id == "persist-conv-0001"
        assert res2.session_restarted is False
        assert res2.context_mode == "incremental"
        assert res2.prompt_chars < res1.prompt_chars
        assert "第二轮增量续聊收到" in res2.content
        # Must extract Turn 2's NEW model (flash/hydrogen), NOT Turn 1's old model (pro/helium)!
        assert res2.resolved_model == "gemini-4-hydrogen-tiered-high"
        assert "host_model=gemini-4-hydrogen-tiered-high" in res2.backend_note
        assert len(srv.created_requests) == 1  # No new CreateConversation!
        assert srv.archived_ids == []  # Still alive!

        # Inspect fake agentapi invocation: no --as-user, clean env, multiline Chinese intact.
        calls = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        assert len(calls) == 1
        argv = calls[0]["argv"]
        assert argv[0] == "send-message" and argv[1] == "persist-conv-0001"
        assert all("--as-user" not in tok for tok in argv)
        assert "第二句\n多行中文验证" in argv[2]
        assert set(calls[0]["antigravity_env"].keys()) == {"ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN"}

        # close_session archives cleanly and is idempotent on missing/already-archived conv.
        assert asyncio.run(adapter.close_session("persist-conv-0001", reason="completed")) is True
        assert srv.archived_ids == ["persist-conv-0001"]
        assert asyncio.run(adapter.close_session("nonexistent-conv-404", reason="delete")) is True
    finally:
        srv.close()


def test_t10_legacy_room_upgrade_self_heal_and_5xx_no_parallel_session(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    srv = _PersistentFakeConversationServer(brain)
    log_file = tmp_path / "agentapi_stage_reuse_calls.jsonl"
    fake_cmd = _write_fake_agentapi(tmp_path, brain, log_file, mode="ok")
    index_path = tmp_path / "context_cache" / "R-20261225-02" / "index.md"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("# R-02 Index\n", encoding="utf-8")

    try:
        bridge = tmp_path / "q1_bridge.local.json"
        save_q1_bridge(
            bridge,
            {"ls_address": srv.address, "csrf_token": srv.expected_csrf, "brain_dir": str(brain), "model": "flash"},
        )
        srv.next_reply_text = '无缝接管成功\n```coral-control\n{"kind": "chat"}\n```'
        adapter = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            transcript_wait_sec=1.0,
            env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
            persistent_sessions=True,
            agentapi_command=fake_cmd,
        )

        # 1. Legacy room R-20261225-02: trigger_session_id exists but session_meta is empty -> skip & create new!
        ctx_legacy = DispatchContext(
            dispatch_id="d-legacy",
            room_id="R-20261225-02",
            room={"id": "R-20261225-02", "title": "老交流房", "room_type": "chat", "task_mode": "discuss", "max_turns": 0},
            messages=[{"seq": 68, "msg_id": "m68", "sender": "owner", "kind": "chat", "content": "继续聊", "stage": 1}],
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=10,
            timeout_sec=10.0,
            trigger_session_id="old-archived-ephemeral-id",
            workspace_dir=tmp_path / "ws",
            session_meta={},  # Legacy stateless room has no persistent metadata
            context_cache_index_path=index_path,
            context_cache_latest_seq=68,
            current_stage=1,
        )
        res_legacy = asyncio.run(adapter.dispatch(ctx_legacy))
        assert res_legacy.session_id == "persist-conv-0001"
        assert res_legacy.session_restarted is True
        assert res_legacy.context_mode == "bootstrap_indexed"
        assert srv.archived_ids == []

        # 2. HTTP 500 on GetConversation MUST raise retryable AdapterUnavailable & NEVER create duplicate session!
        srv.force_get_status = 500
        ctx_500 = DispatchContext(
            dispatch_id="d-500",
            room_id="R-20261225-02",
            room={"id": "R-20261225-02", "title": "老交流房", "room_type": "chat", "task_mode": "discuss", "max_turns": 0},
            messages=[{"seq": 69, "msg_id": "m69", "sender": "owner", "kind": "chat", "content": "测试500", "stage": 1}],
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=11,
            timeout_sec=10.0,
            trigger_session_id=res_legacy.session_id,
            workspace_dir=tmp_path / "ws",
            last_delivered_seq=68,
            session_meta=res_legacy.session_meta,
            context_cache_index_path=index_path,
            context_cache_latest_seq=69,
            current_stage=1,
        )
        with pytest.raises(AdapterUnavailable) as exc500:
            asyncio.run(adapter.dispatch(ctx_500))
        assert getattr(exc500.value, "retryable", False) is True
        assert len(srv.created_requests) == 1  # Zero parallel session!
        srv.force_get_status = None

        # 3. Model switch (flash -> pro): creates new persistent session AND archives old unarchived session!
        save_q1_bridge(
            bridge,
            {"ls_address": srv.address, "csrf_token": srv.expected_csrf, "brain_dir": str(brain), "model": "pro"},
        )
        res_switch = asyncio.run(adapter.dispatch(ctx_500))
        assert res_switch.session_id == "persist-conv-0002"
        assert res_switch.session_restarted is True
        assert res_switch.session_meta["model"] == "pro"
        assert "persist-conv-0001" in srv.archived_ids

        # 4. Manually archived conversation on host -> auto self-heal to persist-conv-0003!
        srv.conversations["persist-conv-0002"]["archived"] = True
        ctx_archived = DispatchContext(
            dispatch_id="d-arch",
            room_id="R-20261225-02",
            room={"id": "R-20261225-02", "title": "老交流房", "room_type": "chat", "task_mode": "discuss", "max_turns": 0},
            messages=[{"seq": 70, "msg_id": "m70", "sender": "owner", "kind": "chat", "content": "手删了重来", "stage": 1}],
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=12,
            timeout_sec=10.0,
            trigger_session_id="persist-conv-0002",
            workspace_dir=tmp_path / "ws",
            last_delivered_seq=69,
            session_meta=res_switch.session_meta,
            context_cache_index_path=index_path,
            context_cache_latest_seq=70,
            current_stage=1,
        )
        res_healed = asyncio.run(adapter.dispatch(ctx_archived))
        assert res_healed.session_id == "persist-conv-0003"
        assert res_healed.session_restarted is True
        assert res_healed.context_mode == "bootstrap_indexed"

        # 5. Stage advance (stage 1 -> stage 2): room-level lifecycle reuses same session incrementally!
        ctx_stage2 = DispatchContext(
            dispatch_id="d-s2",
            room_id="R-20261225-02",
            room={"id": "R-20261225-02", "title": "老交流房", "room_type": "task", "task_mode": "discuss", "max_turns": 10},
            messages=[{"seq": 71, "msg_id": "m71", "sender": "owner", "kind": "owner_cmd", "content": "开启第二阶段", "stage": 2}],
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=13,
            timeout_sec=10.0,
            trigger_session_id=res_healed.session_id,
            workspace_dir=tmp_path / "ws",
            last_delivered_seq=70,
            session_meta=res_healed.session_meta,
            context_cache_index_path=index_path,
            context_cache_latest_seq=71,
            current_stage=2,
        )
        res_s2 = asyncio.run(adapter.dispatch(ctx_stage2))
        assert res_s2.session_id == "persist-conv-0003"
        assert res_s2.session_restarted is False
        assert res_s2.context_mode == "incremental"
        assert res_s2.session_meta["stage"] == 2
        assert res_s2.session_meta["archived"] is False
        assert res_s2.session_meta["invalidated"] is False
        assert "persist-conv-0003" not in srv.archived_ids
        assert len(srv.created_requests) == 3  # No new CreateConversation!
        calls = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        assert len(calls) == 1
        assert calls[0]["argv"][0] == "send-message" and calls[0]["argv"][1] == "persist-conv-0003"
        assert "开启第二阶段" in calls[0]["argv"][2] and "Stage 2" in calls[0]["argv"][2]

        # 6. Missing `stage` field in session_meta still reuses the room session across stages.
        meta_no_stage = {k: v for k, v in res_s2.session_meta.items() if k != "stage"}
        ctx_stage3 = DispatchContext(
            dispatch_id="d-s3",
            room_id="R-20261225-02",
            room={"id": "R-20261225-02", "title": "老交流房", "room_type": "task", "task_mode": "discuss", "max_turns": 16},
            messages=[{"seq": 72, "msg_id": "m72", "sender": "owner", "kind": "owner_cmd", "content": "开启第三阶段", "stage": 3}],
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=14,
            timeout_sec=10.0,
            trigger_session_id=res_s2.session_id,
            workspace_dir=tmp_path / "ws",
            last_delivered_seq=71,
            session_meta=meta_no_stage,
            context_cache_index_path=index_path,
            context_cache_latest_seq=72,
            current_stage=3,
        )
        res_s3 = asyncio.run(adapter.dispatch(ctx_stage3))
        assert res_s3.session_id == "persist-conv-0003"
        assert res_s3.session_restarted is False
        assert res_s3.context_mode == "incremental"
        assert res_s3.session_meta["stage"] == 3
        assert "persist-conv-0003" not in srv.archived_ids
        assert len(srv.created_requests) == 3
        calls_after = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        assert len(calls_after) == 2
        assert "开启第三阶段" in calls_after[1]["argv"][2] and "Stage 3" in calls_after[1]["argv"][2]
    finally:
        srv.close()


def test_t10_agentapi_timeout_no_retry_oversized_pointer_and_bat_unwrap(tmp_path: Path) -> None:
    from xiaoqi_adapter.antigravity_q1 import (
        MAX_AGENTAPI_CONTENT_CHARS,
        _unwrap_windows_agentapi_bat,
        resolve_agentapi_command,
    )

    brain = tmp_path / "brain"
    srv = _PersistentFakeConversationServer(brain)
    log_sleep = tmp_path / "sleep_calls.jsonl"
    sleep_cmd = _write_fake_agentapi(tmp_path, brain, log_sleep, mode="sleep")
    log_ok = tmp_path / "ok_calls.jsonl"
    ok_cmd = _write_fake_agentapi(tmp_path, brain, log_ok, mode="ok")
    log_fail = tmp_path / "fail_calls.jsonl"
    fail_cmd = _write_fake_agentapi(tmp_path, brain, log_fail, mode="fail")

    try:
        bridge = tmp_path / "q1_bridge.local.json"
        save_q1_bridge(
            bridge,
            {"ls_address": srv.address, "csrf_token": srv.expected_csrf, "brain_dir": str(brain), "model": "flash"},
        )
        # Seed an active persistent conversation on the fake server
        srv.conversations["persist-live-1"] = {"archived": False, "step_index": 0, "pending_reply": None, "pending_model": ""}
        srv.append_turn_transcript("persist-live-1", user_text="t1", model_reply="old", host_model="old-m")
        active_meta = {"mode": "persistent", "stage": 1, "model": "flash", "archived": False, "invalidated": False}

        # 1. Timeout kills process tree, NEVER retries, NEVER archives healthy room session.
        adapter_sleep = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
            persistent_sessions=True,
            agentapi_command=sleep_cmd,
            agentapi_timeout_sec=1.0,
        )
        ctx_sleep = DispatchContext(
            dispatch_id="d-sleep",
            room_id="R-20261226-10",
            room={"id": "R-20261226-10", "title": "超时", "room_type": "chat", "task_mode": "discuss", "max_turns": 0},
            messages=[{"seq": 2, "msg_id": "m2", "sender": "owner", "kind": "chat", "content": "ping", "stage": 1}],
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=2,
            timeout_sec=1.2,
            trigger_session_id="persist-live-1",
            workspace_dir=tmp_path / "ws",
            last_delivered_seq=1,
            session_meta=active_meta,
            current_stage=1,
        )
        with pytest.raises(AdapterTimeout) as exc_to:
            asyncio.run(adapter_sleep.dispatch(ctx_sleep))
        assert getattr(exc_to.value, "retryable", False) is False
        assert len(log_sleep.read_text(encoding="utf-8").splitlines()) == 1
        assert "persist-live-1" not in srv.archived_ids

        # 2. Failed agentapi redacts CSRF token from error output.
        adapter_fail = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
            persistent_sessions=True,
            agentapi_command=fail_cmd,
        )
        with pytest.raises(AdapterUnavailable) as exc_fail:
            asyncio.run(adapter_fail.dispatch(ctx_sleep))
        assert srv.expected_csrf not in str(exc_fail.value)
        assert "persist-live-1" not in srv.archived_ids

        # 3. Oversized incremental owner message (>24k chars) switches cleanly to exact chunk pointer!
        cache_dir = tmp_path / "context_cache" / "R-20261226-10"
        (cache_dir / "chunks").mkdir(parents=True, exist_ok=True)
        index_file = cache_dir / "index.md"
        index_file.write_text(
            f"# Index\nCache Dir: {cache_dir}\n\n| 2 | m2 | 1 | owner | chat | 30000 | | 超长日志 | chunks/seq_0001_0050.md#L10-L88 |\n",
            encoding="utf-8",
        )
        adapter_ok = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            transcript_wait_sec=1.0,
            env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
            persistent_sessions=True,
            agentapi_command=ok_cmd,
        )
        ctx_huge = DispatchContext(
            dispatch_id="d-huge",
            room_id="R-20261226-10",
            room={"id": "R-20261226-10", "title": "超长日志", "room_type": "chat", "task_mode": "discuss", "max_turns": 0},
            messages=[
                {"seq": 1, "msg_id": "m1", "sender": "xiaoqi", "kind": "chat", "content": "hi", "stage": 1},
                {"seq": 2, "msg_id": "m2", "sender": "owner", "kind": "chat", "content": "L" * 28000, "stage": 1},
            ],
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=2,
            timeout_sec=10.0,
            trigger_session_id="persist-live-1",
            workspace_dir=tmp_path / "ws",
            unconsumed_owner_anchor_seq=1,
            pause_boundary_seq=1,
            last_delivered_seq=1,
            session_meta=active_meta,
            context_cache_index_path=index_file,
            context_cache_latest_seq=2,
            current_stage=1,
        )
        res_huge = asyncio.run(adapter_ok.dispatch(ctx_huge))
        assert res_huge.prompt_chars < MAX_AGENTAPI_CONTENT_CHARS
        ok_calls = [json.loads(line) for line in log_ok.read_text(encoding="utf-8").splitlines()]
        assert "seq_0001_0050.md#L10-L88" in ok_calls[0]["argv"][2]
        assert "L" * 500 not in ok_calls[0]["argv"][2]

        # 4. Forbidden --as-user in CORAL_AGENTAPI_COMMAND is rejected fail-closed.
        cmd_bad, note_bad = resolve_agentapi_command(env={"CORAL_AGENTAPI_COMMAND": '["agentapi", "--as-user"]'})
        assert cmd_bad is None and "--as-user" in note_bad

        # 5. Newly created conversation failing on missing transcript gets best-effort archived!
        srv.write_transcript = False
        adapter_orphan = AntigravityQ1Adapter(
            bridge_file=bridge,
            poll_interval_sec=0.02,
            transcript_wait_sec=0.12,
            env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
            persistent_sessions=True,
        )
        ctx_new_fail = DispatchContext(
            dispatch_id="d-new-fail",
            room_id="R-20261226-10",
            room={"id": "R-20261226-10", "title": "孤儿清理", "room_type": "chat", "task_mode": "discuss", "max_turns": 0},
            messages=[{"seq": 1, "msg_id": "m1", "sender": "owner", "kind": "chat", "content": "hi", "stage": 1}],
            agent="xiaoqi",
            other_agent="xiaoyu",
            turn_no=1,
            timeout_sec=3.0,
            trigger_session_id=None,
            workspace_dir=tmp_path / "ws",
            current_stage=1,
        )
        with pytest.raises(AdapterProtocolError):
            asyncio.run(adapter_orphan.dispatch(ctx_new_fail))
        assert "persist-conv-0001" in srv.archived_ids

        # 6. Windows .bat wrapper unwrapping helper.
        fake_exe = tmp_path / "language_server.exe"
        fake_exe.write_bytes(b"MZ")
        fake_bat = tmp_path / "agentapi.bat"
        fake_bat.write_text(f'@echo off\n"{fake_exe}" agentapi %*\n', encoding="utf-8")
        unwrapped = _unwrap_windows_agentapi_bat(fake_bat)
        if os.name == "nt":
            assert unwrapped == [str(fake_exe), "agentapi"]
    finally:
        srv.close()


def test_q1_explicit_model_id_whitelist_and_carbon_guard(tmp_path: Path) -> None:
    from xiaoqi_adapter import VALID_Q1_MODELS

    bridge = tmp_path / "bridge_models.json"
    for explicit in ("gemini-4-neon-high", "gemini-helium-tiered-xhigh", "gemini-4-hydrogen-medium", "flash"):
        assert explicit in VALID_Q1_MODELS
        saved = save_q1_bridge(
            bridge,
            {"ls_address": "127.0.0.1:12345", "csrf_token": "tok-explicit-test", "model": explicit},
        )
        assert saved["model"] == explicit
        assert load_q1_config(bridge_file=bridge, env={}).model == explicit

    # Carbon & arbitrary invalid strings stay blocked by the whitelist.
    for blocked in ("gemini-4-carbon-high", "Gemini Neon (High)", "invalid-model"):
        assert blocked not in VALID_Q1_MODELS
        with pytest.raises(ValueError):
            save_q1_bridge(
                bridge,
                {"ls_address": "127.0.0.1:12345", "csrf_token": "tok-explicit-test", "model": blocked},
            )



