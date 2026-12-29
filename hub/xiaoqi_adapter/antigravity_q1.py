"""Antigravity Q1 Automatic Adapter for Xiao Qi (Coral Chat Hub Phase 2 / 3.1 / T-10).

Uses ONLY documented local Antigravity APIs (zero extra API key, reuses Owner's
Google AI Pro Antigravity subscription):
  1. `POST http://<ls_address>/product.v1.ConversationService/CreateConversation`
     (first turn / self-heal bootstrap / legacy stateless turns)
  2. Official `agentapi send-message <conversation_id> <content>` (NEVER `--as-user`)
     for persistent per-room multi-turn continuation (T-20261226-10).
  3. `POST http://<ls_address>/product.v1.ConversationService/GetConversation`
     (validates existing persistent sessions and polls until `RUN_STATE_IDLE`)
  4. Reads `<brain_dir>/<conversation_id>/.system_generated/logs/transcript_full.jsonl`
     (falling back to `transcript.jsonl`) AFTER the pre-send baseline to extract
     only the new MODEL reply and the host's real resolved `model` name.
  5. Archives persistent sessions ONLY on room `DELETE` via
     `close_session()` (or on failed/cancelled newly created conversations;
     never on `COMPLETED` or `PAUSED_*`), preserving legacy per-turn
     `auto_archive` when persistent mode is disabled.

Safety & Self-Healing Guarantees:
  - Lazy discovery + in-memory endpoint cache with `generation`, `discovery`
    (`ok | rediscovering | unavailable`), and `last_refresh_at`.
  - Pre-send connection failures (`httpx.ConnectError` before request reaches
    server) invalidate cache, reload bridge once after backoff, and retry ONCE.
  - Post-send timeouts NEVER duplicate `CreateConversation` or `send-message`.
  - `GetConversation` 5xx / timeout / transport errors raise retryable
    unavailable/timeout and NEVER spawn duplicate parallel sessions; ONLY
    definitive invalid states (404, archived, model mismatch, missing/
    malformed binding) trigger self-heal new-session bootstrap.
  - Strictly enforces loopback-only `ls_address`, strips ALL `ANTIGRAVITY_*`
    child env vars except `ANTIGRAVITY_LS_ADDRESS` & `ANTIGRAVITY_CSRF_TOKEN`,
    unwraps Windows `agentapi.bat` to avoid `cmd.exe` newline/8191-char limits,
    and redacts `csrf_token`, `ls_address`, and `conv_id` from error strings.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from backend.adapters.base import (
    AdapterError,
    AdapterProtocolError,
    AdapterTimeout,
    AdapterUnavailable,
    BaseAdapter,
    DispatchContext,
    DispatchResult,
)
from backend.process_utils import kill_process_tree

from .protocol import PromptBuildResult, build_turn_prompt_ex, parse_structured_reply

VALID_Q1_MODELS = (
    # Tier aliases (backward-compatible)
    "pro",
    "flash",
    "flash_lite",
    # Explicit Gemini Neon IDs
    "gemini-4-neon-low",
    "gemini-4-neon-medium",
    "gemini-4-neon-high",
    "gemini-4-neon-xhigh",
    # Explicit Gemini Helium IDs
    "gemini-helium-low",
    "gemini-helium-medium",
    "gemini-helium-high",
    "gemini-helium-tiered-high",
    "gemini-helium-tiered-xhigh",
    # Explicit Gemini Hydrogen IDs
    "gemini-4-hydrogen-low",
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-xhigh",
    "gemini-4-hydrogen-tiered-high",
    "gemini-4-hydrogen-tiered-xhigh",
    # Explicit Flash / Lite IDs
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash-tiered",
)
DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"
MAX_AGENTAPI_CONTENT_CHARS = 24000
_OVERSIZED_MSG_THRESHOLD = 3000
_SAFE_MODEL_RE = re.compile(r"[^A-Za-z0-9._:/ -]+")
_BAT_FORWARD_RE = re.compile(r'^\s*"([^"]+\.exe)"\s+agentapi\s+%\*\s*$', re.IGNORECASE)
_INDEX_CHUNK_REF_RE = re.compile(r"(chunks/seq_\d+_\d+\.md#L\d+-L\d+)")
_INDEX_SEQ_RE = re.compile(r"(?:\bseq=(\d+)\b|^\|\s*(\d+)\s*\|)")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def is_loopback_address(address: str) -> bool:
    """Return True iff `address` (`host:port`) strictly targets loopback."""
    raw = (address or "").strip()
    if not raw or "://" in raw or "/" in raw or "@" in raw:
        return False
    parsed = urlparse(f"http://{raw}")
    host = (parsed.hostname or "").lower()
    if host not in ("localhost", "127.0.0.1", "::1"):
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    return port is not None and 1 <= port <= 65535


def redact_secret(text: Any, secrets: list[str] | None = None, max_len: int = 800) -> str:
    out = str(text or "")
    for secret in secrets or []:
        if secret:
            out = out.replace(secret, "***")
    if len(out) > max_len:
        out = out[:max_len] + "...[truncated]"
    return out


def sanitize_resolved_model(raw: Any, *, max_len: int = 80) -> str:
    """Sanitize and bound a host-reported model string; returns '' on invalid input."""
    if not isinstance(raw, str):
        return ""
    cleaned = _SAFE_MODEL_RE.sub("", raw.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


def _with_retryable(exc: AdapterError, retryable: bool) -> AdapterError:
    setattr(exc, "retryable", bool(retryable))
    return exc


class _PreSendConnectError(Exception):
    """Raised ONLY when ConnectError prevented the request from reaching the server."""


class _AuthRejectedError(Exception):
    """Raised on HTTP 401/403 before a conversation is created."""

    def __init__(self, status_code: int):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class _HttpNotFoundError(Exception):
    """Raised when GetConversation explicitly returns HTTP 404."""


class _TransientServerError(Exception):
    """Raised when an RPC returns HTTP 5xx (must NOT be mistaken for 404)."""

    def __init__(self, status_code: int, preview: str):
        super().__init__(f"HTTP {status_code}: {preview}")
        self.status_code = status_code
        self.preview = preview


@dataclass
class Q1BridgeConfig:
    ls_address: str = ""
    csrf_token: str = ""
    project_id: str = ""
    brain_dir: Path = DEFAULT_BRAIN_DIR
    model: str = "flash"
    auto_archive: bool = True
    source: str = "none"
    updated_at: str | None = None

    @property
    def configured(self) -> bool:
        return bool(
            self.ls_address
            and self.csrf_token
            and is_loopback_address(self.ls_address)
        )

    def fingerprint(self) -> str:
        """Non-reversible hash of endpoint + credential for change detection."""
        if not self.configured:
            return ""
        raw = f"{self.ls_address}|{self.csrf_token}|{self.project_id}|{self.model}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def public_status(self) -> dict[str, Any]:
        """Sanitized status dict for authenticated bridge endpoints (no secret!)."""
        return {
            "configured": self.configured,
            "source": self.source,
            "ls_address": self.ls_address if is_loopback_address(self.ls_address) else "",
            "project_id": self.project_id,
            "brain_dir": str(self.brain_dir),
            "model": self.model,
            "auto_archive": self.auto_archive,
            "updated_at": self.updated_at,
        }


@dataclass
class TranscriptBaseline:
    line_count: int = 0
    max_step_index: int = -1
    file_name: str = ""


@dataclass
class TranscriptExtraction:
    reply: str | None = None
    resolved_model: str = ""


def load_q1_config(
    bridge_file: Path | None = None,
    env: dict[str, str] | None = None,
) -> Q1BridgeConfig:
    """Load Q1 credentials from `q1_bridge.local.json` (preferred) or env vars."""
    environ = env if env is not None else os.environ
    default_model = (environ.get("CORAL_XIAOQI_MODEL") or "flash").strip()
    if default_model not in VALID_Q1_MODELS:
        default_model = "flash"
    default_archive = (environ.get("CORAL_Q1_AUTO_ARCHIVE") or "true").strip().lower() not in (
        "0",
        "false",
        "no",
    )
    default_brain = Path(
        environ.get("CORAL_ANTIGRAVITY_BRAIN_DIR") or str(DEFAULT_BRAIN_DIR)
    )

    if bridge_file is not None and bridge_file.is_file():
        try:
            raw = json.loads(bridge_file.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                ls_addr = str(raw.get("ls_address") or "").strip()
                csrf = str(raw.get("csrf_token") or "").strip()
                project_id = str(raw.get("project_id") or "").strip()
                model = str(raw.get("model") or default_model).strip()
                if model not in VALID_Q1_MODELS:
                    model = default_model
                brain_raw = str(raw.get("brain_dir") or "").strip()
                brain_dir = Path(brain_raw) if brain_raw else default_brain
                auto_archive = bool(raw.get("auto_archive", default_archive))
                updated_at = raw.get("updated_at")
                if ls_addr and csrf and is_loopback_address(ls_addr):
                    return Q1BridgeConfig(
                        ls_address=ls_addr,
                        csrf_token=csrf,
                        project_id=project_id,
                        brain_dir=brain_dir,
                        model=model,
                        auto_archive=auto_archive,
                        source="bridge_file",
                        updated_at=str(updated_at) if updated_at else None,
                    )
        except Exception:
            pass

    ls_addr = str(environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = str(environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    project_id = str(environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
    if ls_addr and csrf and is_loopback_address(ls_addr):
        return Q1BridgeConfig(
            ls_address=ls_addr,
            csrf_token=csrf,
            project_id=project_id,
            brain_dir=default_brain,
            model=default_model,
            auto_archive=default_archive,
            source="env",
            updated_at=None,
        )

    return Q1BridgeConfig(
        brain_dir=default_brain,
        model=default_model,
        auto_archive=default_archive,
        source="none",
    )


def save_q1_bridge(bridge_file: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and atomically persist Q1 bridge config; returns sanitized status."""
    ls_address = str(payload.get("ls_address") or "").strip()
    csrf_token = str(payload.get("csrf_token") or "").strip()
    if not is_loopback_address(ls_address):
        raise ValueError("ls_address must be a loopback host:port (localhost / 127.0.0.1)")
    if not csrf_token:
        raise ValueError("csrf_token is required")

    model = str(payload.get("model") or "flash").strip()
    if model not in VALID_Q1_MODELS:
        raise ValueError(f"model must be one of {VALID_Q1_MODELS}")

    project_id = str(payload.get("project_id") or "").strip()
    brain_dir = str(payload.get("brain_dir") or str(DEFAULT_BRAIN_DIR)).strip()
    auto_archive = bool(payload.get("auto_archive", True))
    updated_at = _now_iso()

    record = {
        "ls_address": ls_address,
        "csrf_token": csrf_token,
        "project_id": project_id,
        "brain_dir": brain_dir,
        "model": model,
        "auto_archive": auto_archive,
        "updated_at": updated_at,
    }
    bridge_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(bridge_file.parent), prefix=".q1_bridge_", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, bridge_file)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return load_q1_config(bridge_file=bridge_file).public_status()


