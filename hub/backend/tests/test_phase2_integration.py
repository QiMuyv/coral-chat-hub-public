from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.adapters import HeadlessCliAdapter
from backend.config import Settings
from backend.main import create_app
from xiaoqi_adapter import AntigravityQ1Adapter

from conftest import create_room, get_messages, get_room, open_hub, start_room, wait_for, wait_room

FAKE_CLI = Path(__file__).with_name("fake_headless_cli.py")


class FakeQ1ConversationServer:
    """Minimal local Antigravity ConversationService fake with dynamic coral-control replies."""

    def __init__(self, brain_dir: Path, expected_csrf: str = "phase2-fake-csrf-secret-0001"):
        self.brain_dir = brain_dir
        self.expected_csrf = expected_csrf
        self.conversations: dict[str, dict[str, Any]] = {}
        self.created_requests: list[dict[str, Any]] = []
        self.archived_ids: list[str] = []
        self._counter = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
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
                if self.headers.get("x-antigravity-csrf-token", "") != outer.expected_csrf:
                    self._send_json(403, {"error": "invalid csrf"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path.endswith("/CreateConversation"):
                    outer._counter += 1
                    cid = f"phase2-conv-{outer._counter:04d}"
                    outer.created_requests.append(body)
                    prompt = "\n".join(str(p.get("text", "")) for p in body.get("prompt", []) if isinstance(p, dict))
                    reply = outer._make_reply(prompt)
                    outer.conversations[cid] = {"polls": 0, "reply": reply}
                    self._send_json(200, {"conversation": {"id": cid, "state": {"runState": "RUN_STATE_RUNNING"}}})
                    return
                if self.path.endswith("/GetConversation"):
                    cid = body.get("conversationId", "")
                    rec = outer.conversations.get(cid)
                    if not rec:
                        self._send_json(404, {"error": "not found"})
                        return
                    rec["polls"] += 1
                    if rec["polls"] >= 1:
                        logs_dir = outer.brain_dir / cid / ".system_generated" / "logs"
                        logs_dir.mkdir(parents=True, exist_ok=True)
                        lines = [
                            json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hi"}),
                            json.dumps(
                                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": rec["reply"]},
                                ensure_ascii=False,
                            ),
                        ]
                        (logs_dir / "transcript_full.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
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
                if self.path.endswith("/ListConversations"):
                    self._send_json(200, {"conversations": []})
                    return
                self._send_json(404, {"error": f"unknown route {self.path}"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.address = f"127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def _make_reply(self, prompt: str) -> str:
        if "待双签申请" in prompt:
            m = re.search(r"msg_id = ([0-9a-fA-F-]+)", prompt)
            if m:
                return (
                    "已独立核对全部交付与证据，双签通过，准予结案。\n\n```coral-control\n"
                    + json.dumps({"kind": "approved_done", "reply_to": m.group(1), "refs": [], "mentions": ["owner"]}, ensure_ascii=False)
                    + "\n```"
                )
        return (
            "复核意见：方案方向正确，建议补充交付清单与验证证据后再申请结案。\n\n```coral-control\n"
            + json.dumps({"kind": "review", "reply_to": None, "refs": [], "mentions": ["xiaoyu"]}, ensure_ascii=False)
            + "\n```"
        )

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _dispatch_rows(settings: Settings, room_id: str) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM dispatches WHERE room_id=? ORDER BY turn_no", (room_id,)).fetchall()]
    finally:
        con.close()


def test_q1_bridge_endpoints_auth_redaction_health_and_validation(hub_factory):
    csrf = "phase2-csrf-super-secret-token-xyz789"
    with hub_factory(
        name="q1bridge",
        dsh_cli_command=[sys.executable, str(FAKE_CLI)],
    ) as (client, tokens, headers, settings):
        # Initial health: v1.1 shape, Q1 not configured yet, headless ready via explicit fake CLI command.
        h = client.get("/api/health").json()
        assert h["version"] == "1.1.0"
        assert h["adapters"]["xiaoqi"] == "antigravity_q1|manual|mock"
        assert h["adapters"]["xiaoyu"] == "headless|mock|manual"
        assert h["adapters"]["xiaoqi_q1_ready"] is False
        assert h["adapters"]["xiaoyu_headless_ready"] is True

        assert client.get("/api/adapters/xiaoqi/q1-bridge").status_code == 401
        s0 = client.get("/api/adapters/xiaoqi/q1-bridge", headers=headers["xiaoyu"])
        assert s0.status_code == 200 and s0.json()["configured"] is False and s0.json()["source"] == "none"
        assert "csrf_token" not in s0.text

        payload = {
            "ls_address": "127.0.0.1:2088", "csrf_token": csrf, "project_id": "proj-123",
            "brain_dir": str(settings.data_dir / "brain"), "model": "pro", "auto_archive": True,
        }
        # xiaoyu may read but never write the bridge.
        assert client.post("/api/adapters/xiaoqi/q1-bridge", json=payload, headers=headers["xiaoyu"]).status_code == 403
        # Non-loopback rejected and never echoes csrf_token.
        bad = client.post("/api/adapters/xiaoqi/q1-bridge", json={**payload, "ls_address": "evil.example:2088"}, headers=headers["owner"])
        assert bad.status_code == 400 and csrf not in bad.text
        # Validation errors also scrub csrf_token from echoes.
        invalid_model = client.post("/api/adapters/xiaoqi/q1-bridge", json={**payload, "model": "nope"}, headers=headers["owner"])
        assert invalid_model.status_code == 422 and csrf not in invalid_model.text

        # xiaoqi token is allowed to persist the bridge (no restart needed).
        ok = client.post("/api/adapters/xiaoqi/q1-bridge", json=payload, headers=headers["xiaoqi"])
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["configured"] is True and body["source"] == "bridge_file"
        assert body["ls_address"] == "127.0.0.1:2088" and body["model"] == "pro" and body["auto_archive"] is True
        assert csrf not in ok.text and "csrf_token" not in body
        assert settings.data_dir.joinpath("q1_bridge.local.json").is_file()
        assert "csrf_token" not in client.get("/api/adapters/xiaoqi/q1-bridge", headers=headers["owner"]).text
        assert client.get("/api/adapters/xiaoqi/q1-bridge", headers=headers["owner"]).json()["configured"] is True
        h2 = client.get("/api/health").json()
        assert h2["adapters"]["xiaoqi_q1_ready"] is True and h2["adapters"]["xiaoyu_headless_ready"] is True
        assert csrf not in json.dumps(h2)


def test_q1_antigravity_auto_dual_sign_end_to_end_with_headless_structured(tmp_path):
    root = tmp_path / "phase2e2e"
    settings = Settings.for_test(root, api_key="phase2-test-key", dsh_cli_command=[sys.executable, str(FAKE_CLI)])
    settings.data_dir.mkdir(parents=True)
    brain = tmp_path / "q1_brain"
    server = FakeQ1ConversationServer(brain, expected_csrf="phase2-e2e-csrf-secret-555")
    bridge_file = settings.data_dir / "q1_bridge.local.json"
    q1_adapter = AntigravityQ1Adapter(
        bridge_file=bridge_file, poll_interval_sec=0.02, transcript_wait_sec=1.0, rpc_timeout_sec=5.0,
        # This legacy Phase-2 fake server only implements Create/Get/Update/List (no
        # agentapi send-message route); keep this stateless regression explicit.
        # Persistent Hub lifecycle is covered by test_persistent_sessions.py.
        persistent_sessions=False,
    )
    headless_adapter = HeadlessCliAdapter(
        api_key="phase2-test-key", dsh_home=settings.dsh_home, rooms_dir=settings.rooms_dir,
        command=[sys.executable, str(FAKE_CLI)], extra_env={"FAKE_DSH_MODE": "structured"},
    )
    app = create_app(settings, adapter_overrides={
        ("xiaoqi", "antigravity_q1"): q1_adapter,
        ("xiaoyu", "headless"): headless_adapter,
    })
    try:
        with TestClient(app) as client:
            tokens = json.loads(settings.tokens_file.read_text(encoding="utf-8"))
            headers = {role: {"Authorization": f"Bearer {tok}"} for role, tok in tokens.items()}
            # Configure bridge via API (also asserts csrf never appears in response).
            cfg = client.post("/api/adapters/xiaoqi/q1-bridge", headers=headers["owner"], json={
                "ls_address": server.address, "csrf_token": server.expected_csrf,
                "project_id": "proj-phase2", "brain_dir": str(brain), "model": "pro", "auto_archive": True,
            })
            assert cfg.status_code == 200, cfg.text
            assert server.expected_csrf not in cfg.text
            assert client.get("/api/health").json()["adapters"]["xiaoqi_q1_ready"] is True
            assert client.get("/api/health").json()["adapters"]["xiaoyu_headless_ready"] is True

            created = create_room(
                client, headers, title="Phase2 真实双自动双签闭环", starter="xiaoyu", max_turns=6,
                adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
                initial_prompt="请两位自动完成方案→复核→双签结案，全程简短中文，不调用工具。",
            )
            rid = created["room"]["id"]
            start_room(client, headers, rid)
            data = wait_for(
                lambda: (lambda d: d if d["room"]["status"] != "RUNNING" else None)(get_room(client, headers, rid)),
                timeout=20.0, interval=0.05, message="Phase2 dual-auto room did not finish",
            )
            room = data["room"]
            assert room["status"] == "COMPLETED", data
            assert room["turn_count"] == 4 and room["max_turns"] == 6
            assert room["last_agent_sender"] == "xiaoqi" and room["next_speaker"] is None
            msgs = get_messages(client, headers, rid)
            assert [m["kind"] for m in msgs] == ["owner_cmd", "proposal", "review", "ready_to_finish", "approved_done"]
            assert [m["sender"] for m in msgs] == ["owner", "xiaoyu", "xiaoqi", "xiaoyu", "xiaoqi"]
            ready = msgs[3]
            approved = msgs[4]
            assert approved["reply_to"] == ready["msg_id"]
            assert ready["refs"] == ["C:\\CoralChatHub\\tasks\\phase2_fake_summary.md"]
            for m in msgs[:5]:
                assert "coral-control" not in m["content"], m
            report = data["latest_report"]
            assert report["final_status"] == "COMPLETED" and report["turn_count"] == 4
            assert report["ready_msg_id"] == ready["msg_id"] and report["approved_msg_id"] == approved["msg_id"]
            assert report["deliverables"] == ready["refs"] and report["open_risks"] == []
            assert Path(report["summary_md_path"]).is_file()
            assert rid in Path(report["summary_md_path"]).read_text(encoding="utf-8")
            dispatches = _dispatch_rows(settings, rid)
            assert [d["status"] for d in dispatches] == ["completed"] * 4
            assert [d["runtime_backend"] for d in dispatches] == [
                "dsh-headless-cli", "antigravity_q1:pro", "dsh-headless-cli", "antigravity_q1:pro",
            ]
            assert len(server.created_requests) == 2
            assert all(r.get("model") == "pro" and r.get("projectId") == "proj-phase2" for r in server.created_requests)
            assert len(server.archived_ids) == 2
            # No secrets leaked into API payload or persisted messages.
            whole_api = json.dumps(data, ensure_ascii=False) + json.dumps(msgs, ensure_ascii=False)
            assert server.expected_csrf not in whole_api and "phase2-test-key" not in whole_api
    finally:
        server.close()


def test_approvals_endpoints_owner_only_and_listing(hub_factory):
    with hub_factory(name="approvals") as (client, tokens, headers, settings):
        created = create_room(client, headers, title="审批接口测试", starter="xiaoyu")
        rid = created["room"]["id"]
        assert client.get(f"/api/rooms/{rid}/approvals").status_code == 401
        empty = client.get(f"/api/rooms/{rid}/approvals", headers=headers["xiaoyu"])
        assert empty.status_code == 200 and empty.json() == {"approvals": []}
        body = {"scope": ["C:\\CoralChatHub\\rooms\\R-TEST\\workspace"], "ttl_sec": 1800}
        denied = client.post(f"/api/rooms/{rid}/approvals", json=body, headers=headers["xiaoqi"])
        assert denied.status_code == 403
        ok = client.post(f"/api/rooms/{rid}/approvals", json=body, headers=headers["owner"])
        assert ok.status_code == 200, ok.text
        approval = ok.json()["approval"]
        assert set(approval) == {"id", "room_id", "scope", "status", "approved_by", "expires_at", "created_at"}
        assert approval["room_id"] == rid and approval["scope"] == body["scope"]
        assert approval["status"] == "approved" and approval["approved_by"] == "owner"
        assert approval["expires_at"] > approval["created_at"]
        listed = client.get(f"/api/rooms/{rid}/approvals", headers=headers["xiaoyu"])
        assert listed.status_code == 200 and listed.json()["approvals"] == [approval]
        assert client.post(f"/api/rooms/{rid}/approvals", json=body, headers=headers["owner"]).status_code == 200
        assert len(client.get(f"/api/rooms/{rid}/approvals", headers=headers["owner"]).json()["approvals"]) == 2
        assert client.get("/api/rooms/R-NOPE/approvals", headers=headers["owner"]).status_code == 404
        assert client.post("/api/rooms/R-NOPE/approvals", json=body, headers=headers["owner"]).status_code == 404
        bad = client.post(f"/api/rooms/{rid}/approvals", json={"scope": "not-a-list", "ttl_sec": 1800}, headers=headers["owner"])
        assert bad.status_code == 422


def test_antigravity_q1_unconfigured_fails_closed(hub_factory):
    with hub_factory(name="q1noconfig") as (client, tokens, headers, settings):
        created = create_room(
            client, headers, title="Q1 未配置 fail-closed", starter="xiaoqi", max_turns=2,
            adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="manual",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        data = wait_room(client, headers, rid, status="PAUSED_ERROR", timeout=5)
        # T-20261225-08 §3.2: failed dispatch commits no formal reply -> 0 turns consumed.
        assert data["room"]["turn_count"] == 0 and data["room"]["active_speaker"] is None
        assert data["latest_report"]["final_status"] == "PAUSED_ERROR"
        assert "Q1 bridge is not configured" in " ".join(data["latest_report"]["open_risks"])
        msgs = get_messages(client, headers, rid)
        assert [m["kind"] for m in msgs] == ["owner_cmd"]
        assert all(m["sender"] != "xiaoqi" for m in msgs)
