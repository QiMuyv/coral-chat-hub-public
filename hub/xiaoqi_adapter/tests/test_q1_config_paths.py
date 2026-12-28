"""Isolated tests for Q1 helper script data_dir/config unification (Scheme B, W-2/B-004)."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

HUB_DIR = Path(__file__).resolve().parents[2]
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from xiaoqi_adapter import hook_sync_q1, live_q1_smoke, sync_q1_bridge


def _write_temp_hub_env(tmp_path: Path, custom_data_dir: Path) -> Path:
    fake_hub = tmp_path / "fake_hub"
    env_dir = fake_hub / ".env"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "config.txt").write_text(
        f"CORAL_HUB_DATA_DIR={custom_data_dir}\n",
        encoding="utf-8",
    )
    return fake_hub


def test_sync_q1_bridge_follows_data_dir_and_explicit_arg_wins(tmp_path: Path, monkeypatch, capsys) -> None:
    custom_data = tmp_path / "custom_data"
    fake_hub = _write_temp_hub_env(tmp_path, custom_data)

    # 1) Isolated env mapping (must NOT read real host .env or mutate os.environ)
    assert (
        sync_q1_bridge.resolve_default_bridge_file(env={"CORAL_HUB_DATA_DIR": str(custom_data)})
        == custom_data / "q1_bridge.local.json"
    )
    assert (
        sync_q1_bridge.resolve_default_bridge_file(env={"CORAL_HUB_DIR": str(fake_hub)})
        == fake_hub / "data" / "q1_bridge.local.json"
    )

    # 2) Settings.from_env() path reads temp hub .env/config.txt
    monkeypatch.setenv("CORAL_HUB_DIR", str(fake_hub))
    monkeypatch.delenv("CORAL_HUB_DATA_DIR", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:43210")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "fake-csrf-for-unit-test-only")
    monkeypatch.setenv("ANTIGRAVITY_PROJECT_ID", "proj-temp")
    try:
        assert sync_q1_bridge.resolve_default_bridge_file() == custom_data / "q1_bridge.local.json"
        rc = sync_q1_bridge.main([])
        assert rc == 0
        out = capsys.readouterr().out
        assert "fake-csrf-for-unit-test-only" not in out
        saved_default = custom_data / "q1_bridge.local.json"
        assert saved_default.is_file()
        assert json.loads(saved_default.read_text(encoding="utf-8"))["project_id"] == "proj-temp"

        # 3) Explicit --bridge-file overrides CORAL_HUB_DATA_DIR
        explicit = tmp_path / "override_dir" / "bridge.json"
        rc2 = sync_q1_bridge.main(["--bridge-file", str(explicit), "--model", "flash"])
        assert rc2 == 0
        out2 = capsys.readouterr().out
        assert "fake-csrf-for-unit-test-only" not in out2
        assert explicit.is_file()
    finally:
        monkeypatch.delenv("CORAL_HUB_DATA_DIR", raising=False)


def test_hook_sync_q1_uses_env_data_dir_and_emits_silent_protojson(tmp_path: Path, monkeypatch, capsys) -> None:
    custom_data = tmp_path / "hook_data"
    env = {
        "CORAL_HUB_DATA_DIR": str(custom_data),
        "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:45678",
        "ANTIGRAVITY_CSRF_TOKEN": "fake-hook-csrf-secret",
        "ANTIGRAVITY_PROJECT_ID": "proj-hook",
    }

    assert hook_sync_q1.sync_from_env(bridge_file=None, env=env, hook_payload={"hookEventName": "SessionStart"}) is True
    bridge = custom_data / "q1_bridge.local.json"
    assert bridge.is_file()
    assert json.loads(bridge.read_text(encoding="utf-8"))["ls_address"] == "127.0.0.1:45678"

    # Idempotent repeat + debounced PreInvocation
    assert hook_sync_q1.sync_from_env(bridge_file=None, env=env, hook_payload={"hookEventName": "SessionStart"}) is False
    env_changed = dict(env, ANTIGRAVITY_LS_ADDRESS="127.0.0.1:45679")
    assert (
        hook_sync_q1.sync_from_env(
            bridge_file=None,
            env=env_changed,
            hook_payload={"hookEventName": "PreInvocation", "invocationNum": 2},
        )
        is False
    )

    # Diagnostic log follows CORAL_HUB_DATA_DIR and contains zero secrets
    hook_sync_q1._write_diag("SessionStart", True, True, True, env=env)
    diag = custom_data / "logs" / "hook_sync_diag.log"
    assert diag.is_file()
    diag_text = diag.read_text(encoding="utf-8")
    assert "event=SessionStart" in diag_text
    assert "fake-hook-csrf-secret" not in diag_text

    # CLI main() reads temp hub .env/config.txt, writes to custom_data, prints strict {}
    cli_data = tmp_path / "hook_cli_data"
    fake_hub = _write_temp_hub_env(tmp_path, cli_data)
    monkeypatch.setenv("CORAL_HUB_DIR", str(fake_hub))
    monkeypatch.delenv("CORAL_HUB_DATA_DIR", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:45700")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "fake-hook-cli-csrf")
    monkeypatch.setenv("ANTIGRAVITY_PROJECT_ID", "proj-cli")
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"hookEventName":"SessionStart"}'))
    try:
        rc = hook_sync_q1.main()
        assert rc == 0
        stdout = capsys.readouterr().out
        assert stdout == "{}\n"
        assert (cli_data / "q1_bridge.local.json").is_file()
        cli_diag = cli_data / "logs" / "hook_sync_diag.log"
        assert cli_diag.is_file()
        assert "fake-hook-cli-csrf" not in cli_diag.read_text(encoding="utf-8")
    finally:
        monkeypatch.delenv("CORAL_HUB_DATA_DIR", raising=False)


def test_live_q1_smoke_bridge_follows_data_dir(tmp_path: Path, monkeypatch) -> None:
    custom_data = tmp_path / "smoke_data"
    fake_hub = _write_temp_hub_env(tmp_path, custom_data)

    assert (
        live_q1_smoke.resolve_bridge_file(env={"CORAL_HUB_DATA_DIR": str(custom_data)})
        == custom_data / "q1_bridge.local.json"
    )
    monkeypatch.setenv("CORAL_HUB_DIR", str(fake_hub))
    monkeypatch.delenv("CORAL_HUB_DATA_DIR", raising=False)
    try:
        assert live_q1_smoke.resolve_bridge_file() == custom_data / "q1_bridge.local.json"
    finally:
        monkeypatch.delenv("CORAL_HUB_DATA_DIR", raising=False)
