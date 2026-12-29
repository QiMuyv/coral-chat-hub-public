"""Official DeepSeek Harness headless CLI adapter (stdio NDJSON, read-only).

Calls:
  dsh --profile headless --json [--session-id SID] --permission-mode read-only
      --approval-policy never -   (task text on stdin)

The bundled official CLI inside the installed Desktop app is supported as a
fallback when no `dsh` launcher is on PATH (via Electron-as-Node), but a real
`dsh` executable or explicit `CORAL_DSH_COMMAND`/Settings command is preferred.
DEEPSEEK_API_KEY is only ever passed in the child environment, never logged.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from ..config import scrub_sandbox_runtime_env
from ..process_utils import kill_process_tree
from ..turns import normalize_permission_mode, VALID_PERMISSION_MODES
from ..util import now_iso, redact
from .base import (
    AdapterError,
    AdapterProtocolError,
    AdapterTimeout,
    AdapterUnavailable,
    BaseAdapter,
    DispatchContext,
    DispatchResult,
)


def _load_shared_protocol():
    """Reuse Xiao Qi's shared structured coral-control + two-tier context protocol."""
    import sys

    hub_dir = Path(__file__).resolve().parents[2]
    if str(hub_dir) not in sys.path:
        sys.path.insert(0, str(hub_dir))
    from xiaoqi_adapter.protocol import build_turn_prompt_ex, parse_structured_reply

    return build_turn_prompt_ex, parse_structured_reply


