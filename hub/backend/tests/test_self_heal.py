from __future__ import annotations

import json
import socket
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend.adapters import (
    AdapterError,
    AdapterProtocolError,
    AdapterTimeout,
    AdapterUnavailable,
    BaseAdapter,
    DispatchContext,
    DispatchResult,
)
from backend.config import Settings
from backend.main import create_app
from xiaoqi_adapter import AntigravityQ1Adapter, save_q1_bridge

from conftest import create_room, get_messages, get_room, start_room, wait_for, wait_room


def _db_rows(settings, table: str, room_id: str) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE room_id=? ORDER BY rowid", (room_id,)).fetchall()]
    finally:
        con.close()


def _forbidden_surface_text(client, headers, settings, rid: str, forbidden: list[str]) -> None:
    """Assert secrets never appear in health, messages, reports, dispatch/audit rows or summary."""
    data = get_room(client, headers, rid)
    msgs = get_messages(client, headers, rid)
    health = client.get("/api/health").json()
    chunks = [json.dumps(data, ensure_ascii=False), json.dumps(msgs, ensure_ascii=False), json.dumps(health, ensure_ascii=False)]
    # Do not scan raw dispatch row schema column names (e.g. trigger_session_id); scan error payloads.
    chunks.extend(
        json.dumps({"error": row.get("error"), "result_msg_id": row.get("result_msg_id")}, ensure_ascii=False)
        for row in _db_rows(settings, "dispatches", rid)
    )
    chunks.extend(json.dumps(row, ensure_ascii=False) for row in _db_rows(settings, "audit_events", rid))
    summary_path = (data.get("latest_report") or {}).get("summary_md_path")
    if summary_path and Path(summary_path).is_file():
        chunks.append(Path(summary_path).read_text(encoding="utf-8"))
    for bad in forbidden:
        for chunk in chunks:
            assert bad not in chunk, f"leaked {bad!r} in {chunk[:300]}"
    if health.get("adapters"):
        assert "ls_address" not in health["adapters"]
        assert "csrf_token" not in health["adapters"]
        assert "session_id" not in health["adapters"]


def test_adapter_error_retryable_is_backward_compatible():
    for cls in (AdapterError, AdapterUnavailable, AdapterTimeout, AdapterProtocolError):
        default = cls("boom")
        assert default.retryable is False
        assert getattr(default, "retryable", False) is False
        assert str(default) == "boom"
        flagged = cls("boom", retryable=True)
        assert flagged.retryable is True
    # xiaoqi_adapter uses setattr for compatibility; it must keep working too.
    exc = AdapterUnavailable("x")
    exc.retryable = True
    assert getattr(exc, "retryable", False) is True


def test_health_exposes_strictly_redacted_q1_discovery_summary(hub_factory):
    class DiscoveryFake(BaseAdapter):
        def __init__(self):
            self.payload = {
                "discovery": "rediscovering", "configured": True, "source": "bridge_file", "model": "pro",
                "generation": 7, "last_refresh_at": "2026-12-25T16:20:30+08:00",
                "ls_address": "127.0.0.1:59999", "csrf_token": "super-secret-csrf-health-123",
                "session_id": "fake-conv-secret-777", "port": 59999,
            }

        async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
            return DispatchResult(kind="chat", content="unused", runtime_backend="fake")

        def discovery_status(self) -> dict:
            return dict(self.payload)

        def status(self) -> dict:
            return {
                "configured": True, "source": "bridge_file", "ls_address": "127.0.0.1:59999",
                "model": "pro", "auto_archive": True, "updated_at": "2026-12-25T16:20:30+08:00",
                "csrf_token": "super-secret-csrf-health-123",
            }

    fake = DiscoveryFake()
    with hub_factory(name="health_discovery", overrides={("xiaoqi", "antigravity_q1"): fake}) as (client, tokens, headers, settings):
        h = client.get("/api/health").json()
        ad = h["adapters"]
        assert ad["xiaoqi_q1_ready"] is True and ad["xiaoqi_q1_discovery"] == "rediscovering"
        assert ad["xiaoqi_q1_generation"] == 7 and ad["xiaoqi_q1_last_refresh_at"] == "2026-12-25T16:20:30+08:00"
        # Existing health fields stay intact (100% backward compatible).
        assert isinstance(ad["xiaoqi_q1_ready"], bool) and isinstance(ad["xiaoyu_headless_ready"], bool)
        assert ad["xiaoqi"] == "antigravity_q1|manual|mock" and ad["xiaoyu"] == "headless|mock|manual"
        raw = json.dumps(h, ensure_ascii=False)
        for bad in ("59999", "127.0.0.1", "ls_address", "csrf_token", "super-secret-csrf-health-123", "fake-conv-secret-777", "session_id"):
            assert bad not in raw
        # Invalid/malicious discovery values are normalized, not echoed.
        fake.payload = {"discovery": "http://127.0.0.1:59999", "configured": True, "generation": "7; port 59999",
                        "last_refresh_at": "127.0.0.1:59999"}
        h2 = client.get("/api/health").json()
        ad2 = h2["adapters"]
        assert ad2["xiaoqi_q1_discovery"] == "ok"  # invalid enum -> fallback by configured
        assert ad2["xiaoqi_q1_generation"] == 0 and ad2["xiaoqi_q1_last_refresh_at"] is None
        raw2 = json.dumps(h2, ensure_ascii=False)
        assert "59999" not in raw2 and "127.0.0.1" not in raw2


