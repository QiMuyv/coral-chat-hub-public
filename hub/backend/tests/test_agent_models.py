from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from backend.adapters import AdapterProtocolError, DispatchContext, HeadlessCliAdapter
from backend.adapters.headless import VALID_REASONING_EFFORTS, parse_headless_ndjson
from conftest import create_room, get_messages, open_hub, wait_for

FAKE_CLI = Path(__file__).with_name("fake_headless_cli.py")


def _agents(payload: dict) -> dict[str, dict]:
    return {item["agent_id"]: item for item in payload["agents"]}


def _baseline_profile(text: str = "", effort: str = "max") -> str:
    return text or (
        "- id: agent-default-model\n"
        "  name: \"@deepseek-ai/dsh-agent-default-model\"\n"
        "  config:\n"
        "    provider: deepseek-official\n"
        "    model: deepseek-flash\n"
        f"    reasoningEffort: {effort}\n"
    )


def _make_ctx(tmp_path: Path, *, effort: str | None = None, model: str | None = None) -> DispatchContext:
    return DispatchContext(
        dispatch_id="disp-model-1",
        room_id="R-TEST-01",
        room={
            "id": "R-TEST-01", "title": "模型设置测试", "task_mode": "discuss",
            "room_type": "chat", "max_turns": 0, "stop_criteria": "",
            "initial_prompt": "验证模型与强度",
        },
        messages=[{"seq": 1, "sender": "owner", "kind": "owner_cmd", "content": "验证模型与强度"}],
        agent="xiaoyu",
        other_agent="xiaoqi",
        turn_no=1,
        timeout_sec=5.0,
        trigger_session_id=None,
        workspace_dir=tmp_path / "rooms" / "R-TEST-01" / "workspace",
        write_scope=[],
        model=model,
        reasoning_effort=effort,
    )


