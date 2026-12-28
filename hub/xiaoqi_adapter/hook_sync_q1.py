"""Official Antigravity Lifecycle Hook for silent Q1 bridge auto-sync.

Triggered automatically by the host workspace's `.agents/hooks.json` on
`SessionStart` and `PreInvocation` (gated on invocationNum == 0).

Contract (per Antigravity Hooks Guide):
  - Reads camelCase JSON payload on stdin.
  - Emits strict protojson `{}` on stdout (never prints secrets or extra text).
  - Fails open silently on any error so it never slows down or blocks the agent.
  - Skips disk writes when ls_address + csrf_token + project_id are unchanged.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Mapping

HUB_DIR = Path(__file__).resolve().parents[1]
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from backend.config import Settings
from xiaoqi_adapter.antigravity_q1 import (
    DEFAULT_BRAIN_DIR,
    is_loopback_address,
    load_q1_config,
    save_q1_bridge,
)


def _resolve_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Resolve Hub data_dir via Settings.from_env() (loads .env) or isolated env mapping."""
    if env is not None:
        hub_dir = Path(env.get("CORAL_HUB_DIR") or str(HUB_DIR)).resolve()
        return Path(env.get("CORAL_HUB_DATA_DIR") or str(hub_dir / "data"))
    try:
        return Settings.from_env().data_dir
    except Exception:
        return HUB_DIR / "data"


def sync_from_env(
    bridge_file: Path | None = None,
    env: dict[str, str] | None = None,
    hook_payload: dict | None = None,
) -> bool:
    """Return True if bridge_file was updated, False if skipped/unchanged."""
    payload = hook_payload or {}
    if payload.get("hookEventName") == "PreInvocation":
        # Only run once per user turn, never on repeated tool-loop invocations.
        if int(payload.get("invocationNum", 0) or 0) != 0:
            return False

    environ = env if env is not None else os.environ
    ls_address = str(environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf_token = str(environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    project_id = str(environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
    if not ls_address or not csrf_token or not is_loopback_address(ls_address):
        return False

    target = bridge_file if bridge_file is not None else (_resolve_data_dir(env) / "q1_bridge.local.json")
    existing = load_q1_config(bridge_file=target, env={})
    if (
        existing.configured
        and existing.source == "bridge_file"
        and existing.ls_address == ls_address
        and existing.csrf_token == csrf_token
        and existing.project_id == project_id
    ):
        return False

    model = existing.model if existing.source == "bridge_file" else str(environ.get("CORAL_XIAOQI_MODEL") or "pro").strip()
    auto_archive = existing.auto_archive if existing.source == "bridge_file" else True
    brain_dir = (
        str(existing.brain_dir)
        if existing.source == "bridge_file"
        else str(environ.get("CORAL_ANTIGRAVITY_BRAIN_DIR") or DEFAULT_BRAIN_DIR)
    )
    save_q1_bridge(
        target,
        {
            "ls_address": ls_address,
            "csrf_token": csrf_token,
            "project_id": project_id,
            "brain_dir": brain_dir,
            "model": model,
            "auto_archive": auto_archive,
        },
    )
    return True


def _write_diag(
    event: str,
    has_ls: bool,
    has_csrf: bool,
    updated: bool,
    note: str = "",
    *,
    env: Mapping[str, str] | None = None,
) -> None:
    """Write a zero-secret diagnostic line so we can verify hook firing cleanly."""
    try:
        log_path = _resolve_data_dir(env) / "logs" / "hook_sync_diag.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().astimezone().isoformat(timespec="seconds")
        line = f"{ts} event={event} has_ls={has_ls} has_csrf={has_csrf} updated={updated}"
        if note:
            line += f" note={note}"
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def main() -> int:
    try:
        raw = sys.stdin.read()
        hook_payload = json.loads(raw) if raw and raw.strip() else {}
        if not isinstance(hook_payload, dict):
            hook_payload = {}
    except Exception:
        hook_payload = {}

    event_name = str(hook_payload.get("hookEventName") or "unknown")
    inv_num = hook_payload.get("invocationNum")
    has_ls = bool(str(os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip())
    has_csrf = bool(str(os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip())
    updated = False
    note = ""
    try:
        if event_name == "PreInvocation" and int(inv_num or 0) != 0:
            note = f"debounced(inv={inv_num})"
        else:
            updated = sync_from_env(hook_payload=hook_payload)
    except Exception as exc:
        note = f"err={type(exc).__name__}"

    if not note.startswith("debounced"):
        _write_diag(event_name, has_ls, has_csrf, updated, note)

    # Strict protojson output: empty object, zero secrets.
    sys.stdout.write("{}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