def parse_headless_ndjson(stdout: str) -> dict:
    """Parse official --json NDJSON into session id, final event and status events."""
    session_id = None
    final_event = None
    events = []
    for lineno, raw in enumerate(stdout.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AdapterProtocolError(f"Malformed NDJSON from headless CLI at line {lineno}: {exc.msg}") from exc
        if not isinstance(event, dict):
            raise AdapterProtocolError(f"Malformed NDJSON from headless CLI at line {lineno}: not an object")
        events.append(event)
        kind = event.get("type")
        if kind == "session" and session_id is None:
            sid = event.get("sessionId")
            if isinstance(sid, str) and sid:
                session_id = sid
        elif kind == "final":
            final_event = event
    return {"session_id": session_id, "final": final_event, "events": events}


TRANSIENT_STREAM_RETRY_DELAY_SEC = 2.0
TRANSIENT_STREAM_MIN_ATTEMPT_SEC = 1.0


class HeadlessCliAdapter(BaseAdapter):
    name = "headless"

    def __init__(
        self,
        *,
        api_key: str,
        dsh_home: Path | str,
        rooms_dir: Path | str,
        command: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
    ):
        self.api_key = (api_key or "").strip()
        self.dsh_home = Path(dsh_home)
        self.rooms_dir = Path(rooms_dir)
        self._explicit_command = list(command) if command else None
        self.extra_env = dict(extra_env or {})
        self._command_cache: tuple[list[str] | None, dict[str, str], str] | None = None
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    def _resolve_command(self) -> tuple[list[str] | None, dict[str, str], str]:
        if self._command_cache is not None:
            return self._command_cache
        if self._explicit_command:
            cmd = list(self._explicit_command)
            env: dict[str, str] = {}
            if (
                len(cmd) >= 2
                and cmd[1].lower().endswith(".js")
                and ("app.asar" in cmd[1].lower() or os.path.basename(cmd[0]).lower().endswith("harness.exe"))
            ):
                env["ELECTRON_RUN_AS_NODE"] = "1"
            result = (cmd, env, "configured DSH CLI command")
        else:
            which = shutil.which("dsh")
            if which:
                if os.name == "nt" and Path(which).suffix.lower() in (".cmd", ".bat"):
                    comspec = os.environ.get("COMSPEC", "cmd.exe")
                    result = ([comspec, "/d", "/c", which], {}, f"dsh launcher: {which}")
                else:
                    result = ([which], {}, f"dsh launcher: {which}")
            else:
                node_exe = os.environ.get("DSH_NODE_EXECUTABLE", "")
                install_dir = os.environ.get("DSH_INSTALL_DIR", "")
                bin_js = Path(install_dir) / "lib" / "bin.js" if install_dir else None
                if node_exe and bin_js and Path(node_exe).is_file() and bin_js.is_file():
                    result = (
                        [node_exe, str(bin_js)],
                        {"ELECTRON_RUN_AS_NODE": "1"},
                        "bundled official @deepseek-ai/dsh CLI via Electron-as-Node fallback",
                    )
                else:
                    result = (
                        None,
                        {},
                        "DSH CLI not found: install @deepseek-ai/dsh (on PATH) or set CORAL_DSH_COMMAND",
                    )
        self._command_cache = result
        return result

    def available(self) -> bool:
        cmd, _extra, _note = self._resolve_command()
        return bool(self.api_key) and bool(cmd)

    def _build_env(self, resolution_env: dict[str, str]) -> dict[str, str]:
        env = os.environ.copy()
        # Never leak WorkBuddy/CodeBuddy sandbox-runtime shim/guard variables
        # into the DSH child process.
        scrub_sandbox_runtime_env(env)
        # Do not inherit Desktop/target-agent session markers or UI URL.
        for key in (
            "DSH_PROFILE",
            "DSH_PROFILE_DIR",
            "DSH_SESSION_ID",
            "DSH_WEB_URL",
            "DSH_SHELL",
            "DSH_NODE_EXECUTABLE",
            "DSH_INSTALL_DIR",
            "ELECTRON_RUN_AS_NODE",
        ):
            env.pop(key, None)
        env["DSH_HOME"] = str(self.dsh_home)
        env["DEEPSEEK_API_KEY"] = self.api_key
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env["PYTHONUTF8"] = "1"
        env.update(resolution_env)
        env.update(self.extra_env)
        return env

    @staticmethod
    def _build_prompt_result(
        ctx: DispatchContext,
        *,
        has_active_session: bool | None = None,
        last_delivered_seq: int | None = None,
        force_bootstrap: bool = False,
    ):
        # T-20261226-10: both agents share the frozen two-tier context prompt builder.
        build_turn_prompt_ex, _parse = _load_shared_protocol()
        effective_scope = [
            p.strip()
            for p in (getattr(ctx, "effective_write_scope", None) or [])
            if isinstance(p, str) and p.strip()
        ]
        raw_mode = getattr(ctx, "permission_mode", "read_only")
        mode_valid = isinstance(raw_mode, str) and raw_mode.strip() in VALID_PERMISSION_MODES
        normalized_mode = normalize_permission_mode(raw_mode, default="read_only") if mode_valid else "read_only"
        # T-07 compatibility: a valid read_only context carrying an explicit effective
        # workspace grant predates permission_mode; show the workspace boundary that the
        # CLI actually runs under. Invalid/missing modes stay strictly read-only.
        prompt_mode = "workspace_rw" if (mode_valid and normalized_mode == "read_only" and effective_scope) else normalized_mode
        if force_bootstrap:
            active = False
            last_delivered = None
        else:
            active = bool(getattr(ctx, "trigger_session_id", None)) if has_active_session is None else bool(has_active_session)
            if active:
                raw_last = getattr(ctx, "last_delivered_seq", None)
                if last_delivered_seq is None:
                    last_delivered = raw_last if isinstance(raw_last, int) and not isinstance(raw_last, bool) and raw_last >= 0 else None
                else:
                    last_delivered = int(last_delivered_seq) if int(last_delivered_seq) >= 0 else None
            else:
                last_delivered = None
        return build_turn_prompt_ex(
            agent=ctx.agent,
            room=ctx.room,
            messages=ctx.messages,
            turn_no=ctx.turn_no,
            effective_write_scope=effective_scope,
            workspace_dir=ctx.workspace_dir,
            permission_mode=prompt_mode,
            unconsumed_owner_anchor_seq=getattr(ctx, "unconsumed_owner_anchor_seq", None),
            pause_boundary_seq=getattr(ctx, "pause_boundary_seq", None),
            current_stage=getattr(ctx, "current_stage", None),
            has_active_session=active,
            last_delivered_seq=last_delivered,
            context_cache_index_path=getattr(ctx, "context_cache_index_path", None),
            context_cache_latest_seq=int(getattr(ctx, "context_cache_latest_seq", 0) or 0),
            collab_mode=getattr(ctx, "collab_mode", "sync") or "sync",
            collab_state=dict(getattr(ctx, "collab_state", {}) or {}),
            auto_parallel_enabled=bool(getattr(ctx, "auto_parallel_enabled", False)),
        )

    @classmethod
    def _build_prompt(cls, ctx: DispatchContext) -> str:
        return cls._build_prompt_result(ctx).prompt

    _INVALID_SESSION_RE = re.compile(
        r"(?i)(?:"
        r"(?:unknown|invalid|missing|expired|deleted|no such|not found|could not find|cannot find|does not exist|not exist)[^\n]{0,100}(?:session|conversation)"
        r"|(?:session|conversation)[^\n]{0,100}(?:not found|unknown|invalid|does not exist|does not exist|not exist|missing|expired|deleted)"
        r")"
    )

    _TRANSIENT_STREAM_RE = re.compile(
        r"""(?i)(?:STREAM_CLOSED|stream ended before message_stop|["']?code["']?\s*[:=]\s*["']?TRANSPORT\b)"""
    )

    @staticmethod
    def _has_valid_final(stdout: str) -> bool:
        try:
            final = parse_headless_ndjson(stdout or "").get("final")
            return (
                isinstance(final, dict)
                and isinstance(final.get("text"), str)
                and bool(final["text"].strip())
            )
        except Exception:
            return False

    @classmethod
    def _is_transient_stream_error(cls, stdout: str, stderr: str) -> bool:
        if cls._has_valid_final(stdout):
            return False
        text = (stderr or "") + "\n" + (stdout or "")
        return bool(cls._TRANSIENT_STREAM_RE.search(text))

    @classmethod
    def _is_invalid_session_error(cls, stdout: str, stderr: str) -> bool:
        text = (stderr or "") + "\n" + (stdout or "")
        if not cls._INVALID_SESSION_RE.search(text):
            return False
        try:
            parsed = parse_headless_ndjson(stdout or "")
            final = parsed.get("final")
            if isinstance(final, dict) and isinstance(final.get("text"), str) and final["text"].strip():
                return False
        except Exception:
            pass
        return True

    async def _invoke_cli(
        self,
        ctx: DispatchContext,
        *,
        base_cmd: list[str],
        env: dict[str, str],
        workspace: Path,
        cli_permission: str,
        prompt_text: str,
        session_id: str | None,
        timeout_sec: float,
    ) -> tuple[int, str, str]:
        args = list(base_cmd) + ["--profile", "headless", "--json"]
        if session_id:
            args.extend(["--session-id", session_id])
        args.extend(["--permission-mode", cli_permission, "--approval-policy", "never", "-"])
        kwargs: dict = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": str(workspace),
            "env": env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            proc = await asyncio.create_subprocess_exec(*args, **kwargs)
        except FileNotFoundError as exc:
            raise AdapterUnavailable(f"DSH CLI executable not found ({redact(base_cmd[0], [self.api_key], 160)})") from exc
        except OSError as exc:
            raise AdapterUnavailable(f"Failed to launch DSH CLI: {redact(exc, [self.api_key], 240)}") from exc
        self._procs[ctx.dispatch_id] = proc
        try:
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(input=prompt_text.encode("utf-8")), timeout=float(timeout_sec)
                )
            except asyncio.TimeoutError as exc:
                kill_process_tree(proc.pid)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
                raise AdapterTimeout(
                    f"Headless DSH timed out after {float(ctx.timeout_sec):.1f}s; process tree killed"
                ) from exc
            except asyncio.CancelledError:
                kill_process_tree(proc.pid)
                try:
                    await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=2.0)
                except Exception:
                    pass
                raise
        finally:
            self._procs.pop(ctx.dispatch_id, None)
        return proc.returncode, (stdout_b or b"").decode("utf-8", "replace"), (stderr_b or b"").decode("utf-8", "replace")

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        if not self.api_key:
            raise AdapterUnavailable("DEEPSEEK_API_KEY is not configured; headless adapter is disabled (fail-closed)")
        base_cmd, resolution_env, note = self._resolve_command()
        if not base_cmd:
            raise AdapterUnavailable(note)

        workspace = Path(ctx.workspace_dir)
        workspace.mkdir(parents=True, exist_ok=True)
        self.dsh_home.mkdir(parents=True, exist_ok=True)
        effective_scope = [
            p.strip()
            for p in (getattr(ctx, "effective_write_scope", None) or [])
            if isinstance(p, str) and p.strip()
        ]
        raw_mode = getattr(ctx, "permission_mode", "read_only")
        mode_valid = isinstance(raw_mode, str) and raw_mode.strip() in VALID_PERMISSION_MODES
        normalized_mode = normalize_permission_mode(raw_mode, default="read_only") if mode_valid else "read_only"
        if normalized_mode == "full_rw":
            cli_permission = "danger-full-access"
            permission_note = "permission-mode=danger-full-access; approval-policy=never; no-os-blacklist"
            write_granted = False
        elif mode_valid and effective_scope:
            # Covers workspace_rw plus T-07 legacy contexts (valid read_only default + owner grant).
            cli_permission = "workspace-write"
            grant_id = ctx.active_approval_id if isinstance(ctx.active_approval_id, str) and ctx.active_approval_id.strip() else "none"
            permission_note = f"permission-mode=workspace-write; approval-policy=never; write-grant={grant_id}"
            write_granted = True
        else:
            # Fail-closed for missing/unknown permission_mode or workspace_rw without a grant.
            cli_permission = "read-only"
            permission_note = "permission-mode=read-only; approval-policy=never"
            write_granted = False

        env = self._build_env(resolution_env)
        prompt_res = self._build_prompt_result(ctx)
        requested_sid = ctx.trigger_session_id if isinstance(ctx.trigger_session_id, str) and ctx.trigger_session_id.strip() else None
        retried_invalid_session = False
        retried_transient_stream = False
        session_restarted = False
        deadline = time.monotonic() + float(ctx.timeout_sec)
        while True:
            remaining = max(0.2, deadline - time.monotonic())
            rc, stdout, stderr = await self._invoke_cli(
                ctx,
                base_cmd=base_cmd,
                env=env,
                workspace=workspace,
                cli_permission=cli_permission,
                prompt_text=prompt_res.prompt,
                session_id=requested_sid,
                timeout_sec=remaining,
            )
            if rc != 0:
                if requested_sid and not retried_invalid_session and self._is_invalid_session_error(stdout, stderr):
                    # T-10 P1-2: only an explicit invalid/missing session error with no valid
                    # assistant output is safe to retry once; network/API/timeout never retry.
                    retried_invalid_session = True
                    session_restarted = True
                    requested_sid = None
                    prompt_res = self._build_prompt_result(ctx, force_bootstrap=True)
                    continue
                if not retried_transient_stream and self._is_transient_stream_error(stdout, stderr):
                    # Upstream SSE may close before DSH's provider retry policy handles
                    # STREAM_CLOSED. One bounded retry with the same session covers
                    # transient drops, but if the failed turn already executed a
                    # side-effecting tool call, re-sending the prompt can repeat it;
                    # the root fix belongs in DSH's provider retry policy.
                    if deadline - time.monotonic() >= (
                        TRANSIENT_STREAM_RETRY_DELAY_SEC + TRANSIENT_STREAM_MIN_ATTEMPT_SEC
                    ):
                        retried_transient_stream = True
                        await asyncio.sleep(TRANSIENT_STREAM_RETRY_DELAY_SEC)
                        continue
                tail = redact(stderr.strip()[-300:], [self.api_key], 300) if stderr.strip() else ""
                raise AdapterError(f"Headless DSH exited with code {rc}" + (f": {tail}" if tail else ""))
            parsed = parse_headless_ndjson(stdout)
            final = parsed["final"]
            session_id = parsed["session_id"]
            if final is None:
                raise AdapterProtocolError("Headless DSH NDJSON stream ended without a final event")
            reason = final.get("reason")
            if not (isinstance(reason, dict) and reason.get("kind") == "completed"):
                kind = reason.get("kind") if isinstance(reason, dict) else reason
                raise AdapterError(f"Headless DSH did not complete: final.reason.kind={kind!r}")
            if not session_id:
                raise AdapterProtocolError("Headless DSH NDJSON stream did not report a sessionId")
            final_sid = final.get("sessionId")
            if final_sid and final_sid != session_id:
                raise AdapterProtocolError("Headless DSH sessionId mismatch between session and final events")
            if requested_sid and session_id != requested_sid:
                raise AdapterProtocolError("Headless DSH returned a different sessionId than requested")
            raw_text = final.get("text")
            if not isinstance(raw_text, str) or not raw_text.strip():
                raise AdapterProtocolError("Headless DSH final event carried an empty answer")
            break

        _build, parse_structured_reply = _load_shared_protocol()
        structured = parse_structured_reply(
            raw_text,
            agent=ctx.agent,
            messages=ctx.messages,
            room_type=str(ctx.room.get("room_type") or "task"),
            current_stage=getattr(ctx, "current_stage", None),
            auto_parallel_enabled=bool(getattr(ctx, "auto_parallel_enabled", False)),
            collab_mode=str(getattr(ctx, "collab_mode", "sync") or "sync"),
            collab_state=getattr(ctx, "collab_state", None),
        )
        if not structured.content.strip():
            raise AdapterProtocolError("Headless DSH structured reply left empty message content")
        note_parts = [f"{note}; control_parsed={structured.control_parsed}"]
        if structured.downgrade_reason:
            note_parts.append(structured.downgrade_reason)
        note_parts.append(permission_note)
        if retried_transient_stream:
            note_parts.append("transient_stream_retry=true")
        existing_meta = ctx.session_meta if isinstance(ctx.session_meta, dict) else {}
        keep_created = (
            not session_restarted
            and bool(ctx.trigger_session_id)
            and session_id == ctx.trigger_session_id
            and isinstance(existing_meta.get("created_at"), str)
            and bool(existing_meta.get("created_at"))
        )
        session_meta = {
            "mode": "persistent",
            "stage": int(getattr(ctx, "current_stage", 1) or 1),
            "invalidated": False,
            "archived": False,
            "created_at": str(existing_meta.get("created_at")) if keep_created else now_iso(),
        }
        return DispatchResult(
            kind=structured.kind,
            content=structured.content,
            mentions=structured.mentions,
            reply_to=structured.reply_to,
            refs=structured.refs,
            session_id=session_id,
            runtime_backend="dsh-headless-cli",
            backend_note="; ".join(note_parts),
            needs_owner_input=bool(structured.needs_owner_input),
            owner_question=structured.owner_question,
            session_meta=session_meta,
            session_restarted=bool(session_restarted),
            prompt_chars=int(prompt_res.prompt_chars),
            context_mode=str(prompt_res.context_mode),
            window_size=int(prompt_res.window_size),
            cache_latest_seq=int(prompt_res.cache_latest_seq),
            resolved_model="",
            parallel_spec=getattr(structured, "parallel_spec", None),
        )

    async def cancel(self, dispatch_id: str) -> None:
        proc = self._procs.pop(dispatch_id, None)
        if proc is None or proc.returncode is not None:
            return
        kill_process_tree(proc.pid)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            pass
