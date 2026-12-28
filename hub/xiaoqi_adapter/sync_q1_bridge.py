"""Sync local Antigravity Q1 session env vars into Coral Chat Hub bridge file.

Run from inside an Antigravity agent shell (where ANTIGRAVITY_LS_ADDRESS and
ANTIGRAVITY_CSRF_TOKEN are injected) to arm or refresh Xiao Qi's Q1 adapter
without restarting Coral Chat Hub and WITHOUT ever printing the CSRF token.

Usage (from hub directory):
  python xiaoqi_adapter\\sync_q1_bridge.py [--model flash|pro|gemini-4-neon-high|...]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Mapping

HUB_DIR = Path(__file__).resolve().parents[1]
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from backend.config import Settings
from xiaoqi_adapter.antigravity_q1 import DEFAULT_BRAIN_DIR, VALID_Q1_MODELS, save_q1_bridge


def resolve_default_bridge_file(env: Mapping[str, str] | None = None) -> Path:
    """Resolve `q1_bridge.local.json` from Settings (loads .env) or isolated env mapping."""
    if env is None:
        return Settings.from_env().data_dir / "q1_bridge.local.json"
    hub_dir = Path(env.get("CORAL_HUB_DIR") or str(HUB_DIR)).resolve()
    data_dir = Path(env.get("CORAL_HUB_DATA_DIR") or str(hub_dir / "data"))
    return data_dir / "q1_bridge.local.json"


def main(argv: list[str] | None = None) -> int:
    # Load hub .env / .env/config.txt / backend/.env via Settings.from_env() before defaults.
    default_bridge_file = resolve_default_bridge_file()

    parser = argparse.ArgumentParser(description="Sync Antigravity Q1 bridge config for Coral Chat Hub.")
    parser.add_argument(
        "--bridge-file",
        default=str(default_bridge_file),
        help="Target bridge JSON path (default: <data_dir>/q1_bridge.local.json)",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("CORAL_XIAOQI_MODEL", "flash"),
        choices=list(VALID_Q1_MODELS),
        help="Antigravity model alias or explicit model ID for Xiao Qi turns (default: flash)",
    )
    parser.add_argument(
        "--no-archive",
        action="store_true",
        help="Keep ephemeral Coral Hub turn conversations unarchived in Antigravity sidebar",
    )
    args = parser.parse_args(argv)

    ls_address = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    brain_dir = os.environ.get("CORAL_ANTIGRAVITY_BRAIN_DIR", str(DEFAULT_BRAIN_DIR)).strip()

    if not ls_address or not csrf_token:
        print(
            "ERROR: ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN is missing in this shell. "
            "Run this helper from inside an active Antigravity agent session.",
            file=sys.stderr,
        )
        return 2

    status = save_q1_bridge(
        Path(args.bridge_file),
        {
            "ls_address": ls_address,
            "csrf_token": csrf_token,
            "project_id": project_id,
            "brain_dir": brain_dir,
            "model": args.model,
            "auto_archive": not args.no_archive,
        },
    )
    # Only prints sanitized status (zero secrets!)
    print(json.dumps({"ok": True, "bridge_file": str(args.bridge_file), "status": status}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
