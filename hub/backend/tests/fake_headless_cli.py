"""Fake `dsh --profile headless --json ...` executable for offline adapter tests.

It implements the official NDJSON event shape (session/status/text/final) and
is configurable via FAKE_DSH_MODE without any network or model credentials.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def _log_argv(argv: list[str]) -> None:
    log = os.environ.get("FAKE_DSH_ARGS_LOG")
    if not log:
        return
    patch_path = None
    patch_content = None
    if "--patch" in argv:
        idx = argv.index("--patch")
        if idx + 1 < len(argv):
            patch_path = argv[idx + 1]
            try:
                patch_content = Path(patch_path).read_text(encoding="utf-8")
            except OSError:
                patch_content = None
    entry = {
        "argv": argv,
        "cwd": os.getcwd(),
        "dsh_home": os.environ.get("DSH_HOME"),
        "has_api_key": bool(os.environ.get("DEEPSEEK_API_KEY")),
        "electron_run_as_node": os.environ.get("ELECTRON_RUN_AS_NODE"),
        "patch_path": patch_path,
        "patch_content": patch_content,
    }
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _write_pid(path_env: str) -> None:
    path = os.environ.get(path_env)
    if path:
        Path(path).write_text(str(os.getpid()), encoding="utf-8")


def main() -> int:
    if "--child" in sys.argv:
        _write_pid("FAKE_DSH_CHILD_PID_FILE")
        time.sleep(300)
        return 0

    argv = sys.argv[1:]
    _log_argv(argv)
    mode = os.environ.get("FAKE_DSH_MODE", "success")
    session_id = os.environ.get("FAKE_DSH_SESSION_ID", "session-fake-0001")
    if "--session-id" in argv:
        idx = argv.index("--session-id")
        if idx + 1 < len(argv):
            session_id = argv[idx + 1]

    prompt = sys.stdin.read() if "-" in argv else " ".join(argv)
    if mode == "bad_json":
        print("this is not json", flush=True)
        return 0
    if mode == "fail_exit":
        print(json.dumps({"type": "session", "sessionId": session_id, "cwd": os.getcwd()}), flush=True)
        print("fatal boom with sk-not-a-real-key-abcdef123", file=sys.stderr, flush=True)
        return 2
    if mode == "incomplete_final":
        print(json.dumps({"type": "session", "sessionId": session_id, "cwd": os.getcwd()}), flush=True)
        print(json.dumps({"type": "final", "sessionId": session_id, "reason": {"kind": "error"}, "text": "partial"}), flush=True)
        return 1
    if mode == "hang":
        _write_pid("FAKE_DSH_PARENT_PID_FILE")
        child = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--child"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        print(json.dumps({"type": "session", "sessionId": session_id, "cwd": os.getcwd()}), flush=True)
        time.sleep(300)
        child.wait()
        return 0

    delay = float(os.environ.get("FAKE_DSH_DELAY", "0") or 0)
    if delay > 0:
        time.sleep(delay)
    answer = f"【Fake DSH {session_id}】收到任务，这是模拟的官方 headless NDJSON 回复。prompt_chars={len(prompt)}"
    if mode == "structured":
        ready_hint = "待双签申请" in prompt
        match = re.search(r"msg_id = ([0-9a-fA-F]{32})", prompt)
        if ready_hint and match:
            kind = "approved_done"
            reply_to = match.group(1)
            body = "已核对完毕，认可交付，双签通过并申请结案。"
            meta = {"kind": kind, "reply_to": reply_to, "refs": [], "mentions": ["owner"]}
        elif "kind=review" in prompt:
            kind = "ready_to_finish"
            body = "复核意见已全部纳入，小雨提交交付并申请双签结案。"
            meta = {"kind": kind, "reply_to": None, "refs": ["C:\\CoralChatHub\\tasks\\phase2_fake_summary.md"], "mentions": ["xiaoqi"]}
        else:
            kind = "proposal"
            body = "小雨先提出方案：按群聊目标整理交付物，请小七前辈复核并给出意见。"
            meta = {"kind": kind, "reply_to": None, "refs": [], "mentions": ["xiaoqi"]}
        answer = body + "\n\n```coral-control\n" + json.dumps(meta, ensure_ascii=False) + "\n```"
    override = os.environ.get("FAKE_DSH_FINAL_TEXT")
    if override is not None:
        answer = override
    print(json.dumps({"type": "session", "sessionId": session_id, "cwd": os.getcwd()}), flush=True)
    print(json.dumps({"type": "status", "phase": "turn_start", "turn": 1}), flush=True)
    print(json.dumps({"type": "thinking", "text": "fake reasoning that is not forwarded as content"}), flush=True)
    print(json.dumps({"type": "text", "text": "fake committed draft"}), flush=True)
    if os.environ.get("FAKE_DSH_USAGE") == "1":
        print(json.dumps({"type": "tool_call", "callId": "call-1", "tool": "read_file", "input": {"path": "x"}}), flush=True)
        print(json.dumps({
            "type": "status", "phase": "step_end", "turn": 1, "step": 1,
            "usage": {"inputTokens": 1000, "outputTokens": 200, "totalTokens": 1200,
                      "cacheReadTokens": 600, "reasoningTokens": 50},
        }), flush=True)
        print(json.dumps({
            "type": "status", "phase": "step_end", "turn": 1, "step": 2,
            "usage": {"inputTokens": 1500, "outputTokens": 300, "totalTokens": 1800,
                      "cacheReadTokens": 900, "reasoningTokens": 80},
        }), flush=True)
    print(json.dumps({"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}}), flush=True)
    print(json.dumps({"type": "final", "sessionId": session_id, "reason": {"kind": "completed"}, "text": answer}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