def _unwrap_windows_agentapi_bat(bat_path: Path) -> list[str] | None:
    """If `bat_path` is a thin Windows `.bat/.cmd` wrapper forwarding to `<exe> agentapi %*`,
    return `[exe, "agentapi"]` so we invoke `<exe>` directly via `create_subprocess_exec`
    and avoid `cmd.exe`'s 8,191-char limit and newline truncation."""
    if os.name != "nt" or bat_path.suffix.lower() not in (".bat", ".cmd") or not bat_path.is_file():
        return None
    try:
        lines = bat_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for raw_line in lines:
        match = _BAT_FORWARD_RE.match(raw_line)
        if match:
            exe_path = Path(match.group(1))
            if exe_path.is_file():
                return [str(exe_path), "agentapi"]
    return None


def resolve_agentapi_command(
    explicit_command: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> tuple[list[str] | None, str]:
    """Locate official `agentapi` CLI without ever permitting `--as-user`."""
    environ = env if env is not None else os.environ
    cmd: list[str] | None = None
    note = ""

    if explicit_command:
        cmd = [str(part) for part in explicit_command if str(part)]
        note = "explicit agentapi_command"
    else:
        raw_env = str(environ.get("CORAL_AGENTAPI_COMMAND") or "").strip()
        if raw_env:
            try:
                parsed = json.loads(raw_env)
                if isinstance(parsed, list) and parsed and all(isinstance(x, str) and x for x in parsed):
                    cmd = list(parsed)
                else:
                    raise ValueError("not a non-empty JSON string list")
            except Exception:
                cmd = shlex.split(raw_env, posix=(os.name != "nt"))
            note = "CORAL_AGENTAPI_COMMAND"
        else:
            which = shutil.which("agentapi")
            if which:
                which_path = Path(which)
                unwrapped = _unwrap_windows_agentapi_bat(which_path)
                if unwrapped:
                    cmd = unwrapped
                    note = f"unwrapped agentapi binary: {unwrapped[0]}"
                elif os.name == "nt" and which_path.suffix.lower() in (".bat", ".cmd"):
                    comspec = os.environ.get("COMSPEC", "cmd.exe")
                    cmd = [comspec, "/d", "/c", str(which_path)]
                    note = f"agentapi batch launcher: {which_path}"
                else:
                    cmd = [str(which_path)]
                    note = f"agentapi launcher: {which_path}"

    if not cmd:
        return None, "agentapi CLI not found; install Antigravity CLI on PATH or set CORAL_AGENTAPI_COMMAND"

    if any(str(tok).strip().lower().startswith("--as-user") for tok in cmd):
        return None, "forbidden flag --as-user in agentapi command configuration"

    return cmd, note


def _build_clean_agentapi_env(
    cfg: Q1BridgeConfig,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Construct clean subprocess env: strip ALL `ANTIGRAVITY_*`, inject ONLY LS_ADDRESS & CSRF."""
    source = base_env if base_env is not None else os.environ
    clean: dict[str, str] = {}
    for key, val in source.items():
        if key.upper().startswith("ANTIGRAVITY_"):
            continue
        clean[key] = val
    # Ensure Windows system essentials are present even when tests pass `env={}`.
    if os.name == "nt":
        for sys_key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP"):
            if sys_key not in clean and sys_key in os.environ:
                clean[sys_key] = os.environ[sys_key]
    clean["ANTIGRAVITY_LS_ADDRESS"] = cfg.ls_address
    clean["ANTIGRAVITY_CSRF_TOKEN"] = cfg.csrf_token
    clean.setdefault("PYTHONIOENCODING", "utf-8")
    clean["PYTHONUTF8"] = "1"
    return clean


def _lookup_index_pointers_for_seqs(
    index_path: Path | str | None,
    seqs: set[int],
) -> dict[int, str]:
    """Parse `index.md` to resolve `seq -> <abs_dir>/chunks/seq_XXXX_YYYY.md#Lstart-Lend`."""
    if not index_path or not seqs:
        return {}
    path = Path(index_path)
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    base_dir = path.parent.resolve()
    result: dict[int, str] = {}
    for line in text.splitlines():
        ref_match = _INDEX_CHUNK_REF_RE.search(line)
        if not ref_match:
            continue
        seq_match = _INDEX_SEQ_RE.search(line)
        if not seq_match:
            continue
        seq_str = seq_match.group(1) or seq_match.group(2)
        if not seq_str:
            continue
        seq = int(seq_str)
        if seq in seqs:
            rel_ref = ref_match.group(1)
            rel_path, line_frag = rel_ref.split("#", 1)
            abs_target = (base_dir / rel_path).resolve()
            try:
                abs_target.relative_to(base_dir)
            except ValueError:
                continue
            result[seq] = f"{abs_target}#{line_frag}"
    return result


def snapshot_transcript_baseline(brain_dir: Path, conversation_id: str) -> TranscriptBaseline:
    """Capture current line count and max step_index before sending a continuation turn."""
    logs_dir = Path(brain_dir) / conversation_id / ".system_generated" / "logs"
    for fname in ("transcript_full.jsonl", "transcript.jsonl"):
        path = logs_dir / fname
        if not path.is_file():
            continue
        try:
            raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        max_step = -1
        for line in raw_lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                step_val = obj.get("step_index")
                if isinstance(step_val, int) and not isinstance(step_val, bool):
                    if step_val > max_step:
                        max_step = step_val
        return TranscriptBaseline(line_count=len(raw_lines), max_step_index=max_step, file_name=fname)
    return TranscriptBaseline()


def extract_model_reply_after(
    brain_dir: Path,
    conversation_id: str,
    baseline: TranscriptBaseline | None = None,
) -> TranscriptExtraction:
    """Extract final visible MODEL reply and host `model` strictly AFTER `baseline`."""
    logs_dir = Path(brain_dir) / conversation_id / ".system_generated" / "logs"
    base_lines = baseline.line_count if baseline is not None else 0
    base_step = baseline.max_step_index if baseline is not None else -1
    base_fname = baseline.file_name if baseline is not None else ""

    for fname in ("transcript_full.jsonl", "transcript.jsonl"):
        path = logs_dir / fname
        if not path.is_file():
            continue
        try:
            raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        last_content: str | None = None
        last_model: str = ""
        for idx, line in enumerate(raw_lines):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            step_val = obj.get("step_index")
            has_step = isinstance(step_val, int) and not isinstance(step_val, bool)
            if baseline is not None and (base_lines > 0 or base_step >= 0):
                if has_step and base_step >= 0:
                    if step_val <= base_step:
                        continue
                elif base_fname == fname and idx < base_lines:
                    continue

            raw_model = obj.get("model")
            if not raw_model and isinstance(obj.get("metadata"), dict):
                raw_model = obj["metadata"].get("model")
            cleaned_model = sanitize_resolved_model(raw_model)
            if cleaned_model:
                last_model = cleaned_model

            if (
                obj.get("source") == "MODEL"
                and obj.get("type") == "PLANNER_RESPONSE"
                and obj.get("status", "DONE") == "DONE"
            ):
                content = obj.get("content")
                if isinstance(content, str) and content.strip():
                    last_content = content.strip()

        if last_content:
            return TranscriptExtraction(reply=last_content, resolved_model=last_model)
    return TranscriptExtraction()


def extract_last_model_reply(brain_dir: Path, conversation_id: str) -> str | None:
    """Backward-compatible wrapper returning the final visible MODEL reply."""
    return extract_model_reply_after(brain_dir, conversation_id, baseline=None).reply


def _is_valid_conversation_id(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    cleaned = value.strip()
    if not cleaned or cleaned.startswith("-") or len(cleaned) > 200:
        return False
    return not any(ch in cleaned for ch in ("\r", "\n", "\x00", " ", "\t"))


class AntigravityQ1Adapter(BaseAdapter):
    """Drives Xiao Qi via Antigravity's local Connect HTTP+JSON ConversationService
    and official `agentapi send-message` for persistent per-room conversations."""

    name = "antigravity_q1"

    def __init__(
        self,
        *,
        bridge_file: Path | None = None,
        poll_interval_sec: float = 1.2,
        transcript_wait_sec: float = 4.0,
        rpc_timeout_sec: float = 20.0,
        retry_backoff_sec: float = 0.5,
        env: dict[str, str] | None = None,
        on_rediscover: Callable[[], None] | None = None,
        persistent_sessions: bool | None = None,
        agentapi_command: list[str] | None = None,
        agentapi_timeout_sec: float = 30.0,
    ):
        self.bridge_file = bridge_file
        self.poll_interval_sec = max(0.02, float(poll_interval_sec))
        self.transcript_wait_sec = max(0.1, float(transcript_wait_sec))
        self.rpc_timeout_sec = max(2.0, float(rpc_timeout_sec))
        self.retry_backoff_sec = max(0.0, float(retry_backoff_sec))
        self._env = env
        self._on_rediscover = on_rediscover
        self.persistent_sessions = persistent_sessions
        self._explicit_agentapi_command = list(agentapi_command) if agentapi_command else None
        self.agentapi_timeout_sec = max(1.0, float(agentapi_timeout_sec))

        # dispatch_id -> (cfg, conv_id, is_newly_created)
        self._active_conversations: dict[str, tuple[Q1BridgeConfig, str, bool]] = {}
        self._active_procs: dict[str, asyncio.subprocess.Process] = {}
        self._cancelled: set[str] = set()

        # Lazy in-memory discovery cache (never written to disk or logs)
        self._cached_cfg: Q1BridgeConfig | None = None
        self._cached_mtime: float | None = None
        self._cached_fp: str = ""
        self._generation: int = 0
        self._discovery_state: str = "unavailable"
        self._last_refresh_at: str | None = None

    def _is_persistent_enabled(self, ctx: DispatchContext) -> bool:
        if self.persistent_sessions is not None:
            return bool(self.persistent_sessions)
        environ = self._env if self._env is not None else os.environ
        raw_env = str(environ.get("CORAL_Q1_PERSISTENT_SESSIONS") or "").strip().lower()
        if raw_env in ("0", "false", "no", "off"):
            return False
        if raw_env in ("1", "true", "yes", "on"):
            return True
        return bool(getattr(ctx, "session_lifecycle_managed", False))

    def _bridge_mtime(self) -> float | None:
        if self.bridge_file is None:
            return None
        try:
            return self.bridge_file.stat().st_mtime
        except OSError:
            return None

    def _refresh_config(self, *, force: bool = False) -> Q1BridgeConfig:
        """Lazy load + hot-detect bridge file updates; bump generation on change."""
        mtime = self._bridge_mtime()
        if (
            not force
            and self._cached_cfg is not None
            and mtime == self._cached_mtime
        ):
            return self._cached_cfg

        cfg = load_q1_config(bridge_file=self.bridge_file, env=self._env)
        fp = cfg.fingerprint()
        if fp and fp != self._cached_fp:
            self._generation += 1
            self._last_refresh_at = _now_iso()
        self._cached_cfg = cfg
        self._cached_mtime = mtime
        self._cached_fp = fp
        if not cfg.configured:
            self._discovery_state = "unavailable"
        elif self._discovery_state == "unavailable":
            self._discovery_state = "ok"
        return cfg

    def invalidate_cache(self) -> None:
        self._cached_cfg = None
        self._cached_mtime = None

    def current_config(self) -> Q1BridgeConfig:
        return self._refresh_config(force=False)

    def describe_model_capabilities(
        self,
        *,
        room: dict[str, Any] | None = None,
        session_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Q1 can only choose model/effort when creating a new conversation."""
        meta = dict(session_meta or {})
        model = str(meta.get("resolved_model") or meta.get("model") or "")
        if not model:
            try:
                model = str(self.current_config().model or "")
            except Exception:
                model = ""
        return {
            "provider": "antigravity_q1",
            "model": model,
            "reasoning_effort": None,
            "default_model": model,
            "default_reasoning_effort": None,
            "available_models": [],
            "available_efforts": [],
            "can_switch_model": False,
            "can_switch_effort": False,
            "apply_scope": "new_session_only",
            "lock_reason": "Antigravity Q1 仅在新开会话时可指定模型/强度，当前会话不可更改",
        }

    def status(self) -> dict[str, Any]:
        """Authenticated bridge status (backward-compatible with API Contract v1.1+)."""
        cfg = self.current_config()
        out = cfg.public_status()
        out["discovery"] = self._discovery_state if cfg.configured else "unavailable"
        out["generation"] = self._generation
        out["last_refresh_at"] = self._last_refresh_at or cfg.updated_at
        return out

    def discovery_status(self) -> dict[str, Any]:
        """Strictly redacted discovery health summary for /api/health (NO port/CSRF/session)."""
        cfg = self.current_config()
        return {
            "discovery": self._discovery_state if cfg.configured else "unavailable",
            "configured": cfg.configured,
            "source": cfg.source,
            "model": cfg.model,
            "generation": self._generation,
            "last_refresh_at": self._last_refresh_at or cfg.updated_at,
        }

    async def _call_rpc(
        self,
        client: httpx.AsyncClient,
        cfg: Q1BridgeConfig,
        method: str,
        payload: dict[str, Any],
        *,
        distinguish_presend: bool = False,
        distinguish_status: bool = False,
        extra_secrets: list[str] | None = None,
    ) -> dict[str, Any]:
        url = f"http://{cfg.ls_address}/product.v1.ConversationService/{method}"
        headers = {
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": cfg.csrf_token,
        }
        secrets = [cfg.csrf_token, cfg.ls_address, *(extra_secrets or [])]
        try:
            resp = await client.post(url, headers=headers, json=payload)
        except httpx.ConnectError as exc:
            if distinguish_presend:
                raise _PreSendConnectError(redact_secret(exc, secrets, max_len=160)) from exc
            raise _with_retryable(
                AdapterUnavailable(f"Antigravity Q1 RPC {method} unreachable (connection refused)"),
                True,
            ) from exc
        except httpx.TimeoutException as exc:
            raise _with_retryable(
                AdapterTimeout(f"Antigravity Q1 RPC {method} timed out"),
                False,
            ) from exc
        except httpx.HTTPError as exc:
            raise _with_retryable(
                AdapterUnavailable(
                    f"Antigravity Q1 RPC {method} transport error: "
                    f"{redact_secret(type(exc).__name__, secrets, max_len=80)}"
                ),
                False,
            ) from exc

        if resp.status_code >= 400:
            if resp.status_code in (401, 403):
                if distinguish_presend:
                    raise _AuthRejectedError(resp.status_code)
                raise _with_retryable(
                    AdapterUnavailable(
                        f"Antigravity Q1 authentication rejected (HTTP {resp.status_code}); "
                        "refresh Q1 bridge from an active Antigravity session"
                    ),
                    False,
                )
            body_preview = redact_secret(resp.text, secrets, max_len=200)
            if distinguish_status:
                if resp.status_code == 404:
                    raise _HttpNotFoundError(body_preview)
                if resp.status_code >= 500:
                    raise _TransientServerError(resp.status_code, body_preview)
            raise _with_retryable(
                AdapterError(f"Antigravity Q1 RPC {method} failed (HTTP {resp.status_code}): {body_preview}"),
                False,
            )
        try:
            data = resp.json()
        except Exception as exc:
            raise _with_retryable(
                AdapterProtocolError(f"Antigravity Q1 RPC {method} returned non-JSON response"),
                False,
            ) from exc
        if not isinstance(data, dict):
            raise _with_retryable(
                AdapterProtocolError(f"Antigravity Q1 RPC {method} returned non-object JSON"),
                False,
            )
        return data

    async def ping(self) -> dict[str, Any]:
        """Lightweight read-only reachability check (does not create a conversation)."""
        cfg = self._refresh_config(force=True)
        info = cfg.public_status()
        info["generation"] = self._generation
        info["last_refresh_at"] = self._last_refresh_at or cfg.updated_at
        if not cfg.configured:
            self._discovery_state = "unavailable"
            info["discovery"] = "unavailable"
            info["reachable"] = False
            info["error"] = "not configured"
            return info
        try:
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                await self._call_rpc(client, cfg, "ListConversations", {"pageSize": 1})
            self._discovery_state = "ok"
            info["discovery"] = "ok"
            info["reachable"] = True
            info["error"] = None
        except Exception as exc:
            self._discovery_state = "unavailable"
            info["discovery"] = "unavailable"
            info["reachable"] = False
            info["error"] = redact_secret(exc, [cfg.csrf_token, cfg.ls_address], max_len=200)
        return info

    async def _cleanup_conversation(
        self,
        cfg: Q1BridgeConfig,
        conversation_id: str,
        *,
        delete: bool = False,
        timeout_sec: float = 5.0,
    ) -> bool:
        if not _is_valid_conversation_id(conversation_id) or not cfg.configured:
            return False
        method = "DeleteConversation" if delete else "UpdateConversation"
        payload: dict[str, Any] = (
            {"conversationId": conversation_id}
            if delete
            else {"conversationId": conversation_id, "annotations": {"archived": True}}
        )
        try:
            async with httpx.AsyncClient(timeout=timeout_sec, trust_env=False) as client:
                await self._call_rpc(
                    client,
                    cfg,
                    method,
                    payload,
                    distinguish_status=True,
                    extra_secrets=[conversation_id],
                )
            return True
        except _HttpNotFoundError:
            # Idempotent: already deleted/gone.
            return True
        except Exception:
            return False

    async def close_session(self, session_id: str, *, reason: str = "") -> bool:
        """Best-effort idempotent archive of a room's persistent Q1 conversation.

        Called ONLY on room DELETE (never on COMPLETED or PAUSED_*). Never raises.
        """
        if not _is_valid_conversation_id(session_id):
            return False
        try:
            cfg = self._refresh_config(force=False)
            if not cfg.configured:
                cfg = self._refresh_config(force=True)
            if not cfg.configured:
                return False
            return await self._cleanup_conversation(cfg, session_id.strip(), delete=False, timeout_sec=5.0)
        except Exception:
            return False

    async def cancel(self, dispatch_id: str) -> None:
        self._cancelled.add(dispatch_id)
        proc = self._active_procs.pop(dispatch_id, None)
        if proc is not None and proc.returncode is None:
            try:
                kill_process_tree(proc.pid)
            except Exception:
                pass
        active = self._active_conversations.pop(dispatch_id, None)
        if active is not None:
            cfg, conv_id, is_new = active
            if is_new:
                await self._cleanup_conversation(cfg, conv_id, delete=False)

    async def _ensure_configured(self) -> Q1BridgeConfig:
        cfg = self._refresh_config(force=False)
        if not cfg.configured and self._on_rediscover is not None:
            try:
                self._on_rediscover()
            except Exception:
                pass
            cfg = self._refresh_config(force=True)
        if not cfg.configured:
            self._discovery_state = "unavailable"
            raise _with_retryable(
                AdapterUnavailable(
                    "Antigravity Q1 bridge is not configured; open an active Antigravity session "
                    "or run xiaoqi_adapter/sync_q1_bridge.py"
                ),
                False,
            )
        return cfg

    async def _rediscover_once(self) -> Q1BridgeConfig:
        self._discovery_state = "rediscovering"
        self.invalidate_cache()
        if self.retry_backoff_sec > 0:
            await asyncio.sleep(self.retry_backoff_sec)
        if self._on_rediscover is not None:
            try:
                self._on_rediscover()
            except Exception:
                pass
        return self._refresh_config(force=True)

    async def _create_conversation_with_self_heal(
        self,
        client: httpx.AsyncClient,
        create_payload: dict[str, Any],
    ) -> tuple[Q1BridgeConfig, dict[str, Any]]:
        """Create a conversation with 1 safe pre-send rediscovery retry."""
        cfg = await self._ensure_configured()
        first_fp = cfg.fingerprint()
        try:
            created = await self._call_rpc(
                client,
                cfg,
                "CreateConversation",
                create_payload,
                distinguish_presend=True,
            )
            self._discovery_state = "ok"
            return cfg, created
        except _PreSendConnectError:
            cfg2 = await self._rediscover_once()
            if not cfg2.configured:
                self._discovery_state = "unavailable"
                raise _with_retryable(
                    AdapterUnavailable(
                        "Antigravity Q1 CreateConversation unreachable and no refreshed bridge found"
                    ),
                    True,
                )
            try:
                created = await self._call_rpc(
                    client,
                    cfg2,
                    "CreateConversation",
                    create_payload,
                    distinguish_presend=True,
                )
                self._discovery_state = "ok"
                return cfg2, created
            except _PreSendConnectError as exc2:
                self._discovery_state = "unavailable"
                raise _with_retryable(
                    AdapterUnavailable(
                        "Antigravity Q1 CreateConversation unreachable after rediscovery retry; "
                        "verify Antigravity is running and bridge is refreshed"
                    ),
                    True,
                ) from exc2
            except _AuthRejectedError as exc2:
                self._discovery_state = "unavailable"
                raise _with_retryable(
                    AdapterUnavailable(
                        f"Antigravity Q1 authentication rejected (HTTP {exc2.status_code}); "
                        "refresh Q1 bridge from an active Antigravity session"
                    ),
                    False,
                ) from exc2
        except _AuthRejectedError as exc:
            cfg2 = await self._rediscover_once()
            if cfg2.configured and cfg2.fingerprint() != first_fp:
                try:
                    created = await self._call_rpc(
                        client,
                        cfg2,
                        "CreateConversation",
                        create_payload,
                        distinguish_presend=True,
                    )
                    self._discovery_state = "ok"
                    return cfg2, created
                except (_PreSendConnectError, _AuthRejectedError) as exc2:
                    self._discovery_state = "unavailable"
                    raise _with_retryable(
                        AdapterUnavailable(
                            "Antigravity Q1 authentication rejected even after bridge refresh"
                        ),
                        False,
                    ) from exc2
            self._discovery_state = "unavailable"
            raise _with_retryable(
                AdapterUnavailable(
                    f"Antigravity Q1 authentication rejected (HTTP {exc.status_code}); "
                    "refresh Q1 bridge from an active Antigravity session"
                ),
                False,
            ) from exc

    async def _probe_existing_conversation(
        self,
        client: httpx.AsyncClient,
        conv_id: str,
    ) -> tuple[Q1BridgeConfig, bool, str]:
        """Validate an existing persistent conversation via read-only GetConversation.

        Returns `(cfg, is_valid_unarchived, reason)`:
          - HTTP 200 & not archived -> `(cfg, True, "ok")`
          - HTTP 404 -> `(cfg, False, "not_found")`
          - HTTP 200 & archived=True -> `(cfg, False, "archived")`
          - HTTP 5xx / timeout / connection error -> raises retryable error (NEVER spawns parallel session!).
        """
        cfg = await self._ensure_configured()
        first_fp = cfg.fingerprint()

        async def _probe_once(active_cfg: Q1BridgeConfig) -> dict[str, Any]:
            return await self._call_rpc(
                client,
                active_cfg,
                "GetConversation",
                {"conversationId": conv_id},
                distinguish_presend=True,
                distinguish_status=True,
                extra_secrets=[conv_id],
            )

        try:
            info = await _probe_once(cfg)
            self._discovery_state = "ok"
        except _HttpNotFoundError:
            self._discovery_state = "ok"
            return cfg, False, "not_found"
        except _TransientServerError as exc:
            raise _with_retryable(
                AdapterUnavailable(
                    f"Antigravity Q1 GetConversation transient server error (HTTP {exc.status_code}); "
                    "not creating duplicate session"
                ),
                True,
            ) from exc
        except _PreSendConnectError:
            cfg2 = await self._rediscover_once()
            if not cfg2.configured:
                self._discovery_state = "unavailable"
                raise _with_retryable(
                    AdapterUnavailable(
                        "Antigravity Q1 GetConversation unreachable and no refreshed bridge found"
                    ),
                    True,
                )
            try:
                info = await _probe_once(cfg2)
                cfg = cfg2
                self._discovery_state = "ok"
            except _HttpNotFoundError:
                self._discovery_state = "ok"
                return cfg2, False, "not_found"
            except _TransientServerError as exc2:
                raise _with_retryable(
                    AdapterUnavailable(
                        f"Antigravity Q1 GetConversation transient server error (HTTP {exc2.status_code})"
                    ),
                    True,
                ) from exc2
            except _PreSendConnectError as exc2:
                self._discovery_state = "unavailable"
                raise _with_retryable(
                    AdapterUnavailable(
                        "Antigravity Q1 GetConversation unreachable after rediscovery retry"
                    ),
                    True,
                ) from exc2
            except _AuthRejectedError as exc2:
                self._discovery_state = "unavailable"
                raise _with_retryable(
                    AdapterUnavailable(
                        f"Antigravity Q1 authentication rejected (HTTP {exc2.status_code})"
                    ),
                    False,
                ) from exc2
        except _AuthRejectedError as exc:
            cfg2 = await self._rediscover_once()
            if cfg2.configured and cfg2.fingerprint() != first_fp:
                try:
                    info = await _probe_once(cfg2)
                    cfg = cfg2
                    self._discovery_state = "ok"
                except _HttpNotFoundError:
                    self._discovery_state = "ok"
                    return cfg2, False, "not_found"
                except _TransientServerError as exc2:
                    raise _with_retryable(
                        AdapterUnavailable(
                            f"Antigravity Q1 GetConversation transient server error (HTTP {exc2.status_code})"
                        ),
                        True,
                    ) from exc2
                except (_PreSendConnectError, _AuthRejectedError) as exc2:
                    self._discovery_state = "unavailable"
                    raise _with_retryable(
                        AdapterUnavailable(
                            "Antigravity Q1 authentication rejected even after bridge refresh"
                        ),
                        False,
                    ) from exc2
            else:
                self._discovery_state = "unavailable"
                raise _with_retryable(
                    AdapterUnavailable(
                        f"Antigravity Q1 authentication rejected (HTTP {exc.status_code}); "
                        "refresh Q1 bridge from an active Antigravity session"
                    ),
                    False,
                ) from exc

        annotations = info.get("annotations") or {}
        if isinstance(annotations, dict) and annotations.get("archived") is True:
            return cfg, False, "archived"
        return cfg, True, "ok"

    async def _send_message_via_agentapi(
        self,
        cfg: Q1BridgeConfig,
        conv_id: str,
        content: str,
        *,
        timeout_sec: float,
        dispatch_id: str,
    ) -> None:
        """Deliver continuation turn via official `agentapi send-message <conv_id> <content>`."""
        if not _is_valid_conversation_id(conv_id):
            raise _with_retryable(
                AdapterProtocolError("Invalid conversation id for agentapi send-message"),
                False,
            )
        base_cmd, resolve_note = resolve_agentapi_command(
            explicit_command=self._explicit_agentapi_command,
            env=self._env,
        )
        if not base_cmd:
            raise _with_retryable(AdapterUnavailable(resolve_note), False)

        argv = list(base_cmd) + ["send-message", conv_id, content]
        if any(str(tok).strip().lower().startswith("--as-user") for tok in argv):
            raise _with_retryable(
                AdapterProtocolError("Refusing to execute agentapi with forbidden --as-user flag"),
                False,
            )

        clean_env = _build_clean_agentapi_env(cfg, base_env=self._env)
        secrets = [cfg.csrf_token, cfg.ls_address, conv_id]
        kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.DEVNULL,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": clean_env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True

        try:
            proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        except FileNotFoundError as exc:
            raise _with_retryable(
                AdapterUnavailable(
                    f"agentapi executable not found ({redact_secret(base_cmd[0], secrets, max_len=120)})"
                ),
                False,
            ) from exc
        except OSError as exc:
            raise _with_retryable(
                AdapterUnavailable(
                    f"Failed to launch agentapi send-message: {redact_secret(exc, secrets, max_len=200)}"
                ),
                False,
            ) from exc

        self._active_procs[dispatch_id] = proc
        try:
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=max(0.5, float(timeout_sec)),
                )
            except asyncio.TimeoutError as exc:
                kill_process_tree(proc.pid)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
                # Post-send timeout: NEVER blindly retry send-message.
                raise _with_retryable(
                    AdapterTimeout(
                        f"Antigravity Q1 agentapi send-message timed out after {float(timeout_sec):.1f}s"
                    ),
                    False,
                ) from exc
            except asyncio.CancelledError:
                kill_process_tree(proc.pid)
                raise
        finally:
            self._active_procs.pop(dispatch_id, None)

        if proc.returncode != 0:
            err_raw = (stderr_b or b"").decode("utf-8", errors="replace").strip()
            out_raw = (stdout_b or b"").decode("utf-8", errors="replace").strip()
            detail = redact_secret(err_raw or out_raw or f"exit code {proc.returncode}", secrets, max_len=260)
            raise _with_retryable(
                AdapterUnavailable(f"Antigravity Q1 agentapi send-message failed (rc={proc.returncode}): {detail}"),
                False,
            )

    def _build_prompt_with_agentapi_guard(
        self,
        ctx: DispatchContext,
        *,
        has_active_session: bool,
        last_delivered_seq: int | None,
    ) -> PromptBuildResult:
        index_path = getattr(ctx, "context_cache_index_path", None)
        cache_seq = int(getattr(ctx, "context_cache_latest_seq", 0) or 0)
        prompt_res = build_turn_prompt_ex(
            agent=ctx.agent,
            room=ctx.room,
            messages=ctx.messages,
            turn_no=ctx.turn_no,
            memory_env=self._env,
            effective_write_scope=getattr(ctx, "effective_write_scope", None),
            workspace_dir=ctx.workspace_dir,
            permission_mode=getattr(ctx, "permission_mode", None),
            unconsumed_owner_anchor_seq=getattr(ctx, "unconsumed_owner_anchor_seq", None),
            pause_boundary_seq=getattr(ctx, "pause_boundary_seq", None),
            current_stage=getattr(ctx, "current_stage", None),
            has_active_session=has_active_session,
            last_delivered_seq=last_delivered_seq,
            context_cache_index_path=index_path,
            context_cache_latest_seq=cache_seq,
            collab_mode=str(getattr(ctx, "collab_mode", "sync") or "sync"),
            collab_state=getattr(ctx, "collab_state", None),
            auto_parallel_enabled=bool(getattr(ctx, "auto_parallel_enabled", False)),
        )
        if (
            has_active_session
            and prompt_res.prompt_chars > MAX_AGENTAPI_CONTENT_CHARS
            and index_path
        ):
            oversized_seqs = {
                int(m.get("seq") or 0)
                for m in ctx.messages
                if int(m.get("seq") or 0) in set(prompt_res.included_seqs)
                and len(str(m.get("content") or "")) > _OVERSIZED_MSG_THRESHOLD
            }
            pointers = _lookup_index_pointers_for_seqs(index_path, oversized_seqs)
            if pointers:
                prompt_res = build_turn_prompt_ex(
                    agent=ctx.agent,
                    room=ctx.room,
                    messages=ctx.messages,
                    turn_no=ctx.turn_no,
                    memory_env=self._env,
                    effective_write_scope=getattr(ctx, "effective_write_scope", None),
                    workspace_dir=ctx.workspace_dir,
                    permission_mode=getattr(ctx, "permission_mode", None),
                    unconsumed_owner_anchor_seq=getattr(ctx, "unconsumed_owner_anchor_seq", None),
                    pause_boundary_seq=getattr(ctx, "pause_boundary_seq", None),
                    current_stage=getattr(ctx, "current_stage", None),
                    has_active_session=has_active_session,
                    last_delivered_seq=last_delivered_seq,
                    context_cache_index_path=index_path,
                    context_cache_latest_seq=cache_seq,
                    pointer_overrides=pointers,
                    collab_mode=str(getattr(ctx, "collab_mode", "sync") or "sync"),
                    collab_state=getattr(ctx, "collab_state", None),
                )
        return prompt_res

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        persistent = self._is_persistent_enabled(ctx)
        cfg_preview = self._refresh_config(force=False)
        cur_stage = int(getattr(ctx, "current_stage", 1) or 1)
        raw_meta = ctx.session_meta if isinstance(getattr(ctx, "session_meta", None), dict) else {}
        trigger_sid = ctx.trigger_session_id.strip() if isinstance(ctx.trigger_session_id, str) else ""

        meta_model = str(raw_meta.get("model") or "").strip()
        model_ok = (not meta_model) or (meta_model == cfg_preview.model)

        is_legacy_or_invalid_binding = False
        old_session_to_cleanup: str | None = None
        candidate_persistent = False

        if persistent and _is_valid_conversation_id(trigger_sid):
            if (
                raw_meta.get("mode") == "persistent"
                and raw_meta.get("archived") is not True
                and raw_meta.get("invalidated") is not True
                and model_ok
            ):
                candidate_persistent = True
            else:
                is_legacy_or_invalid_binding = True
                # If it was a previous unarchived persistent session replaced by model switch,
                # best-effort archive it once the replacement session succeeds.
                if raw_meta.get("mode") == "persistent" and raw_meta.get("archived") is not True:
                    old_session_to_cleanup = trigger_sid
        elif persistent and trigger_sid:
            # Malformed session ID -> treat as invalid binding and rebuild cleanly.
            is_legacy_or_invalid_binding = True

        deadline = time.monotonic() + float(ctx.timeout_sec)
        conv_id: str | None = None
        cfg: Q1BridgeConfig = cfg_preview
        use_existing = False
        session_restarted = False
        is_newly_created = False
        baseline: TranscriptBaseline | None = None

        try:
            async with httpx.AsyncClient(timeout=self.rpc_timeout_sec, trust_env=False) as client:
                if candidate_persistent:
                    cfg, valid, invalid_reason = await self._probe_existing_conversation(client, trigger_sid)
                    # Re-check model after potential bridge refresh during probe.
                    if valid and meta_model and meta_model != cfg.model:
                        valid = False
                        invalid_reason = "model_changed"
                        old_session_to_cleanup = trigger_sid
                    if valid:
                        use_existing = True
                        conv_id = trigger_sid
                    else:
                        use_existing = False
                        session_restarted = True
                        if invalid_reason not in ("not_found", "archived"):
                            old_session_to_cleanup = trigger_sid
                elif is_legacy_or_invalid_binding:
                    session_restarted = True

                raw_delivered = getattr(ctx, "last_delivered_seq", None)
                valid_delivered = (
                    raw_delivered
                    if (use_existing and isinstance(raw_delivered, int) and not isinstance(raw_delivered, bool) and raw_delivered >= 0)
                    else None
                )
                prompt_res = self._build_prompt_with_agentapi_guard(
                    ctx,
                    has_active_session=use_existing,
                    last_delivered_seq=valid_delivered,
                )

                if use_existing and conv_id is not None:
                    baseline = snapshot_transcript_baseline(cfg.brain_dir, conv_id)
                    remaining_send = max(0.5, min(self.agentapi_timeout_sec, deadline - time.monotonic()))
                    await self._send_message_via_agentapi(
                        cfg,
                        conv_id,
                        prompt_res.prompt,
                        timeout_sec=remaining_send,
                        dispatch_id=ctx.dispatch_id,
                    )
                    self._active_conversations[ctx.dispatch_id] = (cfg, conv_id, False)
                else:
                    create_title = (
                        f"[CoralHub {ctx.room_id} S{cur_stage}] {str(ctx.room.get('title') or '')[:48]}"
                        if persistent
                        else f"[CoralHub {ctx.room_id} T{ctx.turn_no}] {str(ctx.room.get('title') or '')[:48]}"
                    )
                    create_payload: dict[str, Any] = {
                        "title": create_title,
                        "model": cfg.model,
                        "tags": ["coral-hub", ctx.room_id],
                        "prompt": [{"text": prompt_res.prompt}],
                    }
                    if cfg.project_id:
                        create_payload["projectId"] = cfg.project_id

                    cfg, created = await self._create_conversation_with_self_heal(client, create_payload)
                    conv_obj = created.get("conversation", created)
                    conv_id = str(conv_obj.get("id") or "").strip() if isinstance(conv_obj, dict) else ""
                    if not conv_id:
                        raise _with_retryable(
                            AdapterProtocolError("CreateConversation returned no conversation id"),
                            False,
                        )
                    is_newly_created = True
                    baseline = None
                    self._active_conversations[ctx.dispatch_id] = (cfg, conv_id, True)

                # Poll GetConversation until RUN_STATE_IDLE.
                # For continuation turns via `agentapi send-message`, if the host momentarily
                # still reports IDLE before flipping to RUNNING (no new transcript reply yet),
                # wait up to `transcript_wait_sec` before concluding IDLE.
                idle_grace_deadline: float | None = None
                while True:
                    if ctx.dispatch_id in self._cancelled:
                        raise asyncio.CancelledError("dispatch cancelled")
                    if time.monotonic() >= deadline:
                        raise _with_retryable(
                            AdapterTimeout(
                                f"Antigravity Q1 conversation timed out after {ctx.timeout_sec:.1f}s"
                            ),
                            False,
                        )
                    info = await self._call_rpc(
                        client,
                        cfg,
                        "GetConversation",
                        {"conversationId": conv_id},
                        extra_secrets=[conv_id],
                    )
                    state = info.get("state") or {}
                    run_state = state.get("runState")
                    if run_state == "RUN_STATE_IDLE":
                        if not use_existing:
                            break
                        probe_ext = extract_model_reply_after(cfg.brain_dir, conv_id, baseline=baseline)
                        if probe_ext.reply:
                            break
                        if idle_grace_deadline is None:
                            idle_grace_deadline = min(deadline, time.monotonic() + self.transcript_wait_sec)
                        if time.monotonic() >= idle_grace_deadline:
                            break
                    else:
                        idle_grace_deadline = None

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _with_retryable(
                            AdapterTimeout(
                                f"Antigravity Q1 conversation timed out after {ctx.timeout_sec:.1f}s"
                            ),
                            False,
                        )
                    await asyncio.sleep(min(self.poll_interval_sec, remaining))

            # Wait briefly for transcript flush on disk.
            extraction = TranscriptExtraction()
            wait_deadline = time.monotonic() + self.transcript_wait_sec
            while time.monotonic() <= wait_deadline:
                extraction = extract_model_reply_after(cfg.brain_dir, conv_id, baseline=baseline)
                if extraction.reply:
                    break
                await asyncio.sleep(min(0.2, self.poll_interval_sec))

            if not extraction.reply:
                raise _with_retryable(
                    AdapterProtocolError(
                        "Antigravity Q1 reached RUN_STATE_IDLE but no new MODEL reply was found in transcript logs"
                    ),
                    False,
                )

            parsed = parse_structured_reply(
                extraction.reply,
                agent=ctx.agent,
                messages=ctx.messages,
                room_type=str(ctx.room.get("room_type") or "task"),
                current_stage=cur_stage,
                auto_parallel_enabled=bool(getattr(ctx, "auto_parallel_enabled", False)),
                collab_mode=str(getattr(ctx, "collab_mode", "sync") or "sync"),
                collab_state=getattr(ctx, "collab_state", None),
            )
            if not parsed.content.strip():
                raise _with_retryable(
                    AdapterProtocolError("Antigravity Q1 returned empty message content"),
                    False,
                )

            # Best-effort cleanup of replaced old persistent session after new one succeeds.
            if old_session_to_cleanup and old_session_to_cleanup != conv_id:
                await self._cleanup_conversation(cfg, old_session_to_cleanup, delete=False, timeout_sec=5.0)

            # Legacy stateless mode keeps per-turn auto-archive; persistent mode leaves it open
            # across COMPLETED/PAUSED_* until close_session() is called on room DELETE.
            if not persistent and cfg.auto_archive:
                await self._cleanup_conversation(cfg, conv_id, delete=False)

            result_meta: dict[str, Any] | None = None
            if persistent:
                result_meta = {
                    "mode": "persistent",
                    "stage": cur_stage,
                    "model": cfg.model,
                    "resolved_model": extraction.resolved_model,
                    "archived": False,
                    "invalidated": False,
                    "created_at": (
                        str(raw_meta["created_at"])
                        if use_existing and isinstance(raw_meta.get("created_at"), str) and raw_meta.get("created_at")
                        else _now_iso()
                    ),
                }

            note_parts = [
                f"gen={self._generation}",
                f"control_parsed={parsed.control_parsed}",
                f"ctx={prompt_res.context_mode}",
            ]
            if extraction.resolved_model:
                note_parts.append(f"host_model={extraction.resolved_model}")
            if session_restarted:
                note_parts.append("session_restarted=True")
            if parsed.downgrade_reason:
                note_parts.append(parsed.downgrade_reason)

            result_kwargs: dict[str, Any] = {
                "kind": parsed.kind,
                "content": parsed.content,
                "mentions": parsed.mentions,
                "reply_to": parsed.reply_to,
                "refs": parsed.refs,
                "session_id": conv_id,
                "runtime_backend": f"antigravity_q1:{cfg.model}",
                "backend_note": "; ".join(note_parts),
                "needs_owner_input": parsed.needs_owner_input,
                "owner_question": parsed.owner_question,
                "session_meta": result_meta,
                "session_restarted": session_restarted,
                "prompt_chars": prompt_res.prompt_chars,
                "context_mode": prompt_res.context_mode,
                "window_size": prompt_res.window_size,
                "cache_latest_seq": prompt_res.cache_latest_seq,
                "resolved_model": extraction.resolved_model,
            }
            if "parallel_spec" in getattr(DispatchResult, "__dataclass_fields__", {}):
                result_kwargs["parallel_spec"] = parsed.parallel_spec
            return DispatchResult(**result_kwargs)
        except Exception:
            # Cleanup any newly created conversation that failed before returning a valid reply
            # (never archives an existing healthy room session on transient failure/cancel!).
            if is_newly_created and conv_id:
                await self._cleanup_conversation(cfg, conv_id, delete=False, timeout_sec=5.0)
            raise
        finally:
            self._active_conversations.pop(ctx.dispatch_id, None)
            self._active_procs.pop(ctx.dispatch_id, None)
            self._cancelled.discard(ctx.dispatch_id)