class UnreachableQ1Adapter(BaseAdapter):
    def __init__(self, message: str):
        self.message = message
        self.calls = 0
        self.last_ctx: DispatchContext | None = None
        self.discovery = {
            "discovery": "unavailable", "configured": True, "source": "bridge_file", "model": "pro",
            "generation": 3, "last_refresh_at": "2026-12-25T16:25:00+08:00",
            "ls_address": "127.0.0.1:59999", "csrf_token": "super-secret-csrf-health-123",
            "session_id": "fake-conv-secret-777",
        }

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.calls += 1
        self.last_ctx = ctx
        raise AdapterUnavailable(self.message, retryable=True)

    def discovery_status(self) -> dict:
        return dict(self.discovery)

    def status(self) -> dict:
        return {
            "configured": True, "source": "bridge_file", "ls_address": "127.0.0.1:59999", "model": "pro",
            "auto_archive": True, "updated_at": "2026-12-25T16:25:00+08:00",
            "csrf_token": "super-secret-csrf-health-123",
        }


def test_unreachable_q1_chat_no_false_complete_no_burst_deduction_single_report_zero_leak(hub_factory):
    fake = UnreachableQ1Adapter(
        "Q1 unreachable at 127.0.0.1:59999 (port 59999) "
        "csrf=super-secret-csrf-health-123 session_id=fake-conv-secret-777 token=abc-secret-token"
    )
    forbidden = [
        "127.0.0.1", "59999", "super-secret-csrf-health-123", "fake-conv-secret-777",
        "abc-secret-token", "ls_address", "csrf_token", "session_id",
    ]
    with hub_factory(name="q1_unreachable", overrides={("xiaoqi", "antigravity_q1"): fake}) as (client, tokens, headers, settings):
        created = create_room(
            client, headers, title="Q1 持续不可达聊天室", room_type="chat", max_turns=0, burst_limit=2,
            starter="xiaoqi", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="manual",
            auto_start=True, initial_prompt="小七在吗？",
        )
        rid = created["room"]["id"]

        def state():
            return get_room(client, headers, rid)

        data = wait_for(
            lambda: (lambda d: d if fake.calls == 1 and d["room"]["status"] == "PAUSED_ERROR" else None)(state()),
            timeout=6, message="first Q1 failure did not settle",
        )
        room = data["room"]
        # 1) Never falsely completes; stays PAUSED_ERROR with a single error report.
        assert room["status"] == "PAUSED_ERROR" and room["status"] != "COMPLETED"
        assert room["active_speaker"] is None and room["waiting_for_owner"] is False
        # 2) The failed claim must not consume the chat wave budget or formal turn_count (T-20261225-08 §3.2).
        assert room["burst_remaining"] == 2 and room["next_speaker"] == "xiaoqi"
        assert room["turn_count"] == 0
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd"]
        assert data["latest_report"]["final_status"] == "PAUSED_ERROR"
        assert len(_db_rows(settings, "reports", rid)) == 1
        # 4) Zero endpoint/CSRF/session leak anywhere (health, report, dispatch, audit, summary).
        _forbidden_surface_text(client, headers, settings, rid, forbidden)
        audits = _db_rows(settings, "audit_events", rid)
        assert sum(1 for a in audits if a["event_type"] == "failure_report_scheduled") == 1
        assert sum(1 for a in audits if a["event_type"] == "failure_report_suppressed") == 0
        h = client.get("/api/health").json()["adapters"]
        assert h["xiaoqi_q1_discovery"] == "unavailable" and h["xiaoqi_q1_generation"] == 3
        assert h["xiaoqi_q1_last_refresh_at"] == "2026-12-25T16:25:00+08:00" and h["xiaoqi_q1_ready"] is True

        # Immediate retry with the SAME unreachable fingerprint within cooldown -> suppress duplicate card.
        start_room(client, headers, rid)
        wait_for(
            lambda: fake.calls == 2 and state()["room"]["status"] == "PAUSED_ERROR",
            timeout=6, message="second Q1 failure did not settle",
        )
        time.sleep(0.15)
        room2 = state()["room"]
        assert room2["status"] == "PAUSED_ERROR" and room2["burst_remaining"] == 2
        msgs2 = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs2] == ["owner_cmd"]
        assert len(_db_rows(settings, "reports", rid)) == 1
        audits = _db_rows(settings, "audit_events", rid)
        assert sum(1 for a in audits if a["event_type"] == "failure_report_suppressed") == 1
        assert sum(1 for a in audits if a["event_type"] == "room_paused_error") == 2
        _forbidden_surface_text(client, headers, settings, rid, forbidden)

        # A genuinely different failure fingerprint produces a fresh error card.
        fake.message = "Q1 authentication rejected after bridge refresh"
        start_room(client, headers, rid)
        wait_for(
            lambda: fake.calls == 3 and state()["room"]["status"] == "PAUSED_ERROR"
            and len(_db_rows(settings, "reports", rid)) == 2,
            timeout=6, message="different failure did not produce a fresh report",
        )
        room3 = state()["room"]
        assert room3["status"] == "PAUSED_ERROR" and room3["burst_remaining"] == 2
        assert len(_db_rows(settings, "reports", rid)) == 2
        latest = state()["latest_report"]
        assert latest["final_status"] == "PAUSED_ERROR" and "authentication rejected" in " ".join(latest["open_risks"])
        _forbidden_surface_text(client, headers, settings, rid, forbidden)

        # After the cooldown window, the same fingerprint may report again.
        service = client.app.state.service
        fp, _ts = service._failure_reports[rid]
        service._failure_reports[rid] = (fp, time.monotonic() - 900.0)
        start_room(client, headers, rid)
        wait_for(
            lambda: fake.calls == 4 and state()["room"]["status"] == "PAUSED_ERROR"
            and len(_db_rows(settings, "reports", rid)) == 3,
            timeout=6, message="cooldown-expired failure did not produce a new report",
        )
        assert state()["room"]["burst_remaining"] == 2
        assert len(_db_rows(settings, "reports", rid)) == 3
        _forbidden_surface_text(client, headers, settings, rid, forbidden)