def test_agent_models_defaults_locks_validation_and_update(tmp_path):
    with open_hub(tmp_path / "api") as (client, _tokens, headers, settings):
        chat = create_room(
            client, headers, title="模型抽屉聊天测试", room_type="chat", max_turns=0,
            adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
        )
        rid = chat["room"]["id"]

        listed = client.get(f"/api/rooms/{rid}/agent-models", headers=headers["owner"])
        assert listed.status_code == 200, listed.text
        payload = listed.json()
        assert payload["room_id"] == rid
        agents = _agents(payload)
        assert set(agents) == {"xiaoqi", "xiaoyu"}

        q1 = agents["xiaoqi"]
        assert q1["locked"] is True and q1["editable"] is False
        assert q1["can_switch_model"] is False and q1["can_switch_effort"] is False
        assert q1["apply_scope"] == "new_session_only"
        assert "新开会话" in q1["lock_reason"]

        dsh = agents["xiaoyu"]
        assert dsh["adapter"] == "headless"
        assert dsh["editable"] is True and dsh["locked"] is False
        assert dsh["model"] == "deepseek-flash"
        assert dsh["reasoning_effort"] == "low"  # chat default
        assert dsh["available_models"] == ["deepseek-flash"]
        assert dsh["available_efforts"] == list(VALID_REASONING_EFFORTS)
        assert dsh["source"] == "default"
        assert dsh["apply_scope"] == "next_turn"

        # Non-owner can read but cannot write.
        assert client.get(f"/api/rooms/{rid}/agent-models", headers=headers["xiaoqi"]).status_code == 200
        denied = client.put(
            f"/api/rooms/{rid}/agent-models/xiaoyu",
            json={"reasoning_effort": "high"},
            headers=headers["xiaoyu"],
        )
        assert denied.status_code == 403

        # Task room defaults: discuss -> high, code -> max.
        discuss = create_room(
            client, headers, title="讨论默认档", room_type="task", task_mode="discuss",
            adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
        )
        code = create_room(
            client, headers, title="编码默认档", room_type="task", task_mode="code",
            adapter_xiaoqi="antigravity_q1", adapter_xiaoyu="headless",
        )
        discuss_payload = client.get(f"/api/rooms/{discuss['room']['id']}/agent-models", headers=headers["owner"]).json()
        code_payload = client.get(f"/api/rooms/{code['room']['id']}/agent-models", headers=headers["owner"]).json()
        assert _agents(discuss_payload)["xiaoyu"]["reasoning_effort"] == "high"
        assert _agents(code_payload)["xiaoyu"]["reasoning_effort"] == "max"

        # Locked Q1 rejects both effort and model changes.
        for body in ({"reasoning_effort": "low"}, {"model": "gemini-helium-tiered-xhigh"}):
            locked = client.put(f"/api/rooms/{rid}/agent-models/xiaoqi", json=body, headers=headers["owner"])
            assert locked.status_code == 409, locked.text

        # DSH validation: whitelist, unknown fields, empty payload, unknown agent.
        assert client.put(
            f"/api/rooms/{rid}/agent-models/xiaoyu", json={"reasoning_effort": "medium"}, headers=headers["owner"]
        ).status_code == 422
        assert client.put(
            f"/api/rooms/{rid}/agent-models/xiaoyu", json={"model": "deepseek-unknown"}, headers=headers["owner"]
        ).status_code == 422
        assert client.put(
            f"/api/rooms/{rid}/agent-models/xiaoyu", json={"unexpected": 1}, headers=headers["owner"]
        ).status_code == 422
        assert client.put(
            f"/api/rooms/{rid}/agent-models/xiaoyu", json={}, headers=headers["owner"]
        ).status_code == 422
        assert client.put(
            f"/api/rooms/{rid}/agent-models/nobody", json={"reasoning_effort": "low"}, headers=headers["owner"]
        ).status_code == 404

        # Valid update persists and is audited.
        updated = client.put(
            f"/api/rooms/{rid}/agent-models/xiaoyu",
            json={"reasoning_effort": "high"},
            headers=headers["owner"],
        )
        assert updated.status_code == 200, updated.text
        entry = _agents(updated.json())["xiaoyu"]
        assert entry["reasoning_effort"] == "high"
        assert entry["source"] == "room"
        again = client.get(f"/api/rooms/{rid}/agent-models", headers=headers["owner"]).json()
        assert _agents(again)["xiaoyu"]["reasoning_effort"] == "high"

        con = sqlite3.connect(str(settings.db_path))
        try:
            rows = con.execute(
                "SELECT payload_json FROM audit_events WHERE room_id=? AND event_type='agent_model_updated' ORDER BY id",
                (rid,),
            ).fetchall()
        finally:
            con.close()
        assert rows
        audit = json.loads(rows[-1][0])
        assert audit["agent_id"] == "xiaoyu"
        assert audit["old_reasoning_effort"] == "low"
        assert audit["reasoning_effort"] == "high"
        assert audit["model"] == "deepseek-flash"


def test_agent_models_persist_across_restart_and_clean_on_delete(tmp_path):
    root = tmp_path / "persist"
    with open_hub(root) as (client, _tokens, headers, settings):
        created = create_room(
            client, headers, title="重启保留测试", room_type="chat", max_turns=0,
            adapter_xiaoqi="manual", adapter_xiaoyu="headless",
        )
        rid = created["room"]["id"]
        assert client.put(
            f"/api/rooms/{rid}/agent-models/xiaoyu",
            json={"reasoning_effort": "off"},
            headers=headers["owner"],
        ).status_code == 200

    with open_hub(root) as (client, _tokens, headers, settings):
        listed = client.get(f"/api/rooms/{rid}/agent-models", headers=headers["owner"])
        assert listed.status_code == 200, listed.text
        entry = _agents(listed.json())["xiaoyu"]
        assert entry["reasoning_effort"] == "off" and entry["source"] == "room"

        deleted = client.delete(f"/api/rooms/{rid}", headers=headers["owner"])
        assert deleted.status_code == 200, deleted.text
        con = sqlite3.connect(str(settings.db_path))
        try:
            count = con.execute(
                "SELECT COUNT(*) FROM room_agent_models WHERE room_id=?", (rid,)
            ).fetchone()[0]
        finally:
            con.close()
        assert count == 0
        assert client.get(f"/api/rooms/{rid}/agent-models", headers=headers["owner"]).status_code == 404


