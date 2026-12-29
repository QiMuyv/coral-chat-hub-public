"""Regression tests: WorkBuddy/CodeBuddy sandbox env must not poison the Hub."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from backend.adapters import HeadlessCliAdapter
from backend.config import (
    SANDBOX_SHIM_PYTHONPATH_MARKER,
    scrub_sandbox_runtime_env,
)


def _sample_contaminated_env() -> dict[str, str]:
    return {
        "PATH": r"C:\Windows\System32",
        "DEEPSEEK_API_KEY": "test-key-keep-in-env",
        "CORAL_HUB_DATA_DIR": r"D:\tmp\data",
        "CODEBUDDY_API_KEY": "injected-later-key",
        "CODEBUDDY_BASE_URL": "https://api.deepseek.com/v1",
        "PYTHONPATH": os.pathsep.join(
            [
                r"D:\workbuddy\versions\5.13.2\resources\app.asar.unpacked\cli\vendor\sandbox-center-runtime-kit\shim",
                r"D:\custom\py-libs",
            ]
        ),
        "CODEBUDDY_SAFE_DELETE_ENABLED": "1",
        "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR": r"D:\Cache\Temp\codebuddy-safe-delete-bulk",
        "CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD": "50",
        "CODEBUDDY_SAFE_DELETE_BULK_GUARD": "1",
        "codebuddy_safe_delete_lowercase": "1",
        "CODEBUDDY_TOOL_CALL_ID": "call_test",
        "CODEBUDDY_CONVERSATION_MESSAGE_ID": "msg_test",
        "CODEBUDDY_CONVERSATION_REQUEST_ID": "req_test",
        "CODEBUDDY_ROOT_REQUEST_ID": "root_test",
        "GENIE_TRASH_DIR": r"D:\trash",
    }


def test_scrub_sandbox_runtime_env_removes_guard_and_shim_only():
    env = _sample_contaminated_env()
    removed = scrub_sandbox_runtime_env(env)
    assert "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR" in removed
    assert "CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD" in removed
    assert "CODEBUDDY_SAFE_DELETE_BULK_GUARD" in removed
    assert "codebuddy_safe_delete_lowercase" in removed
    assert "CODEBUDDY_TOOL_CALL_ID" in removed
    assert "CODEBUDDY_CONVERSATION_MESSAGE_ID" in removed
    assert "CODEBUDDY_CONVERSATION_REQUEST_ID" in removed
    assert "CODEBUDDY_ROOT_REQUEST_ID" in removed
    assert "GENIE_TRASH_DIR" in removed
    assert "PYTHONPATH" in removed
    assert not any(k.upper().startswith("CODEBUDDY_SAFE_DELETE_") for k in env)
    assert "CODEBUDDY_TOOL_CALL_ID" not in env
    # Unrelated/legitimate variables are preserved.
    assert env["PATH"] == r"C:\Windows\System32"
    assert env["DEEPSEEK_API_KEY"] == "test-key-keep-in-env"
    assert env["CORAL_HUB_DATA_DIR"] == r"D:\tmp\data"
    assert env["CODEBUDDY_API_KEY"] == "injected-later-key"
    assert env["CODEBUDDY_BASE_URL"] == "https://api.deepseek.com/v1"
    assert env["PYTHONPATH"] == r"D:\custom\py-libs"
    assert SANDBOX_SHIM_PYTHONPATH_MARKER not in env["PYTHONPATH"]
    # Idempotent.
    snapshot = dict(env)
    assert scrub_sandbox_runtime_env(env) == []
    assert env == snapshot


def test_scrub_removes_pythonpath_entirely_when_only_shim_present():
    env = {
        "PYTHONPATH": r"D:\workbuddy\versions\5.13.2\resources\app.asar.unpacked\cli\vendor\sandbox-center-runtime-kit\shim",
        "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR": r"D:\Cache\Temp\state",
    }
    scrub_sandbox_runtime_env(env)
    assert "PYTHONPATH" not in env
    assert "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR" not in env


def test_scrub_leaves_clean_pythonpath_untouched():
    raw = os.pathsep.join([r"D:\custom\py-libs", r"D:\more\libs"])
    env = {"PYTHONPATH": raw}
    assert scrub_sandbox_runtime_env(env) == []
    assert env["PYTHONPATH"] == raw


def test_headless_adapter_child_env_is_scrubbed(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR", r"D:\Cache\Temp\state")
    monkeypatch.setenv("CODEBUDDY_TOOL_CALL_ID", "call_test")
    monkeypatch.setenv("CODEBUDDY_CONVERSATION_REQUEST_ID", "req_test")
    monkeypatch.setenv("GENIE_TRASH_DIR", r"D:\trash")
    monkeypatch.setenv(
        "PYTHONPATH",
        r"D:\workbuddy\versions\5.13.2\resources\app.asar.unpacked\cli\vendor\sandbox-center-runtime-kit\shim",
    )
    adapter = HeadlessCliAdapter(
        api_key="unit-test-key",
        dsh_home=tmp_path / "dsh_home",
        rooms_dir=tmp_path / "rooms",
        command=[sys.executable, str(tmp_path / "fake_cli.py")],
        extra_env={
            "CODEBUDDY_API_KEY": "injected-key",
            "CODEBUDDY_BASE_URL": "https://api.deepseek.com/v1",
        },
    )
    child_env = adapter._build_env({})
    assert "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR" not in child_env
    assert "CODEBUDDY_TOOL_CALL_ID" not in child_env
    assert "CODEBUDDY_CONVERSATION_REQUEST_ID" not in child_env
    assert "GENIE_TRASH_DIR" not in child_env
    assert "PYTHONPATH" not in child_env
    assert child_env["DEEPSEEK_API_KEY"] == "unit-test-key"
    assert child_env["CODEBUDDY_API_KEY"] == "injected-key"
    assert child_env["CODEBUDDY_BASE_URL"] == "https://api.deepseek.com/v1"
    assert child_env["DSH_HOME"] == str(tmp_path / "dsh_home")


def test_main_import_scrubs_inherited_sandbox_env(tmp_path):
    hub_dir = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env.update(
        {
            "CORAL_HUB_DIR": str(tmp_path / "hub"),
            "CORAL_HUB_DATA_DIR": str(tmp_path / "data"),
            "CORAL_HUB_TASKS_DIR": str(tmp_path / "tasks"),
            "CORAL_HUB_ROOMS_DIR": str(tmp_path / "rooms"),
            "CORAL_HUB_ARCHIVE_DIR": str(tmp_path / "archive"),
            "DEEPSEEK_API_KEY": "unit-test-key",
            "PYTHONPATH": os.pathsep.join(
                [
                    r"D:\fake\sandbox-center-runtime-kit\shim",
                    r"D:\custom\py-libs",
                ]
            ),
            "CODEBUDDY_SAFE_DELETE_BULK_GUARD": "1",
            "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR": r"D:\fake\state",
            "CODEBUDDY_TOOL_CALL_ID": "call_smoke",
            "CODEBUDDY_CONVERSATION_REQUEST_ID": "req_smoke",
            "GENIE_TRASH_DIR": r"D:\fake\trash",
            "CODEBUDDY_API_KEY": "dummy-keep",
        }
    )
    code = (
        "import os, backend.main; "
        "keys=['CODEBUDDY_SAFE_DELETE_BULK_GUARD','CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR',"
        "'CODEBUDDY_TOOL_CALL_ID','CODEBUDDY_CONVERSATION_REQUEST_ID','GENIE_TRASH_DIR']; "
        "print('|'.join(k for k in keys if k in os.environ)); "
        "print(os.environ.get('PYTHONPATH','')); "
        "print(os.environ.get('CODEBUDDY_API_KEY',''))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(hub_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0] == ""
    assert lines[1] == r"D:\custom\py-libs"
    assert lines[2] == "dummy-keep"