class MiniQ1Server:
    """Minimal fake Antigravity ConversationService with immediate chat reply."""

    def __init__(self, brain_dir: Path, expected_csrf: str):
        self.brain_dir = brain_dir
        self.expected_csrf = expected_csrf
        self.created_requests: list[dict[str, Any]] = []
        self.archived_ids: list[str] = []
        self._counter = 0
        self.reply = "小七已在新端口上线啦。\n\n```coral-control\n" + json.dumps(
            {"kind": "chat", "reply_to": None, "refs": [], "mentions": ["owner"]}, ensure_ascii=False
        ) + "\n```"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _send(self, code: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                if self.headers.get("x-antigravity-csrf-token", "") != outer.expected_csrf:
                    self._send(403, {"error": "invalid csrf"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path.endswith("/CreateConversation"):
                    outer._counter += 1
                    cid = f"fake-conv-{outer._counter:04d}"
                    outer.created_requests.append(body)
                    logs_dir = outer.brain_dir / cid / ".system_generated" / "logs"
                    logs_dir.mkdir(parents=True, exist_ok=True)
                    lines = [
                        json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hi"}),
                        json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": outer.reply}, ensure_ascii=False),
                    ]
                    (logs_dir / "transcript_full.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
                    self._send(200, {"conversation": {"id": cid, "state": {"runState": "RUN_STATE_RUNNING"}}})
                    return
                if self.path.endswith("/GetConversation"):
                    self._send(200, {"id": body.get("conversationId", ""), "state": {"runState": "RUN_STATE_IDLE"}})
                    return
                if self.path.endswith("/UpdateConversation"):
                    cid = body.get("conversationId", "")
                    if (body.get("annotations") or {}).get("archived") is True:
                        outer.archived_ids.append(cid)
                    self._send(200, {"id": cid})
                    return
                if self.path.endswith("/ListConversations"):
                    self._send(200, {"conversations": []})
                    return
                self._send(404, {"error": "unknown route"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.address = f"127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def test_q1_port_drift_self_heals_through_hub_without_false_error(tmp_path):
    # Reserve then release a loopback port to simulate a stale port from before reboot.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    dead_port = sock.getsockname()[1]
    sock.close()

    root = tmp_path / "drift_hub"
    settings = Settings.for_test(root, api_key="phase31-test-key")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    brain = tmp_path / "brain"
    server = MiniQ1Server(brain, expected_csrf="new-csrf-after-port-drift-888")
    bridge = settings.data_dir / "q1_bridge.local.json"
    old_csrf = "stale-old-csrf-before-drift-111"
    save_q1_bridge(bridge, {
        "ls_address": f"127.0.0.1:{dead_port}", "csrf_token": old_csrf, "brain_dir": str(brain), "model": "pro",
    })
    rediscover_calls: list[int] = []

    def _refresh_bridge() -> None:
        rediscover_calls.append(1)
        save_q1_bridge(bridge, {
            "ls_address": server.address, "csrf_token": server.expected_csrf,
            "brain_dir": str(brain), "model": "pro",
        })

    adapter = AntigravityQ1Adapter(
        bridge_file=bridge, poll_interval_sec=0.02, transcript_wait_sec=1.0, rpc_timeout_sec=3.0,
        retry_backoff_sec=0.01, env={}, on_rediscover=_refresh_bridge,
    )
    app = create_app(settings, adapter_overrides={("xiaoqi", "antigravity_q1"): adapter})
    try:
        with TestClient(app) as client:
            tokens = json.loads(settings.tokens_file.read_text(encoding="utf-8"))
            headers = {role: {"Authorization": f"Bearer {tok}"} for role, tok in tokens.items()}
            created = create_room(
                client, headers, title="Q1 端口漂移自愈", room_type="chat", max_turns=0, burst_limit=1,
                starter="xiaoqi", adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="manual",
                auto_start=True, initial_prompt="小七在吗？",
            )
            rid = created["room"]["id"]
            data = wait_for(
                lambda: (lambda d: d if d["room"]["waiting_for_owner"] and len(get_messages(client, headers, rid)) == 2 else None)(get_room(client, headers, rid)),
                timeout=10, message="drift room did not receive the self-healed reply",
            )
            room = data["room"]
            assert room["status"] == "RUNNING" and room["status"] != "PAUSED_ERROR"
            assert room["turn_count"] == 1 and room["burst_remaining"] == 0 and room["next_speaker"] is None
            assert data["latest_report"] is None, "self-healed turn must not emit an error report"
            msgs = get_messages(client, headers, rid)
            assert [m["sender"] for m in msgs] == ["owner", "xiaoqi"]
            assert [m["kind"] for m in msgs] == ["owner_cmd", "chat"]
            assert "新端口上线" in msgs[1]["content"] and "coral-control" not in msgs[1]["content"]
            assert len(rediscover_calls) == 1
            assert len(server.created_requests) == 1  # zero ghost conversations
            # T-20261226-10: Hub-managed Q1 sessions are persistent; a RUNNING room
            # keeps its session alive and only archives on COMPLETED/DELETE.
            assert len(server.archived_ids) == 0
            assert not _db_rows(settings, "reports", rid)
            audits = _db_rows(settings, "audit_events", rid)
            assert not any(a["event_type"] in ("dispatch_failed", "room_paused_error", "report_generated") for a in audits)

            h = client.get("/api/health").json()["adapters"]
            assert h["xiaoqi_q1_ready"] is True and h["xiaoqi_q1_discovery"] == "ok"
            assert h["xiaoqi_q1_generation"] >= 2 and h["xiaoqi_q1_last_refresh_at"]
            raw = json.dumps(client.get("/api/health").json(), ensure_ascii=False)
            for bad in (str(dead_port), server.address, old_csrf, server.expected_csrf, "fake-conv-0001", "ls_address", "csrf_token", "session_id"):
                assert bad not in raw
            _forbidden_surface_text(client, headers, settings, rid, [str(dead_port), server.address, old_csrf, server.expected_csrf, "fake-conv-0001"])
    finally:
        server.close()