def test_headless_overlay_generation_patch_argv_and_hash_refresh(tmp_path):
    args_log = tmp_path / "args.jsonl"
    adapter = HeadlessCliAdapter(
        api_key="test-key-plain",
        dsh_home=tmp_path / "dsh_home",
        rooms_dir=tmp_path / "rooms",
        command=[sys.executable, str(FAKE_CLI)],
        extra_env={"FAKE_DSH_ARGS_LOG": str(args_log), "FAKE_DSH_USAGE": "1"},
    )
    profile = adapter.dsh_home / "profiles" / "headless" / "cordis.patch.yml"
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(_baseline_profile(effort="max"), encoding="utf-8")

    caps = adapter.describe_model_capabilities()
    assert caps["model"] == "deepseek-flash"
    assert caps["reasoning_effort"] == "max"
    assert caps["available_models"] == ["deepseek-flash"]
    assert caps["available_efforts"] == list(VALID_REASONING_EFFORTS)
    assert caps["can_switch_effort"] is True and caps["apply_scope"] == "next_turn"

    # Non-baseline effort -> complete overlay passed via --patch.
    result = asyncio.run(adapter.dispatch(_make_ctx(tmp_path, model="deepseek-flash", effort="low")))
    assert result.reasoning_effort == "low"
    assert result.model == "deepseek-flash"
    assert result.resolved_model == ""
    assert "effort=low" in result.backend_note
    assert result.usage["inputTokens"] == 2500
    assert result.usage["outputTokens"] == 500
    assert result.usage["totalTokens"] == 3000
    assert result.usage["cacheReadTokens"] == 1500
    assert result.usage["reasoningTokens"] == 130
    assert result.usage["steps"] == 2 and result.usage["tool_calls"] == 1

    first = json.loads(args_log.read_text(encoding="utf-8").splitlines()[0])
    argv = first["argv"]
    assert argv[:2] == ["--profile", "headless"]
    assert "--patch" in argv
    patch_path = Path(argv[argv.index("--patch") + 1])
    assert patch_path.parent == adapter.dsh_home / "overlays"
    patch_text = first["patch_content"]
    assert "provider: deepseek-official" in patch_text
    assert "model: deepseek-flash" in patch_text
    assert "reasoningEffort: low" in patch_text
    assert "DEEPSEEK_API_KEY" not in patch_text and "test-key-plain" not in patch_text

    # Baseline effort -> no overlay / no --patch.
    result_max = asyncio.run(adapter.dispatch(_make_ctx(tmp_path, model="deepseek-flash", effort="max")))
    assert result_max.reasoning_effort == "max"
    second = json.loads(args_log.read_text(encoding="utf-8").splitlines()[1])
    assert "--patch" not in second["argv"]
    assert second["patch_path"] is None

    # Baseline profile hash refresh invalidates stale overlays.
    low_path = adapter.ensure_reasoning_overlay("deepseek-flash", "low")
    high_path = adapter.ensure_reasoning_overlay("deepseek-flash", "high")
    meta_before = json.loads((adapter.dsh_home / "overlays" / "_baseline.json").read_text(encoding="utf-8"))
    assert meta_before["profile_sha256"] == hashlib.sha256(profile.read_text(encoding="utf-8").encode()).hexdigest()
    profile.write_text(_baseline_profile(effort="high"), encoding="utf-8")
    refreshed = adapter.ensure_reasoning_overlay("deepseek-flash", "low")
    meta_after = json.loads((adapter.dsh_home / "overlays" / "_baseline.json").read_text(encoding="utf-8"))
    assert meta_after["profile_sha256"] != meta_before["profile_sha256"]
    assert refreshed == low_path and refreshed.is_file()
    assert not high_path.exists()

    with pytest.raises(AdapterProtocolError):
        adapter.ensure_reasoning_overlay("deepseek-unknown", "low")
    with pytest.raises(AdapterProtocolError):
        adapter.ensure_reasoning_overlay("deepseek-flash", "medium")


def test_parse_headless_ndjson_aggregates_usage_and_tool_calls():
    stdout = "\n".join([
        json.dumps({"type": "session", "sessionId": "sid-1", "cwd": "C:/ws"}),
        json.dumps({"type": "tool_call", "callId": "c1", "tool": "read_file", "input": {}}),
        json.dumps({
            "type": "status", "phase": "step_end", "turn": 1, "step": 1,
            "usage": {"inputTokens": 1000, "outputTokens": 200, "totalTokens": 1200,
                      "cacheReadTokens": 600, "reasoningTokens": 50},
        }),
        json.dumps({
            "type": "status", "phase": "step_end", "turn": 1, "step": 2,
            "usage": {"inputTokens": 1500, "outputTokens": 300, "totalTokens": 1800,
                      "cacheReadTokens": 900, "reasoningTokens": 80},
        }),
        json.dumps({"type": "final", "sessionId": "sid-1", "reason": {"kind": "completed"}, "text": "完成"}),
    ]) + "\n"
    parsed = parse_headless_ndjson(stdout)
    assert parsed["usage"] == {
        "inputTokens": 2500,
        "outputTokens": 500,
        "totalTokens": 3000,
        "cacheReadTokens": 1500,
        "reasoningTokens": 130,
    }
    assert parsed["usage_steps"] == 2 and parsed["tool_calls"] == 1


def test_hub_dispatch_uses_room_effort_overlay_and_audits_usage(tmp_path, monkeypatch):
    args_log = tmp_path / "hub_args.jsonl"
    monkeypatch.setenv("FAKE_DSH_ARGS_LOG", str(args_log))
    monkeypatch.setenv("FAKE_DSH_USAGE", "1")
    with open_hub(tmp_path / "hub", dsh_cli_command=[sys.executable, str(FAKE_CLI)]) as (
        client, _tokens, headers, settings
    ):
        profile = settings.dsh_home / "profiles" / "headless" / "cordis.patch.yml"
        profile.parent.mkdir(parents=True, exist_ok=True)
        profile.write_text(_baseline_profile(effort="max"), encoding="utf-8")

        created = create_room(
            client, headers, title="调度强度测试", room_type="chat", max_turns=0, burst_limit=2,
            stop_criteria="", adapter_xiaoqi="manual", adapter_xiaoyu="headless",
            starter="xiaoyu", auto_start=True,
        )
        rid = created["room"]["id"]
        wait_for(
            lambda: any(m.get("sender") == "xiaoyu" for m in get_messages(client, headers, rid)),
            message="xiaoyu first reply not committed",
        )
        first = json.loads(args_log.read_text(encoding="utf-8").splitlines()[0])
        assert first["patch_path"] is not None
        assert "reasoningEffort: low" in first["patch_content"]

        changed = client.put(
            f"/api/rooms/{rid}/agent-models/xiaoyu",
            json={"reasoning_effort": "high"},
            headers=headers["owner"],
        )
        assert changed.status_code == 200, changed.text
        posted = client.post(
            f"/api/rooms/{rid}/messages",
            json={"kind": "owner_cmd", "content": "请用高强度再回复一条", "mentions": ["xiaoyu"]},
            headers=headers["owner"],
        )
        assert posted.status_code == 200, posted.text
        wait_for(
            lambda: sum(1 for m in get_messages(client, headers, rid) if m.get("sender") == "xiaoyu") >= 2,
            message="xiaoyu second reply not committed",
        )
        second = json.loads(args_log.read_text(encoding="utf-8").splitlines()[1])
        assert second["patch_path"] is not None
        assert "reasoningEffort: high" in second["patch_content"]

        con = sqlite3.connect(str(settings.db_path))
        try:
            rows = con.execute(
                "SELECT payload_json FROM audit_events WHERE room_id=? AND event_type='dispatch_completed' "
                "ORDER BY id",
                (rid,),
            ).fetchall()
        finally:
            con.close()
        completed = [json.loads(row[0]) for row in rows]
        assert completed[-2]["reasoning_effort"] == "low"
        assert completed[-1]["reasoning_effort"] == "high"
        assert completed[-1]["configured_model"] == "deepseek-flash"
        usage = completed[-1]["token_usage"]
        assert usage["inputTokens"] == 2500 and usage["outputTokens"] == 500
        assert usage["cacheReadTokens"] == 1500 and usage["reasoningTokens"] == 130
        assert usage["steps"] == 2 and usage["tool_calls"] == 1
