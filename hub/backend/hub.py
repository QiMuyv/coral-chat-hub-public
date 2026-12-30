"""Coral Chat Hub Phase 1 service: SQLite WAL state machine + outbox dispatcher.

All state transitions are serialized by a single SQLite connection/RLock and
BEGIN IMMEDIATE transactions. Adapter execution is outbox-based: the turn is
claimed and a pending dispatch is committed before any external process runs;
results are committed only after re-validating the room snapshot, so stale
responses after a pause/stop/owner interjection are discarded as aborted.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import re
import shutil
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .adapters import (
    AdapterError,
    AdapterProtocolError,
    AdapterTimeout,
    AdapterUnavailable,
    BaseAdapter,
    DispatchContext,
    DispatchResult,
    HeadlessCliAdapter,
    ManualAdapter,
    MockAdapter,
)
from .config import Settings
from .context_cache import CacheSyncResult, ContextCache
from .database import Database
from .events import EventBus
from .protocol_gate import (
    ProtocolGateResult,
    check_closing_stale_gate,
    intersect_manifest_with_write_scope,
    resolve_agent_ownership_paths,
    validate_ownership_manifest,
    validate_room_workspace,
)
from .reports import build_report, render_summary_markdown
from .security import TokenService
from .turns import (
    DEFAULT_AGENT_SENDERS,
    FORMAL_AGENT_KINDS,
    OWNER_POSTABLE_PAUSED_STATUSES,
    PAUSED_STATUSES,
    VALID_PERMISSION_MODES,
    count_formal_turns,
    count_formal_turns_db,
    normalize_permission_mode,
)
from .util import atomic_write_text, dumps, loads, now_iso, redact

_HUB_DIR = Path(__file__).resolve().parents[1]
if str(_HUB_DIR) not in sys.path:
    sys.path.insert(0, str(_HUB_DIR))
from xiaoqi_adapter import AntigravityQ1Adapter, load_q1_config, save_q1_bridge  # noqa: E402

AGENTS = DEFAULT_AGENT_SENDERS
ALL_AGENTS = ("owner", *DEFAULT_AGENT_SENDERS, "system")
AGENT_DISPLAY_NAMES = {"xiaoqi": "小七", "xiaoyu": "小雨"}
AGENT_KINDS = set(FORMAL_AGENT_KINDS)
OWNER_KINDS = {"chat", "owner_cmd"}
ALL_KINDS = set(FORMAL_AGENT_KINDS) | {"owner_cmd", "system", "report"}
INTERRUPTED_STATUSES = set(PAUSED_STATUSES)
ROOM_ID_RE = re.compile(r"^R-\d{8}-\d+$")
ARCHIVE_ID_RE = re.compile(r"^R-\d{8}-\d+_\d{8}-\d{6}(?:-\d+)?$")
DELETED_WORKSPACES_SUBDIR = "deleted_workspaces"
ARCHIVE_META_FILENAME = "_archive_meta.json"
BARRIER_ID_RE = re.compile(r"^B-[A-Za-z0-9_-]{1,32}$")
PARALLEL_CONSUMED_HISTORY_LIMIT = 50
DEFAULT_MESSAGE_WINDOW = 30
MESSAGE_PAGE_MAX_LIMIT = 500
FAILURE_REPORT_COOLDOWN_SEC = 30.0
MAX_CONSECUTIVE_FAILED_DISPATCHES = 10
_ENDPOINT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:localhost|(?:[a-z0-9-]+\.)+[a-z]{2,}|\[::1\]|\d{1,3}(?:\.\d{1,3}){3}):\d{2,5}\b"
)
_PORT_WORD_RE = re.compile(r"(?i)\bport\s*[:=]?\s*\d{2,5}\b|端口\s*[:=]?\s*\d{2,5}")
_BARE_PORT_RE = re.compile(r"(?<![A-Za-z0-9]):\d{4,5}\b")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(csrf(?:_token)?|session(?:_id|Id)?|authorization|bearer|api[_-]?key|token|ls_address)\b(\s*[:=]\s*)(['\"]?)([^\s,;'\")]+)"
)
_SESSION_ID_RE = re.compile(r"(?i)\b(?:fake-)?(?:conv|sess|session)[-_][A-Za-z0-9_-]{4,}\b")


class HubError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = int(status_code)
        self.detail = str(detail)


def other_agent(agent: str) -> str:
    return "xiaoqi" if agent == "xiaoyu" else "xiaoyu"


def _row_dict(row) -> dict | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


_COLLAB_PUBLIC_KEYS = (
    "window_seq", "window_id", "barrier_id", "integrator", "required_agents",
    "arrived", "closer", "awaiting_closer", "opened_at", "closed_at", "last_gate_result",
)


def parse_collab_fields(row: dict | Any) -> tuple[str, dict[str, Any]]:
    """Fail-closed parse of collab mode/state; chat rooms are always sync."""
    row_dict = dict(row)
    room_type = row_dict.get("room_type") or "task"
    raw_mode = row_dict.get("collab_mode")
    mode = raw_mode if raw_mode in ("sync", "async_window") else "sync"
    if room_type != "task":
        mode = "sync"
    raw_state = row_dict.get("collab_state_json")
    try:
        state = loads(raw_state, {}) if isinstance(raw_state, str) else {}
    except Exception:
        state = {}
    if not isinstance(state, dict):
        state = {}
    return mode, state


def collab_public_state(state: dict[str, Any]) -> dict[str, Any]:
    """Whitelisted, sanitized public view of collab_state_json (no internal/session data)."""
    required_raw = state.get("required_agents")
    required = [a for a in required_raw if a in AGENTS] if isinstance(required_raw, list) else []
    arrived_raw = state.get("arrived")
    arrived: dict[str, Any] = {}
    if isinstance(arrived_raw, dict):
        for ag, info in arrived_raw.items():
            if ag in AGENTS and isinstance(info, dict):
                arrived[ag] = {
                    "seq": int(info.get("seq") or 0),
                    "ts": info.get("ts"),
                    "turn_no": int(info.get("turn_no") or 0),
                }
    gate_raw = state.get("last_gate_result")
    gate_public = None
    if isinstance(gate_raw, dict):
        gate_public = {
            "ok": bool(gate_raw.get("ok")),
            "has_protocol_files": bool(gate_raw.get("has_protocol_files")),
            "error_codes": list(gate_raw.get("error_codes") or []),
            "stale_hids": list(gate_raw.get("stale_hids") or []),
            "checked_at": gate_raw.get("checked_at") or "",
        }
    pending_raw = state.get("pending_parallel")
    pending_public = None
    if isinstance(pending_raw, dict):
        ready_id = pending_raw.get("ready_msg_id")
        sender = pending_raw.get("sender")
        spec_raw = pending_raw.get("spec")
        spec = spec_raw if isinstance(spec_raw, dict) else {}
        req_raw = spec.get("required_agents")
        req = sorted({a for a in req_raw if a in AGENTS}) if isinstance(req_raw, list) else []
        integrator = spec.get("integrator")
        barrier_id = spec.get("barrier_id")
        try:
            p_seq = int(pending_raw.get("seq") or 0)
            p_stage = int(pending_raw.get("stage") or 0)
        except (TypeError, ValueError):
            p_seq, p_stage = 0, 0
        if (
            isinstance(ready_id, str)
            and ready_id
            and sender in AGENTS
            and req
            and integrator in AGENTS
        ):
            pending_public = {
                "ready_msg_id": ready_id,
                "sender": sender,
                "seq": p_seq,
                "stage": p_stage,
                "required_agents": req,
                "integrator": integrator,
                "barrier_id": barrier_id if isinstance(barrier_id, str) and BARRIER_ID_RE.fullmatch(barrier_id) else None,
            }
    return {
        "window_seq": int(state.get("window_seq") or 0),
        "window_id": state.get("window_id") if isinstance(state.get("window_id"), str) else None,
        "barrier_id": state.get("barrier_id") if isinstance(state.get("barrier_id"), str) else None,
        "integrator": state.get("integrator") if state.get("integrator") in AGENTS else None,
        "required_agents": sorted(set(required)),
        "arrived": arrived,
        "closer": state.get("closer") if state.get("closer") in AGENTS else None,
        "awaiting_closer": bool(state.get("awaiting_closer") is True),
        "opened_at": state.get("opened_at"),
        "closed_at": state.get("closed_at"),
        "last_gate_result": gate_public,
        "pending_parallel": pending_public,
    }


def room_public(
    row: dict | Any,
    *,
    turn_count_override: int | None = None,
    stages: list[dict] | None = None,
) -> dict:
    row = dict(row)
    room_type = row.get("room_type") or "task"
    burst_remaining = int(row.get("burst_remaining") or 0)
    active_speaker = row["active_speaker"]
    next_speaker = row["next_speaker"]
    turn_count = int(turn_count_override) if turn_count_override is not None else int(row["turn_count"])
    permission_mode = normalize_permission_mode(row.get("permission_mode"), default="read_only")
    current_stage = int(row.get("current_stage") or 1)
    stage_start_seq = int(row.get("stage_start_seq") or 0)
    stage_start_turn = int(row.get("stage_start_turn") or 0)
    collab_mode, collab_raw = parse_collab_fields(row)
    if collab_mode == "async_window":
        raw_speakers = collab_raw.get("active_speakers")
        active_speakers = sorted({a for a in raw_speakers if a in AGENTS}) if isinstance(raw_speakers, list) else []
        active_speaker = None
    else:
        active_speakers = [active_speaker] if active_speaker in AGENTS else []
    auto_parallel_enabled = bool(
        room_type == "task" and int(row.get("auto_parallel_enabled") or 0)
    )
    return {
        "id": row["id"],
        "title": row["title"],
        "room_type": room_type,
        "status": row["status"],
        "task_mode": row["task_mode"],
        "permission_mode": permission_mode,
        "turn_timeout_sec": int(row["turn_timeout_sec"]),
        "max_turns": int(row["max_turns"]),
        "turn_count": turn_count,
        "burst_limit": int(row.get("burst_limit") or 2),
        "burst_remaining": burst_remaining,
        "waiting_for_owner": bool(
            row["status"] == "PAUSED_NEEDS_OWNER_INPUT"
            or (
                room_type == "chat"
                and row["status"] == "RUNNING"
                and not active_speakers
                and next_speaker is None
                and burst_remaining == 0
            )
        ),
        "stop_criteria": row["stop_criteria"],
        "starter": row["starter"],
        "active_speaker": active_speaker,
        "active_speakers": active_speakers,
        "collab_mode": collab_mode,
        "collab_state": collab_public_state(collab_raw),
        "auto_parallel_enabled": auto_parallel_enabled,
        "next_speaker": next_speaker,
        "last_agent_sender": row["last_agent_sender"],
        "expected_seq": int(row["expected_seq"]),
        "write_scope": loads(row["write_scope_json"], []),
        "adapter_xiaoqi": row["adapter_xiaoqi"],
        "adapter_xiaoyu": row["adapter_xiaoyu"],
        "summary_path": row["summary_path"],
        "last_reason": row.get("last_reason"),
        "current_stage": current_stage,
        "stage_start_seq": stage_start_seq,
        "stage_start_turn": stage_start_turn,
        "stage_turn_count": max(0, turn_count - stage_start_turn),
        "paused_at_seq": row.get("paused_at_seq"),
        "last_consumed_owner_seq": int(row.get("last_consumed_owner_seq") or 0),
        "owner_question": row.get("owner_question"),
        "owner_input_asker": row.get("owner_input_asker"),
        "stages": list(stages) if stages is not None else [],
        "version": int(row["version"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def message_public(row: dict | Any) -> dict:
    row = dict(row)
    return {
        "room_id": row["room_id"],
        "seq": int(row["seq"]),
        "msg_id": row["msg_id"],
        "sender": row["sender"],
        "mentions": loads(row["mentions_json"], []),
        "kind": row["kind"],
        "reply_to": row["reply_to"],
        "turn_no": int(row["turn_no"]),
        "stage": int(row.get("stage") or 1),
        "content": row["content"],
        "refs": loads(row["refs_json"], []),
        "created_at": row["created_at"],
    }


class HubService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        tokens: TokenService,
        events: EventBus,
        adapter_overrides: dict[tuple[str, str], BaseAdapter] | None = None,
    ):
        self.settings = settings
        self.db = db
        self.tokens = tokens
        self.events = events
        self.log = logging.getLogger("coral_hub")
        self.q1_bridge_file = settings.data_dir / "q1_bridge.local.json"
        self.context_cache = ContextCache(settings.context_cache_dir or (settings.data_dir / "context_cache"))
        self._extra_secrets: set[str] = set()
        self._adapters: dict[tuple[str, str], BaseAdapter] = {
            ("xiaoqi", "mock"): MockAdapter(),
            ("xiaoyu", "mock"): MockAdapter(),
            ("xiaoqi", "manual"): ManualAdapter(),
            ("xiaoyu", "manual"): ManualAdapter(),
            ("xiaoqi", "antigravity_q1"): AntigravityQ1Adapter(bridge_file=self.q1_bridge_file),
            ("xiaoyu", "headless"): HeadlessCliAdapter(
                api_key=settings.api_key,
                dsh_home=settings.dsh_home,
                rooms_dir=settings.rooms_dir,
                command=settings.dsh_cli_command,
                available_models=list(getattr(settings, "dsh_available_models", None) or ["deepseek-flash"]),
            ),
        }
        if adapter_overrides:
            self._adapters.update(adapter_overrides)
        try:
            existing_csrf = load_q1_config(bridge_file=self.q1_bridge_file).csrf_token
            if existing_csrf:
                self._extra_secrets.add(existing_csrf)
        except Exception:
            pass
        self._active_slots: dict[str, dict[str, tuple[str, asyncio.Task]]] = {}
        self._dispatch_adapters: dict[str, BaseAdapter] = {}
        self._deleting_rooms: set[str] = set()
        self._failure_reports: dict[str, tuple[str, float]] = {}
        self._stopping = False

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------
    def _room_row(self, conn, room_id: str) -> dict:
        row = conn.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
        if row is None:
            raise HubError(404, f"room not found: {room_id}")
        return _row_dict(row)

    def _audit(self, conn, room_id: str | None, actor: str, event_type: str, payload: dict | None = None) -> None:
        conn.execute(
            "INSERT INTO audit_events(room_id, actor, event_type, payload_json, created_at) VALUES(?,?,?,?,?)",
            (room_id, actor, event_type, dumps(payload or {}), now_iso()),
        )

    def _messages_rows(self, conn, room_id: str, after_seq: int = 0, limit: int | None = None) -> list[dict]:
        sql = "SELECT * FROM messages WHERE room_id=? AND seq>? ORDER BY seq ASC"
        params: list[Any] = [room_id, int(after_seq)]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [_row_dict(r) for r in conn.execute(sql, params).fetchall()]

    def _latest_report(self, conn, room_id: str) -> dict | None:
        row = conn.execute("SELECT report_json FROM reports WHERE room_id=? ORDER BY id DESC LIMIT 1", (room_id,)).fetchone()
        if row is None:
            return None
        return loads(row["report_json"], None)

    def _stages_rows(self, conn, room_id: str) -> list[dict]:
        rows = conn.execute(
            "SELECT * FROM room_stages WHERE room_id=? ORDER BY stage ASC",
            (room_id,),
        ).fetchall()
        return [
            {
                "room_id": r["room_id"],
                "stage": int(r["stage"]),
                "stop_criteria": r["stop_criteria"],
                "start_seq": int(r["start_seq"]),
                "start_turn": int(r["start_turn"]),
                "ready_msg_id": r["ready_msg_id"],
                "approved_msg_id": r["approved_msg_id"],
                "completed_at": r["completed_at"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def _room_public_with_conn(self, conn, row: dict) -> dict:
        """Build public Room object with SSOT turn_count and stage archive list."""
        ssot_turns = count_formal_turns_db(conn, row["id"])
        stages = self._stages_rows(conn, row["id"])
        return room_public(row, turn_count_override=ssot_turns, stages=stages)

    # ------------------------------------------------------------------
    # T-20261226-10: persistent session bindings + derived context cache
    # ------------------------------------------------------------------
    @staticmethod
    def _safe_adapter_state(raw: Any) -> dict[str, Any]:
        state = raw if isinstance(raw, dict) else loads(raw, {}) if isinstance(raw, str) else {}
        return state if isinstance(state, dict) else {}

    def _resolve_agent_session_binding(self, room_row: dict, agent: str) -> dict[str, Any]:
        """Resolve the Hub-side persistent binding for one agent.

        Room-scoped lifecycle: a binding stays valid across stages and after room
        COMPLETED/PAUSED states until the room is deleted. Logical invalidation
        (invalidated/archived metadata), legacy stateless state, or missing/invalid
        last_delivered_seq all force trigger_session_id=None and bootstrap_indexed.
        """
        state = self._safe_adapter_state(room_row.get("adapter_state_json"))
        raw_sid = state.get(agent)
        stored_sid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None
        meta_all = state.get("session_meta")
        meta_raw = meta_all.get(agent) if isinstance(meta_all, dict) else None
        meta = dict(meta_raw) if isinstance(meta_raw, dict) else {}
        last_all = state.get("last_delivered_seq")
        raw_last = last_all.get(agent) if isinstance(last_all, dict) else None
        last_valid = isinstance(raw_last, int) and not isinstance(raw_last, bool) and raw_last >= 0
        valid = bool(
            stored_sid
            and meta.get("mode") == "persistent"
            and meta.get("invalidated") is not True
            and meta.get("archived") is not True
            and last_valid
        )
        if valid:
            return {
                "valid": True,
                "stored_session_id": stored_sid,
                "trigger_session_id": stored_sid,
                "has_active_session": True,
                "last_delivered_seq": int(raw_last),
                "session_meta": meta,
            }
        return {
            "valid": False,
            "stored_session_id": stored_sid,
            "trigger_session_id": None,
            "has_active_session": False,
            "last_delivered_seq": None,
            "session_meta": meta,
        }

    @staticmethod
    def _collect_state_session_ids(state: Any) -> list[str]:
        """Collect only real session-id locations from adapter_state_json (for redaction)."""
        ids: list[str] = []
        if not isinstance(state, dict):
            return ids
        for agent in AGENTS:
            raw = state.get(agent)
            if isinstance(raw, str) and raw.strip():
                ids.append(raw.strip())
        meta_all = state.get("session_meta")
        if isinstance(meta_all, dict):
            for meta in meta_all.values():
                if not isinstance(meta, dict):
                    continue
                for key in ("session_id", "previous_session_id", "previous_conv_id", "previous_dsh_sid"):
                    val = meta.get(key)
                    if isinstance(val, str) and val.strip():
                        ids.append(val.strip())
        for key in ("previous_session_id", "previous_conv_id", "previous_dsh_sid"):
            val = state.get(key)
            if isinstance(val, str) and val.strip():
                ids.append(val.strip())
        # Preserve order while removing duplicates.
        seen: set[str] = set()
        out: list[str] = []
        for sid in ids:
            if sid not in seen:
                seen.add(sid)
                out.append(sid)
        return out

    def _merge_state_after_result(
        self,
        old_state: Any,
        agent: str,
        result: DispatchResult,
        *,
        current_stage: int,
        committed_seq: int,
        now: str,
        cursor_seq: int | None = None,
    ) -> tuple[dict[str, Any], bool, bool]:
        """Merge persistent result metadata into state; return (new_state, adopted, restarted)."""
        state = dict(self._safe_adapter_state(old_state))
        raw_old_sid = state.get(agent)
        old_sid = raw_old_sid.strip() if isinstance(raw_old_sid, str) and raw_old_sid.strip() else None
        raw_new_sid = getattr(result, "session_id", None)
        new_sid = raw_new_sid.strip() if isinstance(raw_new_sid, str) and raw_new_sid.strip() else None
        if not new_sid:
            return state, False, False
        result_meta = getattr(result, "session_meta", None)
        meta_all_old = state.get("session_meta")
        meta_all = dict(meta_all_old) if isinstance(meta_all_old, dict) else {}
        old_meta_raw = meta_all.get(agent)
        old_meta = dict(old_meta_raw) if isinstance(old_meta_raw, dict) else {}
        if not isinstance(result_meta, dict):
            # Stateless / emergency-disabled adapter: it owns any temporary session
            # cleanup itself (e.g. Q1 auto_archive); do not adopt its ephemeral
            # session id into persistent state or Hub will close it a second time.
            return state, False, False
        new_meta = dict(old_meta)
        new_meta.update({k: v for k, v in result_meta.items() if isinstance(k, str)})
        new_meta["mode"] = "persistent"
        # Informational: latest stage served by this persistent session. A stage
        # change must never be treated as a session restart/invalidation.
        new_meta["stage"] = int(current_stage)
        new_meta["invalidated"] = False
        new_meta["archived"] = False
        if old_sid != new_sid or not new_meta.get("created_at"):
            new_meta["created_at"] = now
        meta_all[agent] = new_meta
        state["session_meta"] = meta_all
        state[agent] = new_sid
        last_all_old = state.get("last_delivered_seq")
        last_all = dict(last_all_old) if isinstance(last_all_old, dict) else {}
        last_all[agent] = int(cursor_seq) if cursor_seq is not None else int(committed_seq)
        state["last_delivered_seq"] = last_all
        effective_restarted = bool(
            getattr(result, "session_restarted", False)
            or (old_sid is not None and old_sid != new_sid)
            or (old_meta.get("mode") is not None and old_meta.get("mode") != "persistent")
            or old_meta.get("archived") is True
            or old_meta.get("invalidated") is True
        )
        return state, True, effective_restarted

    def _cache_mirror_dir(self, room_id: str) -> Path | None:
        if not getattr(self.settings, "context_cache_mirror_in_workspace", False):
            return None
        return self.settings.rooms_dir / room_id / "workspace" / ".coral_cache"

    def _refresh_room_cache(self, room_id: str, *, messages: list[dict] | None = None) -> CacheSyncResult | None:
        """Fail-open cache refresh: never raises into chat state transitions."""
        if not isinstance(room_id, str) or not ROOM_ID_RE.fullmatch(room_id):
            return None
        try:
            if messages is None:
                with self.db.read() as conn:
                    messages = [message_public(m) for m in self._messages_rows(conn, room_id)]
            mirror_dir = self._cache_mirror_dir(room_id)
            res = self.context_cache.sync(room_id, messages, mirror_dir=mirror_dir)
            if not res.ok:
                self.log.warning("context cache sync skipped for room %s: %s", room_id, self._redact_secrets(res.error, 300))
                return res
            if mirror_dir is not None and not res.mirror_ok:
                err = self._redact_secrets(str(getattr(self.context_cache, "_mirror_error", "") or ""), 300)
                self.log.warning("context cache mirror sync skipped for room %s: %s", room_id, err)
            return res
        except Exception as exc:
            self.log.warning("context cache sync failed for room %s: %s", room_id, self._redact_secrets(exc, 300))
            return None

    def _delete_room_cache(self, room_id: str) -> bool:
        mirror_dir = self.settings.rooms_dir / room_id / "workspace" / ".coral_cache"
        try:
            return bool(self.context_cache.delete(room_id, mirror_dir=mirror_dir))
        except Exception:
            self.log.warning("context cache cleanup skipped for room %s", room_id)
            return False

    async def _close_sessions_for_room(
        self,
        room_id: str,
        *,
        reason: str,
        persist: bool = True,
        mark_invalidated: bool = False,
    ) -> dict[str, bool]:
        """Best-effort, bounded session cleanup (never raises into room lifecycle)."""
        results: dict[str, bool] = {agent: False for agent in AGENTS}
        try:
            with self.db.read() as conn:
                row = self._room_row(conn, room_id)
                state = self._safe_adapter_state(row.get("adapter_state_json"))
        except Exception:
            return results
        targets: list[tuple[str, str, BaseAdapter]] = []
        for agent in AGENTS:
            raw_sid = state.get(agent)
            sid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None
            if not sid:
                continue
            meta_all = state.get("session_meta")
            meta = meta_all.get(agent) if isinstance(meta_all, dict) and isinstance(meta_all.get(agent), dict) else {}
            if meta.get("archived") is True or meta.get("invalidated") is True:
                continue
            adapter_name = self._adapter_name(row, agent)
            if adapter_name in ("manual", "mock"):
                continue
            try:
                adapter = self._resolve_adapter(agent, adapter_name)
            except Exception:
                continue
            if getattr(adapter, "name", "") == "manual" or type(adapter).__name__ == "ManualAdapter":
                continue
            targets.append((agent, sid, adapter))

        async def _close_one(agent: str, sid: str, adapter: BaseAdapter) -> tuple[str, bool]:
            try:
                ok = await asyncio.wait_for(adapter.close_session(sid, reason=reason), timeout=5.0)
                return agent, bool(ok)
            except Exception:
                return agent, False

        if targets:
            try:
                done = await asyncio.gather(*[_close_one(a, s, ad) for a, s, ad in targets], return_exceptions=True)
                for item in done:
                    if isinstance(item, tuple) and len(item) == 2 and item[0] in results:
                        results[item[0]] = bool(item[1])
            except Exception:
                pass

        if persist:
            try:
                with self.db.transaction() as conn:
                    try:
                        fresh = self._room_row(conn, room_id)
                    except HubError:
                        return results
                    fresh_state = self._safe_adapter_state(fresh.get("adapter_state_json"))
                    meta_all_old = fresh_state.get("session_meta")
                    meta_all = dict(meta_all_old) if isinstance(meta_all_old, dict) else {}
                    changed = False
                    for agent in AGENTS:
                        raw_sid = fresh_state.get(agent)
                        if not isinstance(raw_sid, str) or not raw_sid.strip():
                            continue
                        old_meta_raw = meta_all.get(agent)
                        meta = dict(old_meta_raw) if isinstance(old_meta_raw, dict) else {}
                        before = (meta.get("invalidated"), meta.get("archived"))
                        if mark_invalidated:
                            meta["invalidated"] = True
                        if results.get(agent):
                            meta["archived"] = True
                        if meta and (before != (meta.get("invalidated"), meta.get("archived")) or old_meta_raw is None):
                            meta_all[agent] = meta
                            changed = True
                    if changed:
                        fresh_state["session_meta"] = meta_all
                        conn.execute(
                            "UPDATE rooms SET adapter_state_json=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                            (dumps(fresh_state), now_iso(), room_id, fresh["version"]),
                        )
                    for agent, ok in results.items():
                        if ok:
                            self._audit(conn, room_id, "system", "session_closed", {
                                "agent": agent, "reason": reason,
                            })
            except Exception:
                self.log.warning("session close metadata update skipped for room %s", room_id)
        return results

    # ------------------------------------------------------------------
    # T-20261227-11: dual-slot collaboration helpers
    # ------------------------------------------------------------------
    def _slot_entries(self, room_id: str) -> list[tuple[str, str, asyncio.Task]]:
        return [
            (agent, did, task)
            for agent, (did, task) in list(self._active_slots.get(room_id, {}).items())
        ]

    def _room_has_inflight_slot(self, room_id: str) -> bool:
        return any(not task.done() for _a, _d, task in self._slot_entries(room_id))

    def _slot_put(self, room_id: str, agent: str, dispatch_id: str, task: asyncio.Task) -> None:
        self._active_slots.setdefault(room_id, {})[agent] = (dispatch_id, task)

    def _slot_drop(self, room_id: str, dispatch_id: str) -> None:
        slots = self._active_slots.get(room_id)
        if not slots:
            return
        for agent, (did, _task) in list(slots.items()):
            if did == dispatch_id:
                slots.pop(agent, None)
        if not slots:
            self._active_slots.pop(room_id, None)

    @staticmethod
    def _gate_dict(gate: ProtocolGateResult) -> dict[str, Any]:
        try:
            return gate.to_dict()
        except Exception:
            return {
                "ok": bool(getattr(gate, "ok", False)),
                "has_protocol_files": bool(getattr(gate, "has_protocol_files", False)),
                "error_codes": list(getattr(gate, "error_codes", []) or []),
                "errors": list(getattr(gate, "errors", []) or []),
                "stale_hids": list(getattr(gate, "stale_hids", []) or []),
                "checked_files": int(getattr(gate, "checked_files", 0) or 0),
                "checked_at": str(getattr(gate, "checked_at", "") or ""),
            }

    @classmethod
    def _merge_gate_into_state(cls, state: dict[str, Any], gate: ProtocolGateResult) -> dict[str, Any]:
        merged = dict(state)
        gd = cls._gate_dict(gate)
        merged["last_gate_result"] = {
            "ok": bool(gd.get("ok")),
            "has_protocol_files": bool(gd.get("has_protocol_files")),
            "error_codes": list(gd.get("error_codes") or []),
            "stale_hids": list(gd.get("stale_hids") or []),
            "checked_at": str(gd.get("checked_at") or ""),
        }
        return merged

    def _gate_block_detail(self, gate: ProtocolGateResult) -> str:
        gd = self._gate_dict(gate)
        codes = ",".join(str(c) for c in gd.get("error_codes") or []) or "GATE_BLOCKED"
        stale = ",".join(str(h) for h in gd.get("stale_hids") or []) or "none"
        first_error = ""
        errs = gd.get("errors") or []
        if errs:
            first_error = self._sanitize_failure_text(errs[0])[:240]
        return f"protocol gate blocked approved_done: {codes}; stale_hids={stale}" + (
            f"; {first_error}" if first_error else ""
        )

    def _record_blocked_gate_audit(self, room_id: str, actor: str, gate: ProtocolGateResult) -> None:
        """Persist blocked-gate audit + last_gate_result outside rollback-able transactions."""
        try:
            with self.db.transaction() as conn:
                row = self._room_row(conn, room_id)
                mode, state = parse_collab_fields(row)
                state = self._merge_gate_into_state(state, gate)
                conn.execute(
                    "UPDATE rooms SET collab_state_json=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                    (dumps(state), now_iso(), room_id, row["version"]),
                )
                gd = self._gate_dict(gate)
                self._audit(conn, room_id, actor, "protocol_gate_blocked", {
                    "actor": actor,
                    "error_codes": list(gd.get("error_codes") or []),
                    "stale_hids": list(gd.get("stale_hids") or []),
                    "ok": bool(gd.get("ok")),
                    "checked_files": int(gd.get("checked_files") or 0),
                })
        except Exception:
            self.log.warning("failed to persist protocol_gate_blocked audit for room %s", room_id)

    @staticmethod
    def _dry_slot_state(state: dict[str, Any], active_speakers: list[str] | None) -> None:
        state["active_speakers"] = sorted({a for a in (active_speakers or []) if a in AGENTS})

    @staticmethod
    def _pick_barrier_closer(arrived: dict[str, Any], required: list[str], integrator: Any) -> str:
        valid_required = [a for a in required if a in AGENTS]
        if valid_required:
            seq_by_agent: dict[str, int] = {}
            for a in valid_required:
                info = arrived.get(a)
                if isinstance(info, dict) and isinstance(info.get("seq"), int) and not isinstance(info.get("seq"), bool):
                    seq_by_agent[a] = int(info["seq"])
            # Tie OR any missing/malformed seq -> predetermined integrator (never guess).
            if len(seq_by_agent) == len(valid_required):
                max_seq = max(seq_by_agent.values())
                top = sorted(a for a, s in seq_by_agent.items() if s == max_seq)
                if len(top) == 1:
                    return top[0]
        if integrator in valid_required:
            return str(integrator)
        return valid_required[0] if valid_required else "xiaoqi"

    def _async_resume_budget_blocks(self, conn, row: dict) -> bool:
        mode, state = parse_collab_fields(row)
        if mode != "async_window":
            return False
        cur_turns = count_formal_turns_db(conn, row["id"])
        remaining = int(row["max_turns"]) - cur_turns
        required = [a for a in (state.get("required_agents") or []) if a in AGENTS]
        arrived = state.get("arrived") if isinstance(state.get("arrived"), dict) else {}
        unarrived = [a for a in required if a not in arrived]
        if state.get("awaiting_closer") is True:
            needed = 1
        elif unarrived:
            needed = len(unarrived) + 1
        else:
            needed = 1
        return remaining < needed

    @staticmethod
    def _compute_pause_anchor(conn, room_row: dict, current_seq: int) -> int:
        """Pin the first pause boundary (T-20261226-09 Scheme B).

        - Preserve an existing `paused_at_seq` verbatim across consecutive
          pause / PAUSED_ERROR cycles (never move it forward, never collapse it
          down to `last_consumed_owner_seq`).
        - Otherwise pin the boundary to `current_seq` at the first pause; the
          consumed anchor stays untouched so pre-pause unconsumed owner messages
          remain inside the fallback bucket.
        """
        paused = room_row.get("paused_at_seq")
        if paused is not None:
            return int(paused)
        return int(current_seq)

    # ------------------------------------------------------------------
    # T-20261227-12: auto-parallel (SYNC <-> ASYNC loop) helpers
    # ------------------------------------------------------------------
    @classmethod
    def _auto_parallel_enabled(cls, room_row: dict) -> bool:
        return bool(
            str(room_row.get("room_type") or "task") == "task"
            and int(room_row.get("auto_parallel_enabled") or 0)
        )

    @staticmethod
    def _normalize_parallel_spec(raw_spec: Any) -> dict[str, Any]:
        spec = raw_spec if isinstance(raw_spec, dict) else {}
        raw_req = spec.get("required_agents")
        required: list[str] = []
        if isinstance(raw_req, list):
            for item in raw_req:
                if isinstance(item, str) and item.strip() in AGENTS:
                    ag = item.strip()
                    if ag not in required:
                        required.append(ag)
        if not required:
            required = list(AGENTS)
        raw_int = spec.get("integrator")
        if isinstance(raw_int, str) and raw_int.strip() in required:
            integrator = raw_int.strip()
        else:
            integrator = "xiaoqi" if "xiaoqi" in required else required[0]
        raw_bid = spec.get("barrier_id")
        barrier_id: str | None = None
        if isinstance(raw_bid, str) and BARRIER_ID_RE.fullmatch(raw_bid.strip()):
            barrier_id = raw_bid.strip()
        return {
            "required_agents": required,
            "integrator": integrator,
            "barrier_id": barrier_id,
        }

    @staticmethod
    def _parallel_ready_check(room_row: dict, cstate: dict[str, Any]) -> tuple[bool, str, str]:
        if str(room_row.get("room_type") or "task") != "task":
            return False, "CHAT_ROOM", "聊天室不支持并行启动双签"
        if not HubService._auto_parallel_enabled(room_row):
            return False, "POLICY_DISABLED", "串并自动循环（auto_parallel_enabled）尚未开启"
        mode, _state = parse_collab_fields(room_row)
        if mode != "sync":
            return False, "ASYNC_MODE", "当前已处于异步并行窗口，请先完成本波并行并回到 SYNC"
        if cstate.get("awaiting_closer") is True:
            return False, "AWAITING_CLOSER", "Barrier Closer 联合验收轮尚未完成，禁止跳过同步验收开启新并行窗口"
        return True, "", ""

    def _parallel_approval_check(
        self,
        conn,
        room_row: dict,
        cstate: dict[str, Any],
        agent: str,
        reply_to: str | None,
        cur_stage: int,
        new_turn_count: int,
        workspace_dir: Path,
    ) -> tuple[bool, str, str, dict[str, Any] | None, dict[str, Any] | None]:
        ready_ok, ready_code, ready_detail = self._parallel_ready_check(room_row, cstate)
        if not ready_ok:
            return False, ready_code, ready_detail, None, None
        if not isinstance(reply_to, str) or not reply_to.strip():
            return False, "MISSING_REPLY_TO", "approve_parallel 缺少 reply_to（需指向 ready_to_parallel 的 msg_id）", None, None
        reply_to = reply_to.strip()
        pending = cstate.get("pending_parallel")
        if not isinstance(pending, dict):
            return False, "NO_PENDING", "当前没有有效的待审批 ready_to_parallel（可能已被主人新指示或新的正式消息作废）", None, None
        ready_msg_id = str(pending.get("ready_msg_id") or "").strip()
        ready_sender = str(pending.get("sender") or "").strip()
        if not ready_msg_id or ready_msg_id != reply_to:
            return False, "PENDING_MISMATCH", "approve_parallel 的 reply_to 与当前待审批 ready_to_parallel 不一致", None, None
        try:
            pending_stage = int(pending.get("stage") or 0)
        except (TypeError, ValueError):
            pending_stage = 0
        if pending_stage != int(cur_stage):
            return False, "CROSS_STAGE", f"跨阶段审批被拒绝（ready 属于 stage {pending_stage}，当前 stage {cur_stage}）", None, None
        if ready_sender not in AGENTS or ready_sender == agent:
            return False, "SELF_OR_INVALID_APPROVAL", "approve_parallel 必须由 ready_to_parallel 发起方以外的 Agent 提交", None, None
        consumed_ids = [
            str(x) for x in (cstate.get("consumed_parallel_ready_ids") or []) if isinstance(x, str)
        ]
        if reply_to in consumed_ids:
            return False, "ALREADY_CONSUMED", "该 ready_to_parallel 已被消费，禁止重复开启并行窗口", None, None
        already = conn.execute(
            "SELECT 1 FROM messages WHERE room_id=? AND kind='approve_parallel' AND reply_to=? LIMIT 1",
            (room_row["id"], reply_to),
        ).fetchone()
        if already is not None:
            return False, "ALREADY_CONSUMED", "该 ready_to_parallel 已有对应的 approve_parallel，禁止重放", None, None
        target_row = conn.execute(
            "SELECT * FROM messages WHERE room_id=? AND msg_id=?",
            (room_row["id"], reply_to),
        ).fetchone()
        if target_row is None or target_row["kind"] != "ready_to_parallel":
            return False, "TARGET_INVALID", "reply_to 指向的消息不是本房间的 ready_to_parallel", None, None
        if target_row["sender"] != ready_sender:
            return False, "TARGET_SENDER_MISMATCH", "pending_parallel 与目标消息的发起方不一致，请重新对齐", None, None
        if int(target_row["stage"] or 1) != int(cur_stage):
            return False, "CROSS_STAGE", "跨阶段并行审批被拒绝", None, None
        target_seq = int(target_row["seq"] or 0)
        newer_rows = conn.execute(
            "SELECT seq, sender, kind FROM messages WHERE room_id=? AND seq>? ORDER BY seq ASC",
            (room_row["id"], target_seq),
        ).fetchall()
        for r in newer_rows:
            if r["sender"] == "owner":
                return False, "OWNER_INTERVENED", "主人已在 ready_to_parallel 之后发送新指示，旧并行方案自动作废，请重新串行对齐后再双签", None, None
            if r["sender"] in AGENTS and r["kind"] in FORMAL_AGENT_KINDS:
                return False, "NEWER_FORMAL_MESSAGE", "ready_to_parallel 之后已有新的正式消息，旧并行方案自动作废，请重新串行对齐", None, None
        spec = self._normalize_parallel_spec(pending.get("spec"))
        required = spec["required_agents"]
        for ag in required:
            if self._adapter_name(room_row, ag) == "manual":
                return (
                    False,
                    "MANUAL_ADAPTER",
                    f"required agent {ag} 使用 manual 适配器，无法自动派发并行窗口",
                    None,
                    None,
                )
        remaining = int(room_row["max_turns"]) - int(new_turn_count)
        if remaining < len(required) + 1:
            return (
                False,
                "BUDGET_INSUFFICIENT",
                f"剩余回合不足以开启并行窗口：审批后剩余 {remaining} 轮，至少需要 {len(required) + 1} 轮（{len(required)} 个并行槽位 + 1 轮 Closer），请主人先 +轮",
                None,
                None,
            )
        try:
            gate = validate_ownership_manifest(workspace_dir)
        except Exception:
            return False, "OWNERSHIP_MANIFEST_BLOCKED", "所有权清单校验执行失败（fail-closed）", None, None
        if not gate.ok:
            codes = ",".join(str(c) for c in (gate.error_codes or [])) or "GATE_BLOCKED"
            return (
                False,
                "OWNERSHIP_MANIFEST_BLOCKED",
                f"所有权清单校验未通过（{codes}），请先修复 ownership_manifest.json 再开启并行窗口",
                None,
                None,
            )
        return True, "", "", spec, dict(target_row)

    def _open_auto_parallel_window_locked(
        self,
        conn,
        room_row: dict,
        cstate: dict[str, Any],
        agent: str,
        approve_msg_id: str,
        approve_seq: int,
        new_turn_count: int,
        cur_stage: int,
        spec: dict[str, Any],
        ready_msg_id: str,
        now: str,
        state_for_binding: dict[str, Any],
        *,
        source: str,
    ) -> dict[str, Any]:
        room_id = room_row["id"]
        window_seq = int(cstate.get("window_seq") or 0) + 1
        window_id = f"W-{window_seq}"
        required = list(spec["required_agents"])
        integrator = spec["integrator"]
        barrier_id = spec.get("barrier_id") or f"B-{window_seq:03d}"
        consumed: list[str] = [
            str(x) for x in (cstate.get("consumed_parallel_ready_ids") or []) if isinstance(x, str)
        ]
        if ready_msg_id not in consumed:
            consumed.append(ready_msg_id)
        consumed = consumed[-PARALLEL_CONSUMED_HISTORY_LIMIT:]
        new_cstate = {
            "window_seq": window_seq,
            "window_id": window_id,
            "barrier_id": barrier_id,
            "integrator": integrator,
            "required_agents": required,
            "active_speakers": sorted(required),
            "arrived": {},
            "closer": None,
            "awaiting_closer": False,
            "opened_at": now,
            "closed_at": None,
            "last_gate_result": None,
            "pending_parallel": None,
            "consumed_parallel_ready_ids": consumed,
        }
        sys_seq = int(approve_seq) + 1
        sys_msg_id = uuid.uuid4().hex
        sys_content = (
            f"--- 双签通过，自动开启异步并行窗口 {window_id}｜Barrier {barrier_id}"
            f"（integrator={integrator}；required_agents={','.join(required)}）---"
        )
        conn.execute(
            """INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (room_id, sys_seq, sys_msg_id, "system", dumps([]), "system", None, int(new_turn_count), int(cur_stage), sys_content, dumps([]), now),
        )
        binding_row = dict(room_row)
        binding_row["adapter_state_json"] = dumps(state_for_binding)
        created: list[tuple[str, str, str, BaseAdapter]] = []
        for target in required:
            adapter_name = self._adapter_name(room_row, target)
            adapter = self._resolve_adapter(target, adapter_name)
            binding = self._resolve_agent_session_binding(binding_row, target)
            dispatch_id = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO dispatches(id,room_id,turn_no,agent,adapter,trigger_session_id,expected_seq,window_id,idempotency_key,
                   status,runtime_backend,started_at,finished_at,error,result_msg_id,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    dispatch_id, room_id, int(new_turn_count) + 1, target, adapter_name,
                    binding["trigger_session_id"], sys_seq, window_id, uuid.uuid4().hex,
                    "pending", None, None, None, None, None, now,
                ),
            )
            self._audit(conn, room_id, "system", "dispatch_created", {
                "dispatch_id": dispatch_id, "agent": target, "adapter": adapter_name,
                "turn_no": int(new_turn_count) + 1, "window_id": window_id, "auto_opened": True,
            })
            created.append((dispatch_id, target, adapter_name, adapter))
        self._audit(conn, room_id, "system", "auto_parallel_window_opened", {
            "window_id": window_id, "barrier_id": barrier_id, "integrator": integrator,
            "required_agents": required, "approve_msg_id": approve_msg_id,
            "ready_msg_id": ready_msg_id, "seq": int(approve_seq), "sys_seq": sys_seq,
            "source": source, "approver": agent,
        })
        sys_row = _row_dict(conn.execute(
            "SELECT * FROM messages WHERE room_id=? AND seq=?", (room_id, sys_seq)
        ).fetchone())
        return {
            "cstate": new_cstate,
            "sys_seq": sys_seq,
            "sys_row": sys_row,
            "created": created,
            "window_id": window_id,
            "barrier_id": barrier_id,
            "integrator": integrator,
            "required": required,
            "closer": None,
        }

    @staticmethod
    def _unconsumed_owner_anchor(conn, room_row: dict) -> tuple[int | None, int | None]:
        """Return (unconsumed_anchor, pause_boundary) for the current paused state.

        Dual buckets:
          pre-pause unconsumed:  unconsumed_anchor < seq <= pause_boundary
          added after pause:     seq > pause_boundary
        """
        paused = room_row.get("paused_at_seq")
        if paused is None:
            return None, None
        consumed = int(room_row.get("last_consumed_owner_seq") or 0)
        pause_boundary = int(paused)
        anchor = min(pause_boundary, consumed)
        has_owner = conn.execute(
            "SELECT 1 FROM messages WHERE room_id=? AND sender='owner' AND seq>? LIMIT 1",
            (room_row["id"], anchor),
        ).fetchone()
        if has_owner is None:
            return None, None
        return anchor, pause_boundary

    @staticmethod
    def _owner_spoke_since_last_agent(conn, room_id: str) -> bool:
        """Return True if an owner message was posted after the latest formal agent turn."""
        from .turns import is_formal_agent_message

        rows = conn.execute(
            "SELECT seq, sender, kind, stage FROM messages WHERE room_id=? ORDER BY seq ASC",
            (room_id,),
        ).fetchall()
        last_agent_seq = 0
        for r in rows:
            if is_formal_agent_message({"sender": r["sender"], "kind": r["kind"], "stage": r["stage"]}):
                last_agent_seq = int(r["seq"])
        if last_agent_seq <= 0:
            return False
        return any(r["sender"] == "owner" and int(r["seq"]) > last_agent_seq for r in rows)

    def _adapter_name(self, room: dict, agent: str) -> str:
        return room["adapter_xiaoqi"] if agent == "xiaoqi" else room["adapter_xiaoyu"]

    def _resolve_adapter(self, agent: str, name: str) -> BaseAdapter:
        adapter = self._adapters.get((agent, name))
        if adapter is None:
            raise HubError(500, f"adapter not registered for {agent}: {name}")
        return adapter

    # ------------------------------------------------------------------
    # Per-room agent model / reasoning-effort settings
    # ------------------------------------------------------------------
    @staticmethod
    def _agent_session_meta(room_row: dict[str, Any], agent: str) -> dict[str, Any]:
        state = HubService._safe_adapter_state(room_row.get("adapter_state_json"))
        meta_all = state.get("session_meta")
        raw = meta_all.get(agent) if isinstance(meta_all, dict) else None
        return dict(raw) if isinstance(raw, dict) else {}

    def _agent_model_capabilities(self, room_row: dict[str, Any], agent: str) -> dict[str, Any]:
        adapter_name = self._adapter_name(room_row, agent)
        meta = self._agent_session_meta(room_row, agent)
        fallback = {
            "provider": adapter_name,
            "model": "",
            "reasoning_effort": None,
            "default_model": "",
            "default_reasoning_effort": None,
            "available_models": [],
            "available_efforts": [],
            "can_switch_model": False,
            "can_switch_effort": False,
            "apply_scope": "new_session_only",
            "lock_reason": "当前适配器不支持在会话内切换模型或思考强度",
        }
        try:
            adapter = self._resolve_adapter(agent, adapter_name)
            raw = adapter.describe_model_capabilities(room=room_row, session_meta=meta)
        except Exception:
            raw = fallback
        if not isinstance(raw, dict):
            raw = fallback

        def _clean_list(value: Any) -> list[str]:
            out: list[str] = []
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        cleaned = item.strip()
                        if cleaned and len(cleaned) <= 80 and cleaned not in out:
                            out.append(cleaned)
            return out

        provider = raw.get("provider") if isinstance(raw.get("provider"), str) else adapter_name
        model = raw.get("model") if isinstance(raw.get("model"), str) else ""
        default_model = raw.get("default_model") if isinstance(raw.get("default_model"), str) else model
        effort = raw.get("reasoning_effort") if isinstance(raw.get("reasoning_effort"), str) else None
        default_effort = raw.get("default_reasoning_effort") if isinstance(raw.get("default_reasoning_effort"), str) else effort
        lock_reason = raw.get("lock_reason") if isinstance(raw.get("lock_reason"), str) else None
        return {
            "provider": provider.strip()[:80],
            "model": model.strip()[:80],
            "reasoning_effort": effort.strip()[:40] if isinstance(effort, str) and effort.strip() else None,
            "default_model": default_model.strip()[:80],
            "default_reasoning_effort": (
                default_effort.strip()[:40] if isinstance(default_effort, str) and default_effort.strip() else None
            ),
            "available_models": _clean_list(raw.get("available_models")),
            "available_efforts": _clean_list(raw.get("available_efforts")),
            "can_switch_model": raw.get("can_switch_model") is True,
            "can_switch_effort": raw.get("can_switch_effort") is True,
            "apply_scope": str(raw.get("apply_scope") or "new_session_only")[:40],
            "lock_reason": lock_reason[:240] if lock_reason else None,
        }

    @staticmethod
    def _room_default_effort(room_row: dict[str, Any], caps: dict[str, Any]) -> str | None:
        if not caps.get("can_switch_effort"):
            return None
        efforts = list(caps.get("available_efforts") or [])
        if not efforts:
            return caps.get("default_reasoning_effort")
        room_type = str(room_row.get("room_type") or "task").strip().lower()
        task_mode = str(room_row.get("task_mode") or "discuss").strip().lower()
        preferred = "low" if room_type == "chat" else ("max" if task_mode == "code" else "high")
        if preferred in efforts:
            return preferred
        fallback = caps.get("default_reasoning_effort")
        if fallback in efforts:
            return fallback
        return efforts[0]

    def _agent_model_payload_with_conn(self, conn, room_row: dict[str, Any]) -> dict[str, Any]:
        stored_rows = {
            r["agent_id"]: _row_dict(r)
            for r in conn.execute(
                "SELECT * FROM room_agent_models WHERE room_id=?", (room_row["id"],)
            ).fetchall()
        }
        agents: list[dict[str, Any]] = []
        for agent in AGENTS:
            caps = self._agent_model_capabilities(room_row, agent)
            can_model = bool(caps["can_switch_model"])
            can_effort = bool(caps["can_switch_effort"])
            models = list(caps["available_models"]) if can_model else []
            efforts = list(caps["available_efforts"]) if can_effort else []
            default_model = caps["default_model"] or caps["model"]
            if can_model and default_model and default_model not in models:
                models.append(default_model)
            default_effort = self._room_default_effort(room_row, caps) if can_effort else None
            stored = stored_rows.get(agent) or {}
            stored_model = stored.get("model") if isinstance(stored.get("model"), str) and stored.get("model").strip() else None
            stored_effort = (
                stored.get("reasoning_effort")
                if isinstance(stored.get("reasoning_effort"), str) and stored.get("reasoning_effort").strip()
                else None
            )
            model_from_room = bool(can_model and stored_model and (not models or stored_model in models))
            effort_from_room = bool(can_effort and stored_effort and stored_effort in efforts)
            if can_model:
                model = stored_model if model_from_room else default_model
            else:
                model = caps["model"] or default_model
            if can_effort:
                effort = stored_effort if effort_from_room else default_effort
            else:
                effort = None
            editable = can_model or can_effort
            agents.append({
                "agent_id": agent,
                "display_name": AGENT_DISPLAY_NAMES.get(agent, agent),
                "adapter": self._adapter_name(room_row, agent),
                "provider": caps["provider"],
                "model": model or "",
                "reasoning_effort": effort,
                "default_model": default_model or "",
                "default_reasoning_effort": default_effort,
                "available_models": models,
                "available_efforts": efforts,
                "can_switch_model": can_model,
                "can_switch_effort": can_effort,
                "editable": editable,
                "locked": not editable,
                "lock_reason": None if editable else (caps.get("lock_reason") or "当前适配器不支持在会话内切换模型或思考强度"),
                "apply_scope": caps["apply_scope"] if editable else (caps["apply_scope"] or "new_session_only"),
                "source": "room" if (model_from_room or effort_from_room) else "default",
            })
        return {"room_id": room_row["id"], "agents": agents}

    def _room_agent_model_dispatch_values(
        self, conn, room_row: dict[str, Any], agent: str
    ) -> tuple[str | None, str | None]:
        payload = self._agent_model_payload_with_conn(conn, room_row)
        entry = next((item for item in payload["agents"] if item["agent_id"] == agent), None)
        if not entry or not entry.get("editable"):
            return None, None
        model = entry.get("model") if entry.get("can_switch_model") else None
        effort = entry.get("reasoning_effort") if entry.get("can_switch_effort") else None
        return (str(model) if model else None, str(effort) if effort else None)

    def list_room_agent_models(self, role: str, room_id: str) -> dict:
        self._require_role(role)
        with self.db.read() as conn:
            row = self._room_row(conn, room_id)
            return self._agent_model_payload_with_conn(conn, row)

    async def update_room_agent_model(
        self, role: str, room_id: str, agent_id: str, payload: dict[str, Any]
    ) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can change room agent model settings")
        if agent_id not in AGENTS:
            raise HubError(404, f"agent not found in room: {agent_id}")
        if not isinstance(payload, dict):
            raise HubError(422, "payload must be an object")
        unknown = set(payload) - {"model", "reasoning_effort"}
        if unknown:
            raise HubError(422, f"unknown fields: {sorted(unknown)}")
        if not payload:
            raise HubError(422, "at least one of model or reasoning_effort is required")
        model_in = payload.get("model")
        effort_in = payload.get("reasoning_effort")
        if model_in is not None:
            if not isinstance(model_in, str) or not model_in.strip():
                raise HubError(422, "model must be a non-empty string")
            model_in = model_in.strip()
        if effort_in is not None:
            if not isinstance(effort_in, str) or not effort_in.strip():
                raise HubError(422, "reasoning_effort must be a non-empty string")
            effort_in = effort_in.strip()
        if model_in is None and effort_in is None:
            raise HubError(422, "at least one of model or reasoning_effort is required")
        with self.db.read() as conn:
            room_row = self._room_row(conn, room_id)
            current = self._agent_model_payload_with_conn(conn, room_row)
        entry = next((item for item in current["agents"] if item["agent_id"] == agent_id), None)
        if entry is None:
            raise HubError(404, f"agent not found in room: {agent_id}")
        if model_in is not None:
            if not entry["can_switch_model"]:
                raise HubError(409, entry.get("lock_reason") or "model switching is locked for this agent")
            if model_in not in entry["available_models"]:
                raise HubError(422, f"unsupported model for {agent_id}: {model_in}")
        if effort_in is not None:
            if not entry["can_switch_effort"]:
                raise HubError(409, entry.get("lock_reason") or "reasoning effort switching is locked for this agent")
            if effort_in not in entry["available_efforts"]:
                raise HubError(422, f"unsupported reasoning_effort for {agent_id}: {effort_in}")
        new_model = model_in if model_in is not None else entry["model"]
        new_effort = effort_in if effort_in is not None else entry["reasoning_effort"]
        if not new_model and entry["can_switch_model"]:
            raise HubError(422, "model is required")
        now = now_iso()
        with self.db.transaction() as conn:
            self._room_row(conn, room_id)
            old_row = conn.execute(
                "SELECT * FROM room_agent_models WHERE room_id=? AND agent_id=?",
                (room_id, agent_id),
            ).fetchone()
            old = _row_dict(old_row) if old_row else None
            conn.execute(
                """INSERT INTO room_agent_models(room_id, agent_id, model, reasoning_effort, updated_at, updated_by)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(room_id, agent_id) DO UPDATE SET
                     model=excluded.model,
                     reasoning_effort=excluded.reasoning_effort,
                     updated_at=excluded.updated_at,
                     updated_by=excluded.updated_by""",
                (room_id, agent_id, new_model, new_effort, now, role),
            )
            self._audit(conn, room_id, role, "agent_model_updated", {
                "agent_id": agent_id,
                "old_model": old.get("model") if old else entry["default_model"],
                "old_reasoning_effort": old.get("reasoning_effort") if old else entry["default_reasoning_effort"],
                "model": new_model,
                "reasoning_effort": new_effort,
                "source": "room",
                "updated_at": now,
            })
        with self.db.read() as conn:
            updated = self._agent_model_payload_with_conn(conn, self._room_row(conn, room_id))
        try:
            await self.events.broadcast(room_id, {
                "event": "agent_models_updated", "room_id": room_id, "agent_models": updated,
            })
        except Exception:
            pass
        return updated

    def _remember_secret(self, secret: Any) -> None:
        if isinstance(secret, str) and len(secret.strip()) >= 4:
            self._extra_secrets.add(secret.strip())

    def _redact_secrets(self, text: Any, limit: int = 1200) -> str:
        return redact(text, [self.settings.api_key, *sorted(self._extra_secrets)], limit)

    def _sanitize_failure_text(self, text: Any, *, session_ids: list[str] | None = None) -> str:
        """Defense-in-depth scrub for failure/report text (endpoint, csrf, session, token)."""
        safe = self._redact_secrets(text, 900)
        for secret in sorted(self._extra_secrets) + [s for s in (session_ids or []) if isinstance(s, str)]:
            if secret and len(secret) >= 4:
                safe = safe.replace(secret, "<redacted>")
        safe = _ENDPOINT_RE.sub("<redacted-endpoint>", safe)
        safe = _PORT_WORD_RE.sub("<redacted-port>", safe)
        safe = _BARE_PORT_RE.sub("<redacted-port>", safe)
        safe = _KV_SECRET_RE.sub("<redacted>", safe)
        safe = _SESSION_ID_RE.sub("<redacted-session>", safe)
        return safe

    @staticmethod
    def _failure_fingerprint(room_id: str, safe_text: str) -> str:
        normalized = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}\b|\b[0-9a-fA-F]{32}\b", "<id>", safe_text)
        normalized = re.sub(r"\s+", " ", normalized).strip().lower()
        return hashlib.sha256(f"{room_id}|{normalized}".encode("utf-8", "replace")).hexdigest()[:32]

    def _next_room_id(self, conn, now: str) -> str:
        date_part = now[:10].replace("-", "")
        prefix = f"R-{date_part}-"
        # Never reuse an id after a room is deleted: keep the high-water mark in
        # room_id_seq (and defensively reconcile with live rooms/audit traces).
        seq_row = conn.execute("SELECT next_n FROM room_id_seq WHERE prefix=?", (prefix,)).fetchone()
        next_n = int(seq_row["next_n"]) if seq_row is not None else 1
        max_existing = 0
        pattern = re.compile(r"^" + re.escape(prefix) + r"(\d+)$")
        for r in conn.execute("SELECT id FROM rooms WHERE id LIKE ?", (prefix + "%",)).fetchall():
            m = pattern.match(str(r["id"]))
            if m:
                max_existing = max(max_existing, int(m.group(1)))
        for r in conn.execute("SELECT DISTINCT room_id FROM audit_events WHERE room_id LIKE ?", (prefix + "%",)).fetchall():
            m = pattern.match(str(r["room_id"] or ""))
            if m:
                max_existing = max(max_existing, int(m.group(1)))
        next_n = max(next_n, max_existing + 1)
        conn.execute(
            "INSERT INTO room_id_seq(prefix, next_n) VALUES(?, ?) "
            "ON CONFLICT(prefix) DO UPDATE SET next_n=excluded.next_n",
            (prefix, next_n + 1),
        )
        return f"{prefix}{next_n:02d}"

    @staticmethod
    def _is_chat_room(room: dict) -> bool:
        return str(room.get("room_type") or "task") == "chat"

    @staticmethod
    def _chat_wave_start(room: dict, mentions: list[str] | None = None, explicit_starter: str | None = None, initial_mentions: list[str] | None = None) -> tuple[str, int]:
        """Return (first_speaker, burst_remaining) for a fresh chat-room wave."""
        limit = int(room.get("burst_limit") or 2)
        if explicit_starter in AGENTS:
            return explicit_starter, limit
        source = mentions if mentions is not None else (initial_mentions or [])
        named = [a for a in AGENTS if a in source]
        if len(named) == 1:
            return named[0], 1
        last = room.get("last_agent_sender")
        if last in AGENTS:
            return other_agent(last), limit
        starter = room.get("starter")
        return (starter if starter in AGENTS else "xiaoyu"), limit

    def _check_not_deleting(self, room_id: str) -> None:
        if room_id in self._deleting_rooms:
            raise HubError(409, f"room is being deleted: {room_id}")

    def _validate_message_fields(
        self,
        conn,
        room_id: str,
        sender: str,
        kind: str,
        reply_to: str | None,
        *,
        current_stage: int = 1,
    ) -> None:
        """Validate kind/dual-sign semantics. Raises HubError on rejection."""
        if kind not in ALL_KINDS or kind in {"system", "report"}:
            raise HubError(400, f"kind '{kind}' cannot be forged through the messages API")
        if sender == "owner":
            if kind not in OWNER_KINDS:
                raise HubError(403, f"owner may only send kinds {sorted(OWNER_KINDS)} (received '{kind}')")
            if reply_to:
                target = conn.execute("SELECT msg_id FROM messages WHERE room_id=? AND msg_id=?", (room_id, reply_to)).fetchone()
                if target is None:
                    raise HubError(400, "reply_to does not reference a message in this room")
            return
        if kind not in AGENT_KINDS:
            raise HubError(400, f"agent kind '{kind}' is not allowed")
        if kind == "approved_done":
            if not reply_to:
                raise HubError(400, "approved_done requires reply_to referencing a ready_to_finish message")
            target = conn.execute(
                "SELECT * FROM messages WHERE room_id=? AND msg_id=?", (room_id, reply_to)
            ).fetchone()
            if target is None:
                raise HubError(400, "reply_to does not reference a message in this room")
            if target["kind"] != "ready_to_finish":
                raise HubError(400, "approved_done must reply to a ready_to_finish message")
            target_stage = int(target["stage"] or 1)
            if target_stage != int(current_stage):
                raise HubError(
                    409,
                    f"cross-stage approval forbidden: target ready_to_finish belongs to stage {target_stage}, current stage is {current_stage}",
                )
            if target["sender"] == sender:
                raise HubError(403, "self-approval is not allowed: approver must differ from ready_to_finish sender")
            exists = conn.execute(
                "SELECT 1 FROM messages WHERE room_id=? AND kind='approved_done' AND reply_to=?",
                (room_id, reply_to),
            ).fetchone()
            if exists is not None:
                raise HubError(409, "this ready_to_finish message has already been approved")
        elif kind == "approve_parallel":
            if not reply_to:
                raise HubError(400, "approve_parallel requires reply_to referencing a ready_to_parallel message")
            target = conn.execute(
                "SELECT * FROM messages WHERE room_id=? AND msg_id=?", (room_id, reply_to)
            ).fetchone()
            if target is None:
                raise HubError(400, "reply_to does not reference a message in this room")
            if target["kind"] != "ready_to_parallel":
                raise HubError(400, "approve_parallel must reply to a ready_to_parallel message")
            target_stage = int(target["stage"] or 1)
            if target_stage != int(current_stage):
                raise HubError(
                    409,
                    f"cross-stage approval forbidden: target ready_to_parallel belongs to stage {target_stage}, current stage is {current_stage}",
                )
            if target["sender"] == sender:
                raise HubError(403, "self-approval is not allowed: approver must differ from ready_to_parallel sender")
            exists = conn.execute(
                "SELECT 1 FROM messages WHERE room_id=? AND kind='approve_parallel' AND reply_to=?",
                (room_id, reply_to),
            ).fetchone()
            if exists is not None:
                raise HubError(409, "this ready_to_parallel message has already been approved")
        elif reply_to:
            target = conn.execute("SELECT 1 FROM messages WHERE room_id=? AND msg_id=?", (room_id, reply_to)).fetchone()
            if target is None:
                raise HubError(400, "reply_to does not reference a message in this room")

    @staticmethod
    def _validate_content_and_refs(content: Any, refs: Any, mentions: Any) -> tuple[str, list[str], list[str]]:
        if not isinstance(content, str) or not content.strip():
            raise HubError(400, "content must be a non-empty string")
        if len(content) > 200_000:
            raise HubError(400, "content too long (max 200000 characters)")
        if refs is None:
            refs = []
        if not isinstance(refs, list) or not all(isinstance(x, str) and len(x) <= 1000 for x in refs) or len(refs) > 50:
            raise HubError(400, "refs must be a list of up to 50 strings")
        if mentions is None:
            mentions = []
        if not isinstance(mentions, list) or not all(isinstance(x, str) and len(x) <= 64 for x in mentions) or len(mentions) > 20:
            raise HubError(400, "mentions must be a list of up to 20 short strings")
        return content, list(refs), list(mentions)

    # ------------------------------------------------------------------
    # Lifecycle / recovery
    # ------------------------------------------------------------------
    async def startup(self) -> None:
        affected = self._recover_interrupted_sync()
        for room_id in affected:
            await self.finalize_room(room_id)

    def _recover_interrupted_sync(self) -> list[str]:
        now = now_iso()
        affected: set[str] = set()
        with self.db.transaction() as conn:
            rows = [_row_dict(r) for r in conn.execute(
                "SELECT * FROM dispatches WHERE status IN ('pending','running')"
            ).fetchall()]
            for d in rows:
                d_room = _row_dict(conn.execute("SELECT * FROM rooms WHERE id=?", (d["room_id"],)).fetchone()) if conn.execute("SELECT 1 FROM rooms WHERE id=?", (d["room_id"],)).fetchone() else None
                d_mode = parse_collab_fields(d_room)[0] if d_room else "sync"
                is_async_dispatch = bool(d.get("window_id")) or d_mode == "async_window"
                new_status = "aborted" if is_async_dispatch else "unknown"
                err_text = (
                    "server restart: in-flight async dispatch aborted; outcome unknown"
                    if is_async_dispatch else "server restart: in-flight dispatch outcome unknown"
                )
                conn.execute(
                    "UPDATE dispatches SET status=?, finished_at=?, error=? WHERE id=?",
                    (new_status, now, err_text, d["id"]),
                )
                self._audit(conn, d["room_id"], "system", "dispatch_recovered_unknown", {"dispatch_id": d["id"]})
                room = conn.execute("SELECT * FROM rooms WHERE id=?", (d["room_id"],)).fetchone()
                if room is not None and room["status"] == "RUNNING":
                    mode, cstate = parse_collab_fields(room)
                    if mode == "async_window":
                        cstate = dict(cstate)
                        cstate["active_speakers"] = []
                    conn.execute(
                        "UPDATE rooms SET status='PAUSED_ERROR', active_speaker=NULL, collab_state_json=?, last_reason=?, "
                        "version=version+1, updated_at=? WHERE id=?",
                        (dumps(cstate), "server restarted before in-flight dispatch completed; outcome unknown", now, d["room_id"]),
                    )
                    self._audit(conn, d["room_id"], "system", "room_paused_error_startup_recovery", {})
                    affected.add(d["room_id"])
            rows2 = conn.execute("SELECT * FROM rooms WHERE status='RUNNING'").fetchall()
            for r in rows2:
                room_id = r["id"]
                if room_id in affected:
                    continue
                mode, cstate = parse_collab_fields(r)
                if mode == "async_window":
                    if not cstate.get("active_speakers"):
                        continue
                    cstate = dict(cstate)
                    cstate["active_speakers"] = []
                    conn.execute(
                        "UPDATE rooms SET status='PAUSED_ERROR', active_speaker=NULL, collab_state_json=?, last_reason=?, "
                        "version=version+1, updated_at=? WHERE id=?",
                        (dumps(cstate), "server restarted with unknown active speaker state", now, room_id),
                    )
                    self._audit(conn, room_id, "system", "room_paused_error_startup_recovery", {})
                    affected.add(room_id)
                    continue
                if r["active_speaker"] is None:
                    continue
                conn.execute(
                    "UPDATE rooms SET status='PAUSED_ERROR', active_speaker=NULL, last_reason=?, "
                    "version=version+1, updated_at=? WHERE id=?",
                    ("server restarted with unknown active speaker state", now, room_id),
                )
                self._audit(conn, room_id, "system", "room_paused_error_startup_recovery", {})
                affected.add(room_id)
        return sorted(affected)

    async def shutdown(self) -> None:
        self._stopping = True
        active_items = [
            (room_id, agent, dispatch_id, task)
            for room_id, slots in list(self._active_slots.items())
            for agent, (dispatch_id, task) in list(slots.items())
        ]
        for room_id, agent, dispatch_id, task in active_items:
            adapter = self._dispatch_adapters.get(dispatch_id)
            if adapter is not None:
                try:
                    await adapter.cancel(dispatch_id)
                except Exception:
                    pass
            if not task.done():
                task.cancel()
        tasks = [task for _r, _a, _d, task in active_items]
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=4.0)
            except Exception:
                pass
        self._active_slots.clear()
        self._dispatch_adapters.clear()

    # ------------------------------------------------------------------
    # Read API
    # ------------------------------------------------------------------
    def health(self) -> dict:
        q1_ready = False
        headless_ready = False
        discovery_raw: dict = {}
        try:
            q1_adapter = self._adapters.get(("xiaoqi", "antigravity_q1"))
            if q1_adapter is not None and hasattr(q1_adapter, "discovery_status"):
                candidate = q1_adapter.discovery_status()
                if isinstance(candidate, dict):
                    discovery_raw = candidate
        except Exception:
            discovery_raw = {}
        try:
            if isinstance(discovery_raw.get("configured"), bool):
                q1_ready = bool(discovery_raw["configured"])
            else:
                q1_ready = bool(self._q1_status().get("configured"))
        except Exception:
            q1_ready = False
        try:
            headless = self._adapters.get(("xiaoyu", "headless"))
            headless_ready = bool(headless.available()) if headless is not None and hasattr(headless, "available") else False
        except Exception:
            headless_ready = False
        discovery = discovery_raw.get("discovery")
        if discovery not in ("ok", "rediscovering", "unavailable"):
            discovery = "ok" if q1_ready else "unavailable"
        generation = discovery_raw.get("generation")
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
            generation = 0
        last_refresh = discovery_raw.get("last_refresh_at")
        if not (isinstance(last_refresh, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ][0-9:.+\-Z]{0,32}", last_refresh)):
            last_refresh = None
        return {
            "status": "ok",
            "version": "1.1.0",
            "paths": {
                "project_root": str(self.settings.hub_dir.parent.resolve()),
                "hub_root": str(self.settings.hub_dir.resolve()),
                "data_dir": str(self.settings.data_dir.resolve()),
                "tasks_dir": str(self.settings.tasks_dir.resolve()),
                "rooms_dir": str(self.settings.rooms_dir.resolve()),
                "archive_root": str(self._deleted_workspaces_root().resolve()),
            },
            "adapters": {
                "xiaoqi": "antigravity_q1|manual|mock",
                "xiaoyu": "headless|mock|manual",
                "xiaoqi_q1_ready": q1_ready,
                "xiaoyu_headless_ready": headless_ready,
                "xiaoqi_q1_discovery": discovery,
                "xiaoqi_q1_generation": generation,
                "xiaoqi_q1_last_refresh_at": last_refresh,
            },
        }

    @staticmethod
    def _sanitize_q1_status(status: Any) -> dict:
        if not isinstance(status, dict):
            status = {}
        allowed = ("configured", "source", "ls_address", "project_id", "brain_dir", "model", "auto_archive", "updated_at")
        out = {key: status[key] for key in allowed if key in status}
        out.pop("csrf_token", None)
        return out

    def _q1_status(self) -> dict:
        adapter = self._adapters.get(("xiaoqi", "antigravity_q1"))
        try:
            if adapter is not None and hasattr(adapter, "status"):
                return self._sanitize_q1_status(adapter.status())
        except Exception:
            pass
        try:
            return self._sanitize_q1_status(load_q1_config(bridge_file=self.q1_bridge_file).public_status())
        except Exception:
            return self._sanitize_q1_status({})

    def get_q1_bridge_status(self, role: str) -> dict:
        self._require_role(role)
        return self._q1_status()

    def update_q1_bridge(self, role: str, payload: dict) -> dict:
        if role not in ("owner", "xiaoqi"):
            raise HubError(403, "only owner or xiaoqi may update the Q1 bridge")
        csrf = payload.get("csrf_token")
        self._remember_secret(csrf)
        try:
            status = save_q1_bridge(self.q1_bridge_file, payload)
        except ValueError as exc:
            raise HubError(400, self._redact_secrets(str(exc))) from exc
        except OSError as exc:
            raise HubError(500, self._redact_secrets(f"failed to persist Q1 bridge: {exc}")) from exc
        safe = self._sanitize_q1_status(status)
        try:
            with self.db.transaction() as conn:
                self._audit(conn, None, role, "q1_bridge_updated", {"status": safe})
        except Exception:
            pass
        return safe

    _WRITE_BLACKLIST_PARTS = frozenset({
        ".env",
        ".git",
        ".coral_cache",
        "dsh_home",
        "tokens.local.json",
        "q1_bridge.local.json",
    })

    @staticmethod
    def _is_link_or_junction(path: Path) -> bool:
        try:
            if path.is_symlink():
                return True
        except OSError:
            return True
        is_junc = getattr(path, "is_junction", None)
        if callable(is_junc):
            try:
                if is_junc():
                    return True
            except OSError:
                return True
        return False

    @classmethod
    def _has_blacklisted_segment(cls, path: Path) -> bool:
        for part in path.parts:
            low = part.lower()
            if (
                low in cls._WRITE_BLACKLIST_PARTS
                or low.startswith("coral_hub.db")
                or (low.endswith(".md") and "diary" in low)
            ):
                return True
        return False

    @staticmethod
    def _parse_utc_aware(ts: Any) -> datetime | None:
        """Parse an ISO-8601 timestamp into UTC; reject naive or malformed values (fail-closed)."""
        if not isinstance(ts, str) or not ts.strip():
            return None
        raw = ts.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if dt.tzinfo is None or dt.utcoffset() is None:
            return None
        return dt.astimezone(timezone.utc)

    @classmethod
    def _prevalidate_scope_entry(cls, raw: str) -> str:
        """Syntax pre-check for create_approval / write_scope (resolver remains final authority)."""
        val = raw.strip()
        if not val or "*" in val or "?" in val or "\x00" in val:
            raise HubError(422, f"invalid write scope entry: {raw!r}")
        if val == "@workspace":
            return val
        p = Path(val)
        if not p.is_absolute():
            raise HubError(422, f"write scope path must be absolute: {raw!r}")
        if ".." in p.parts:
            raise HubError(422, f"write scope path must not contain '..': {raw!r}")
        if p.parent == p:
            raise HubError(422, f"drive/filesystem root is forbidden in write scope: {raw!r}")
        return val

    def _expand_scope_tokens(self, room_id: str, scope: list[str]) -> list[str]:
        ws_str = str((self.settings.rooms_dir / room_id / "workspace").resolve(strict=False))
        expanded: list[str] = []
        for item in scope:
            val = item.strip()
            expanded.append(ws_str if val == "@workspace" else val)
        return expanded

    @classmethod
    def _normalize_workspace_path(cls, raw: Any, workspace_dir: Path) -> str | None:
        """Resolve `raw` strictly inside `workspace_dir` without escape or blacklist hit."""
        if not isinstance(raw, str):
            return None
        val = raw.strip()
        if not val or "*" in val or "?" in val or "\x00" in val:
            return None
        raw_path = Path(val)
        if not raw_path.is_absolute():
            return None
        if ".." in raw_path.parts:
            return None
        if raw_path.parent == raw_path:
            return None
        if cls._has_blacklisted_segment(raw_path):
            return None
        if cls._is_link_or_junction(workspace_dir):
            return None
        try:
            ws_root = workspace_dir.resolve(strict=False)
        except (OSError, ValueError):
            return None
        # Check symlink/junction on candidate and any existing ancestors inside workspace.
        try:
            cur = raw_path
            while True:
                if cls._is_link_or_junction(cur):
                    return None
                parent = cur.parent
                if parent == cur:
                    break
                cur = parent
            resolved = raw_path.resolve(strict=False)
        except (OSError, ValueError):
            return None
        if resolved.parent == resolved or cls._has_blacklisted_segment(resolved):
            return None
        ws_norm = os.path.normcase(str(ws_root))
        cand_norm = os.path.normcase(str(resolved))
        try:
            common = os.path.commonpath([ws_norm, cand_norm])
        except ValueError:
            return None
        if common != ws_norm:
            return None
        return str(resolved)

    @staticmethod
    def _is_same_or_subpath(child: str, parent: str) -> bool:
        c_norm = os.path.normcase(child)
        p_norm = os.path.normcase(parent)
        try:
            return os.path.commonpath([c_norm, p_norm]) == p_norm
        except ValueError:
            return False

    @classmethod
    def _intersect_workspace_scopes(cls, room_paths: list[str], approval_paths: list[str]) -> list[str]:
        """Compute canonical intersection of two normalized workspace path lists."""
        seen: set[str] = set()
        result: list[str] = []
        for rp in room_paths:
            for ap in approval_paths:
                chosen: str | None = None
                if cls._is_same_or_subpath(rp, ap):
                    chosen = rp
                elif cls._is_same_or_subpath(ap, rp):
                    chosen = ap
                if chosen is not None:
                    key = os.path.normcase(chosen)
                    if key not in seen:
                        seen.add(key)
                        result.append(chosen)
        return result

    def _resolve_effective_write_grant(self, conn, room_row: dict, workspace_dir: Path, agent: str | None = None) -> dict:
        """Fail-closed resolution of effective permission mode & workspace write grant.

        - `full_rw`: explicit owner-confirmed full disk access (no OS workspace sandbox).
        - `workspace_rw` / T-07 temporary grant: room.write_scope ∩ newest valid owner
          approval (created_at DESC, rowid DESC, id DESC).
        - Any missing/invalid mode, empty intersection, expired/naive timestamp,
          non-owner/revoked approval, escape, or blacklisted path fails closed to `read_only`.
        """
        room_perm = normalize_permission_mode(room_row.get("permission_mode"), default="read_only")
        if room_perm == "full_rw":
            return {
                "permission_mode": "full_rw",
                "effective_write_scope": [],
                "active_approval_id": None,
                "active_expires_at": None,
            }

        raw_room_scope = loads(room_row["write_scope_json"], [])
        if not isinstance(raw_room_scope, list) or not raw_room_scope:
            return {
                "permission_mode": "read_only",
                "effective_write_scope": [],
                "active_approval_id": None,
                "active_expires_at": None,
            }

        room_paths: list[str] = []
        for entry in raw_room_scope:
            norm = self._normalize_workspace_path(entry, workspace_dir)
            if norm is not None:
                room_paths.append(norm)
        if not room_paths:
            return {
                "permission_mode": "read_only",
                "effective_write_scope": [],
                "active_approval_id": None,
                "active_expires_at": None,
            }

        now_utc = datetime.now(timezone.utc)
        rows = conn.execute(
            "SELECT * FROM approvals WHERE room_id=? ORDER BY created_at DESC, rowid DESC, id DESC",
            (room_row["id"],),
        ).fetchall()
        for r in rows:
            if r["status"] != "approved" or r["approved_by"] != "owner":
                continue
            exp_utc = self._parse_utc_aware(r["expires_at"])
            if exp_utc is None or exp_utc <= now_utc:
                continue
            raw_app_scope = loads(r["scope_json"], [])
            if not isinstance(raw_app_scope, list) or not raw_app_scope:
                continue
            app_paths: list[str] = []
            for entry in raw_app_scope:
                norm = self._normalize_workspace_path(entry, workspace_dir)
                if norm is not None:
                    app_paths.append(norm)
            if not app_paths:
                continue
            inter = self._intersect_workspace_scopes(room_paths, app_paths)
            if inter:
                if agent in AGENTS:
                    _mode, cstate = parse_collab_fields(room_row)
                    manifest_path = workspace_dir / "ownership_manifest.json"
                    if manifest_path.exists() or self._is_link_or_junction(manifest_path):
                        try:
                            scoped = intersect_manifest_with_write_scope(
                                workspace_dir,
                                inter,
                                agent,
                                closer=cstate.get("closer") if cstate.get("closer") in AGENTS else None,
                                integrator=cstate.get("integrator") if cstate.get("integrator") in AGENTS else None,
                            )
                        except Exception:
                            scoped = []
                        if not scoped:
                            return {
                                "permission_mode": "read_only",
                                "effective_write_scope": [],
                                "active_approval_id": None,
                                "active_expires_at": None,
                            }
                        inter = scoped
                return {
                    "permission_mode": "workspace_rw",
                    "effective_write_scope": inter,
                    "active_approval_id": r["id"],
                    "active_expires_at": r["expires_at"],
                }
        return {
            "permission_mode": "read_only",
            "effective_write_scope": [],
            "active_approval_id": None,
            "active_expires_at": None,
        }

    def create_approval(self, role: str, room_id: str, scope: list[str], ttl_sec: int = 1800) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can approve write scopes")
        if not isinstance(scope, list) or not all(isinstance(x, str) for x in scope) or len(scope) > 50:
            raise HubError(422, "scope must be a list of up to 50 strings")
        if isinstance(ttl_sec, bool) or not isinstance(ttl_sec, int) or not (1 <= ttl_sec <= 86400):
            raise HubError(422, "ttl_sec must be an integer between 1 and 86400")
        checked = [self._prevalidate_scope_entry(item) for item in scope]
        now = now_iso()
        expires = (datetime.now().astimezone() + timedelta(seconds=ttl_sec)).isoformat(timespec="seconds")
        approval_id = uuid.uuid4().hex
        with self.db.transaction() as conn:
            self._room_row(conn, room_id)
            expanded = self._expand_scope_tokens(room_id, checked)
            conn.execute(
                "INSERT INTO approvals(id,room_id,scope_json,status,approved_by,expires_at,created_at) VALUES(?,?,?,?,?,?,?)",
                (approval_id, room_id, dumps(expanded), "approved", "owner", expires, now),
            )
            self._audit(conn, room_id, "owner", "approval_created", {"approval_id": approval_id, "scope": expanded, "ttl_sec": ttl_sec})
        return {
            "id": approval_id, "room_id": room_id, "scope": list(expanded), "status": "approved",
            "approved_by": "owner", "expires_at": expires, "created_at": now,
        }

    def revoke_approval(self, role: str, room_id: str, approval_id: str) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can revoke write scopes")
        self._check_not_deleting(room_id)
        with self.db.transaction() as conn:
            self._room_row(conn, room_id)
            row = conn.execute(
                "SELECT * FROM approvals WHERE id=? AND room_id=?",
                (approval_id, room_id),
            ).fetchone()
            if row is None:
                raise HubError(404, f"approval not found: {approval_id}")
            if row["status"] != "revoked":
                conn.execute(
                    "UPDATE approvals SET status='revoked' WHERE id=? AND room_id=?",
                    (approval_id, room_id),
                )
                self._audit(conn, room_id, "owner", "approval_revoked", {"approval_id": approval_id})
            updated = conn.execute(
                "SELECT * FROM approvals WHERE id=? AND room_id=?",
                (approval_id, room_id),
            ).fetchone()
        return {
            "id": updated["id"],
            "room_id": updated["room_id"],
            "scope": loads(updated["scope_json"], []),
            "status": updated["status"],
            "approved_by": updated["approved_by"],
            "expires_at": updated["expires_at"],
            "created_at": updated["created_at"],
        }

    async def update_write_scope(self, role: str, room_id: str, write_scope: list[str]) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can update room write_scope")
        self._check_not_deleting(room_id)
        if not isinstance(write_scope, list) or not all(isinstance(x, str) for x in write_scope) or len(write_scope) > 50:
            raise HubError(422, "write_scope must be a list of up to 50 strings")
        checked = [self._prevalidate_scope_entry(item) for item in write_scope]
        now = now_iso()
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            expanded = self._expand_scope_tokens(room_id, checked)
            conn.execute(
                "UPDATE rooms SET write_scope_json=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                (dumps(expanded), now, room_id, row["version"]),
            )
            self._audit(conn, room_id, "owner", "write_scope_updated", {"write_scope": expanded})
            updated = self._room_row(conn, room_id)
            room_obj = self._room_public_with_conn(conn, updated)
        await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        return {"room": room_obj}

    async def update_permission_mode(
        self,
        role: str,
        room_id: str,
        permission_mode: str,
        *,
        confirm_full_rw: bool = False,
        write_scope: list[str] | None = None,
    ) -> dict:
        """Owner-only mid-room permission change (takes effect on next turn, audited)."""
        if role != "owner":
            raise HubError(403, "only owner can update room permission_mode")
        self._check_not_deleting(room_id)
        if not isinstance(permission_mode, str) or permission_mode not in VALID_PERMISSION_MODES:
            raise HubError(422, f"permission_mode must be one of {VALID_PERMISSION_MODES}")
        if permission_mode == "full_rw" and not confirm_full_rw:
            raise HubError(422, "upgrading to full_rw requires explicit confirm_full_rw=true")
        checked_scope: list[str] | None = None
        if write_scope is not None:
            if not isinstance(write_scope, list) or not all(isinstance(x, str) for x in write_scope) or len(write_scope) > 50:
                raise HubError(422, "write_scope must be a list of up to 50 strings")
            checked_scope = [self._prevalidate_scope_entry(item) for item in write_scope]
        now = now_iso()
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            prev_mode = normalize_permission_mode(row.get("permission_mode"), default="read_only")
            existing_scope = loads(row["write_scope_json"], [])
            if permission_mode == "read_only":
                conn.execute(
                    "UPDATE approvals SET status='revoked' WHERE room_id=? AND status='approved'",
                    (room_id,),
                )
                new_scope = existing_scope if checked_scope is None else self._expand_scope_tokens(room_id, checked_scope)
            elif permission_mode == "workspace_rw":
                if checked_scope is not None:
                    new_scope = self._expand_scope_tokens(room_id, checked_scope)
                elif existing_scope:
                    new_scope = existing_scope
                else:
                    new_scope = self._expand_scope_tokens(room_id, ["@workspace"])
                expires = (datetime.now().astimezone() + timedelta(seconds=86400)).isoformat(timespec="seconds")
                approval_id = uuid.uuid4().hex
                conn.execute(
                    "INSERT INTO approvals(id,room_id,scope_json,status,approved_by,expires_at,created_at) VALUES(?,?,?,?,?,?,?)",
                    (approval_id, room_id, dumps(new_scope), "approved", "owner", expires, now),
                )
            else:
                # full_rw
                new_scope = existing_scope if checked_scope is None else self._expand_scope_tokens(room_id, checked_scope)

            conn.execute(
                "UPDATE rooms SET permission_mode=?, write_scope_json=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                (permission_mode, dumps(new_scope), now, room_id, row["version"]),
            )
            self._audit(conn, room_id, "owner", "permission_mode_updated", {
                "from": prev_mode,
                "to": permission_mode,
                "high_risk": permission_mode == "full_rw",
                "confirmed_by_owner": bool(confirm_full_rw),
            })
            updated = self._room_row(conn, room_id)
            room_obj = self._room_public_with_conn(conn, updated)
        await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        return {"room": room_obj}

    async def update_room_title(self, role: str, room_id: str, title: str) -> dict:
        """Owner-only room rename; whitespace-only or >200 chars rejected."""
        if role != "owner":
            raise HubError(403, "only owner can update room title")
        self._check_not_deleting(room_id)
        if not isinstance(title, str):
            raise HubError(422, "title must be a non-empty string (max 200 chars)")
        normalized = title.strip()
        if not normalized or len(normalized) > 200:
            raise HubError(422, "title must be a non-empty string (max 200 chars)")
        now = now_iso()
        changed = False
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            old_title = row["title"]
            if normalized == old_title:
                room_obj = self._room_public_with_conn(conn, row)
            else:
                conn.execute(
                    "UPDATE rooms SET title=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                    (normalized, now, room_id, row["version"]),
                )
                self._audit(conn, room_id, role, "room_title_updated", {
                    "from": old_title,
                    "to": normalized,
                })
                updated = self._room_row(conn, room_id)
                room_obj = self._room_public_with_conn(conn, updated)
                changed = True
        if changed:
            await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        return {"room": room_obj}

    def list_stages(self, role: str, room_id: str) -> list[dict]:
        self._require_role(role)
        with self.db.read() as conn:
            self._room_row(conn, room_id)
            return self._stages_rows(conn, room_id)

    def list_approvals(self, role: str, room_id: str) -> list[dict]:
        self._require_role(role)
        with self.db.read() as conn:
            self._room_row(conn, room_id)
            rows = conn.execute("SELECT * FROM approvals WHERE room_id=? ORDER BY created_at DESC, rowid DESC, id DESC", (room_id,)).fetchall()
        return [
            {
                "id": r["id"], "room_id": r["room_id"], "scope": loads(r["scope_json"], []), "status": r["status"],
                "approved_by": r["approved_by"], "expires_at": r["expires_at"], "created_at": r["created_at"],
            }
            for r in rows
        ]

    def get_approvals_payload(self, role: str, room_id: str) -> dict:
        """Return approvals list; owner also receives effective grant + workspace_dir."""
        self._require_role(role)
        with self.db.read() as conn:
            room_row = self._room_row(conn, room_id)
            rows = conn.execute(
                "SELECT * FROM approvals WHERE room_id=? ORDER BY created_at DESC, rowid DESC, id DESC",
                (room_id,),
            ).fetchall()
            approvals = [
                {
                    "id": r["id"], "room_id": r["room_id"], "scope": loads(r["scope_json"], []), "status": r["status"],
                    "approved_by": r["approved_by"], "expires_at": r["expires_at"], "created_at": r["created_at"],
                }
                for r in rows
            ]
            if role != "owner":
                return {"approvals": approvals}
            workspace_dir = self.settings.rooms_dir / room_id / "workspace"
            grant = self._resolve_effective_write_grant(conn, room_row, workspace_dir)
            return {
                "approvals": approvals,
                "permission_mode": grant["permission_mode"],
                "effective_write_scope": grant["effective_write_scope"],
                "active_approval_id": grant["active_approval_id"],
                "active_expires_at": grant["active_expires_at"],
                "workspace_dir": str(workspace_dir.resolve(strict=False)),
            }

    def list_rooms(self, role: str) -> list[dict]:
        self._require_role(role)
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM rooms ORDER BY updated_at DESC, id DESC").fetchall()
            return [self._room_public_with_conn(conn, _row_dict(r)) for r in rows]

    def get_room(self, role: str, room_id: str) -> dict:
        self._require_role(role)
        with self.db.read() as conn:
            row = self._room_row(conn, room_id)
            report = self._latest_report(conn, room_id)
            room_obj = self._room_public_with_conn(conn, row)
        return {"room": room_obj, "latest_report": report}

    def list_messages(self, role: str, room_id: str, after_seq: int = 0, limit: int = 200) -> list[dict]:
        self._require_role(role)
        limit = max(1, min(int(limit), 500))
        with self.db.read() as conn:
            self._room_row(conn, room_id)
            rows = self._messages_rows(conn, room_id, max(0, int(after_seq)), limit)
        return [message_public(r) for r in rows]

    def _message_page_rows(
        self, conn, room_id: str, *, mode: str, cursor: int | None, limit: int
    ) -> tuple[list[dict], bool]:
        """Fetch one message window page ascending, plus direction-aware has_more."""
        probe_limit = int(limit) + 1
        if mode == "after":
            rows = conn.execute(
                "SELECT * FROM messages WHERE room_id=? AND seq>? ORDER BY seq ASC LIMIT ?",
                (room_id, int(cursor or 0), probe_limit),
            ).fetchall()
            has_more = len(rows) > limit
            chosen = rows[:limit]
        elif mode == "before":
            rows = conn.execute(
                "SELECT * FROM messages WHERE room_id=? AND seq<? ORDER BY seq DESC LIMIT ?",
                (room_id, int(cursor or 0), probe_limit),
            ).fetchall()
            has_more = len(rows) > limit
            chosen = rows[:limit]
            chosen.reverse()
        else:  # tail
            rows = conn.execute(
                "SELECT * FROM messages WHERE room_id=? ORDER BY seq DESC LIMIT ?",
                (room_id, probe_limit),
            ).fetchall()
            has_more = len(rows) > limit
            chosen = rows[:limit]
            chosen.reverse()
        return [_row_dict(r) for r in chosen], has_more

    @staticmethod
    def _latest_stage_kind_signal(conn, room_id: str, kind: str, stage: int) -> dict | None:
        """Latest message of one control kind within the current stage (cheap backward probe)."""
        row = conn.execute(
            "SELECT msg_id, seq, sender, stage FROM messages WHERE room_id=? AND kind=? AND stage=? "
            "ORDER BY seq DESC LIMIT 1",
            (room_id, kind, int(stage)),
        ).fetchone()
        if row is None:
            return None
        return {
            "msg_id": row["msg_id"],
            "seq": int(row["seq"]),
            "sender": row["sender"],
            "stage": int(row["stage"] or stage),
        }

    def list_messages_page(
        self,
        role: str,
        room_id: str,
        *,
        after_seq: int | None = None,
        before_seq: int | None = None,
        tail: bool | None = None,
        limit: int | None = None,
    ) -> dict:
        """Windowed message read: tail/before backward pagination with legacy after_seq forward mode."""
        self._require_role(role)

        def _as_int(value: Any, name: str) -> int:
            if isinstance(value, bool):
                raise HubError(422, f"{name} must be an integer")
            try:
                return int(value)
            except (TypeError, ValueError):
                raise HubError(422, f"{name} must be an integer")

        if after_seq is not None:
            after_seq = _as_int(after_seq, "after_seq")
            if after_seq < 0:
                raise HubError(422, "after_seq must be >= 0")
        if before_seq is not None:
            before_seq = _as_int(before_seq, "before_seq")
            if before_seq < 1:
                raise HubError(422, "before_seq must be >= 1")
        if tail is True and (after_seq is not None or before_seq is not None):
            raise HubError(422, "tail=true cannot be combined with after_seq or before_seq")
        if after_seq is not None and before_seq is not None:
            raise HubError(422, "after_seq and before_seq are mutually exclusive")

        if before_seq is not None:
            mode, cursor, default_limit = "before", before_seq, DEFAULT_MESSAGE_WINDOW
        elif after_seq is not None:
            mode, cursor, default_limit = "after", after_seq, 200
        elif tail is False:
            # Explicit opt-in to the legacy forward-first-page behavior.
            mode, cursor, default_limit = "after", 0, 200
        else:
            mode, cursor, default_limit = "tail", None, DEFAULT_MESSAGE_WINDOW
        effective_limit = default_limit if limit is None else _as_int(limit, "limit")
        effective_limit = max(1, min(int(effective_limit), MESSAGE_PAGE_MAX_LIMIT))

        with self.db.read() as conn:
            room_row = self._room_row(conn, room_id)
            rows, has_more = self._message_page_rows(
                conn, room_id, mode=mode, cursor=cursor, limit=effective_limit
            )
            max_row = conn.execute(
                "SELECT MAX(seq) AS max_seq FROM messages WHERE room_id=?", (room_id,)
            ).fetchone()
            room_latest_seq = (
                int(max_row["max_seq"])
                if max_row is not None and max_row["max_seq"] is not None
                else None
            )
            room_stage = int(room_row.get("current_stage") or 1)
            signals = {
                "latest_ready_to_finish": self._latest_stage_kind_signal(
                    conn, room_id, "ready_to_finish", room_stage
                ),
                "latest_ready_to_parallel": self._latest_stage_kind_signal(
                    conn, room_id, "ready_to_parallel", room_stage
                ),
            }
        public_rows = [message_public(r) for r in rows]
        return {
            "messages": public_rows,
            "mode": mode,
            "has_more": bool(has_more),
            "oldest_seq": int(public_rows[0]["seq"]) if public_rows else None,
            "latest_seq": int(public_rows[-1]["seq"]) if public_rows else None,
            "room_latest_seq": room_latest_seq,
            "signals": signals,
        }

    @staticmethod
    def _require_role(role: str) -> None:
        if role not in ("owner", "xiaoqi", "xiaoyu"):
            raise HubError(401, "authentication required")

    # ------------------------------------------------------------------
    # Room creation / control
    # ------------------------------------------------------------------
    def get_protocol_gate(self, role: str, room_id: str) -> dict:
        if role not in ("owner", *AGENTS):
            raise HubError(401, "authentication required")
        with self.db.read() as conn:
            self._room_row(conn, room_id)
        workspace_dir = self.settings.rooms_dir / room_id / "workspace"
        return self._gate_dict(validate_room_workspace(workspace_dir))

    async def set_collab_mode(self, role: str, room_id: str, payload: dict) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can manage collaboration mode")
        self._check_not_deleting(room_id)
        if not isinstance(payload, dict):
            raise HubError(422, "collab-mode payload must be an object")
        target_mode = payload.get("mode")
        if target_mode not in ("sync", "async_window"):
            raise HubError(422, "mode must be 'sync' or 'async_window'")
        req_next = payload.get("next_speaker")
        if req_next is not None and req_next not in AGENTS:
            raise HubError(422, "next_speaker must be 'xiaoqi' or 'xiaoyu'")
        auto_dispatch = payload.get("auto_dispatch", True)
        if not isinstance(auto_dispatch, bool):
            raise HubError(422, "auto_dispatch must be a boolean")
        now = now_iso()
        created_msg_row = None
        aborted_rows: list[dict] = []
        cancelled_count = 0
        should_dispatch = False
        window_id_out: str | None = None
        barrier_id_out: str | None = None
        closer_out: str | None = None
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            if self._is_chat_room(row):
                raise HubError(409, "chat rooms are always sync; collaboration mode cannot be changed")
            current_mode, cstate_raw = parse_collab_fields(row)
            cstate = dict(cstate_raw)
            cur_stage = int(row.get("current_stage") or 1)
            cur_turns = count_formal_turns_db(conn, room_id)
            if target_mode == "async_window":
                raw_required = payload.get("required_agents")
                if raw_required is None:
                    required = ["xiaoqi", "xiaoyu"]
                else:
                    if not isinstance(raw_required, list) or not raw_required:
                        raise HubError(422, "required_agents must be a non-empty list")
                    if any(not isinstance(a, str) or a not in AGENTS for a in raw_required):
                        raise HubError(422, "required_agents entries must be xiaoqi/xiaoyu")
                    required = list(dict.fromkeys(raw_required))
                if not required:
                    raise HubError(422, "required_agents must be a non-empty list")
                raw_integrator = payload.get("integrator")
                if raw_integrator is None:
                    integrator = "xiaoqi" if "xiaoqi" in required else required[0]
                else:
                    if not isinstance(raw_integrator, str) or raw_integrator not in required:
                        raise HubError(422, "integrator must be one of required_agents")
                    integrator = raw_integrator
                raw_barrier = payload.get("barrier_id")
                if raw_barrier is not None and raw_barrier != "":
                    if not isinstance(raw_barrier, str) or not re.fullmatch(r"B-[A-Za-z0-9_-]{1,32}", raw_barrier):
                        raise HubError(422, "barrier_id must match ^B-[A-Za-z0-9_-]{1,32}$")
                if row["status"] in ("DRAFT", "COMPLETED"):
                    raise HubError(409, f"cannot open async_window from room status {row['status']}")
                if current_mode == "async_window":
                    raise HubError(409, "room is already in async_window")
                if row["active_speaker"] is not None or self._room_has_inflight_slot(room_id):
                    raise HubError(409, "a sync dispatch is in flight; wait for it to finish before opening async_window")
                for ag in required:
                    if self._adapter_name(row, ag) == "manual":
                        raise HubError(409, f"required agent {ag} uses a manual adapter and cannot join async_window")
                if int(row["max_turns"]) - cur_turns < len(required) + 1:
                    raise HubError(409, "async_window requires max_turns - cur_turns >= len(required_agents) + 1; call /extend first")
                window_seq = int(cstate.get("window_seq") or 0) + 1
                window_id = f"W-{window_seq}"
                if raw_barrier is None or raw_barrier == "":
                    barrier_id = f"B-{window_seq:03d}"
                else:
                    barrier_id = raw_barrier
                new_state = {
                    "window_seq": window_seq,
                    "window_id": window_id,
                    "barrier_id": barrier_id,
                    "integrator": integrator,
                    "required_agents": list(required),
                    "active_speakers": [],
                    "arrived": {},
                    "closer": None,
                    "awaiting_closer": False,
                    "opened_at": now,
                    "closed_at": None,
                    "last_gate_result": None,
                    "pending_parallel": None,
                    "consumed_parallel_ready_ids": list(cstate.get("consumed_parallel_ready_ids") or [])[-PARALLEL_CONSUMED_HISTORY_LIMIT:],
                }
                new_status = row["status"]
                new_next = row["next_speaker"]
                new_reason = row["last_reason"]
                new_owner_q = row.get("owner_question")
                new_asker = row.get("owner_input_asker")
                new_paused = row.get("paused_at_seq")
                if auto_dispatch:
                    new_status = "RUNNING"
                    new_reason = None
                    new_owner_q = None
                    new_asker = None
                    should_dispatch = True
                elif row["status"] == "RUNNING":
                    new_status = "PAUSED_BY_OWNER"
                    new_reason = "async_window opened awaiting manual start"
                    new_paused = self._compute_pause_anchor(conn, row, int(row["expected_seq"]))
                sys_seq = int(row["expected_seq"]) + 1
                sys_msg_id = uuid.uuid4().hex
                sys_content = (
                    f"--- 开启异步并行窗口 {window_id}｜Barrier {barrier_id}"
                    f"（integrator={integrator}；required_agents={','.join(required)}）---"
                )
                conn.execute(
                    """INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (room_id, sys_seq, sys_msg_id, "system", dumps([]), "system", None, cur_turns, cur_stage, sys_content, dumps([]), now),
                )
                updated = conn.execute(
                    "UPDATE rooms SET status=?, collab_mode='async_window', collab_state_json=?, active_speaker=NULL, "
                    "next_speaker=?, expected_seq=?, last_reason=?, owner_question=?, owner_input_asker=?, paused_at_seq=?, "
                    "version=version+1, updated_at=? WHERE id=? AND version=?",
                    (new_status, dumps(new_state), new_next, sys_seq, new_reason, new_owner_q, new_asker, new_paused,
                     now, room_id, row["version"]),
                )
                if updated.rowcount != 1:
                    raise HubError(409, "room state changed concurrently; retry collab-mode")
                self._audit(conn, room_id, "owner", "collab_mode_changed", {
                    "mode": "async_window", "previous_mode": "sync", "window_id": window_id,
                    "barrier_id": barrier_id, "integrator": integrator, "required_agents": required,
                    "auto_dispatch": auto_dispatch, "new_status": new_status, "system_seq": sys_seq,
                })
                created_msg_row = _row_dict(conn.execute("SELECT * FROM messages WHERE room_id=? AND seq=?", (room_id, sys_seq)).fetchone())
                window_id_out = window_id
                barrier_id_out = barrier_id
            else:
                # target_mode == "sync"
                if current_mode == "async_window":
                    aborted_rows = self._mark_running_dispatches_aborted(conn, room_id, "collab_mode_switch_sync")
                    cancelled_count = len(aborted_rows)
                    old_window = cstate.get("window_id")
                    old_barrier = cstate.get("barrier_id")
                    old_closer = cstate.get("closer")
                    cstate["window_id"] = None
                    cstate["active_speakers"] = []
                    cstate["awaiting_closer"] = False
                    cstate["closed_at"] = now
                    cstate["pending_parallel"] = None
                    if req_next in AGENTS:
                        next_sp = req_next
                    elif old_closer in AGENTS:
                        next_sp = old_closer
                    elif cstate.get("integrator") in AGENTS:
                        next_sp = cstate.get("integrator")
                    elif row["next_speaker"] in AGENTS:
                        next_sp = row["next_speaker"]
                    elif row["starter"] in AGENTS:
                        next_sp = row["starter"]
                    else:
                        next_sp = "xiaoqi"
                    should_dispatch = bool(auto_dispatch and row["status"] == "RUNNING")
                    if (
                        should_dispatch
                        and row["last_agent_sender"] in AGENTS
                        and next_sp == row["last_agent_sender"]
                        and not self._owner_spoke_since_last_agent(conn, room_id)
                    ):
                        cstate["sync_dispatch_once"] = True
                    updated = conn.execute(
                        "UPDATE rooms SET collab_mode='sync', collab_state_json=?, active_speaker=NULL, next_speaker=?, "
                        "version=version+1, updated_at=? WHERE id=? AND version=?",
                        (dumps(cstate), next_sp, now, room_id, row["version"]),
                    )
                    if updated.rowcount != 1:
                        raise HubError(409, "room state changed concurrently; retry collab-mode")
                    self._audit(conn, room_id, "owner", "collab_mode_changed", {
                        "mode": "sync", "previous_mode": "async_window", "window_id": None,
                        "previous_window_id": old_window, "barrier_id": old_barrier,
                        "cancelled_dispatches": cancelled_count, "next_speaker": next_sp,
                        "auto_dispatch": auto_dispatch,
                    })
                    closer_out = old_closer if old_closer in AGENTS else None
                    barrier_id_out = old_barrier if isinstance(old_barrier, str) else None
                else:
                    # idempotent sync -> sync (optional next_speaker update when idle)
                    changed = False
                    next_speaker_changed = False
                    pending_cleared = cstate.get("pending_parallel") is not None
                    if req_next in AGENTS and req_next != row["next_speaker"]:
                        if row["active_speaker"] is not None or self._room_has_inflight_slot(room_id):
                            raise HubError(409, "cannot change next_speaker while a dispatch is in flight")
                        next_speaker_changed = True
                    if pending_cleared:
                        cstate["pending_parallel"] = None
                    if next_speaker_changed or pending_cleared:
                        target_next = req_next if next_speaker_changed else row["next_speaker"]
                        updated = conn.execute(
                            "UPDATE rooms SET next_speaker=?, collab_state_json=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                            (target_next, dumps(cstate), now, room_id, row["version"]),
                        )
                        if updated.rowcount != 1:
                            raise HubError(409, "room state changed concurrently; retry collab-mode")
                        changed = True
                    self._audit(conn, room_id, "owner", "collab_mode_changed", {
                        "mode": "sync", "previous_mode": "sync", "idempotent": True,
                        "next_speaker_changed": changed, "pending_parallel_cleared": pending_cleared,
                    })
                    should_dispatch = False
                window_id_out = None
        if aborted_rows:
            await self._cancel_dispatch_rows(room_id, aborted_rows)
        current_room = self.get_room("owner", room_id)["room"]
        if created_msg_row is not None:
            msg_obj = message_public(created_msg_row)
            await self.events.broadcast(room_id, {"event": "message_created", "message": msg_obj, "room": current_room})
            self._refresh_room_cache(room_id)
        if should_dispatch:
            self._ensure_dispatch(room_id)
        final_room = self.get_room("owner", room_id)["room"]
        await self.events.broadcast(room_id, {
            "event": "collab_mode_changed", "room_id": room_id,
            "collab_mode": target_mode, "window_id": window_id_out,
            "barrier_id": barrier_id_out, "closer": closer_out,
            "cancelled_dispatches": cancelled_count, "room": final_room,
        })
        await self.events.broadcast(room_id, {"event": "room_updated", "room": final_room})
        return {
            "room": final_room,
            "collab_mode": target_mode,
            "window_id": window_id_out,
            "cancelled_dispatches": cancelled_count,
        }

    async def set_auto_parallel(self, role: str, room_id: str, enabled: bool) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can manage auto-parallel strategy")
        if not isinstance(enabled, bool):
            raise HubError(422, "enabled must be a boolean")
        self._check_not_deleting(room_id)
        now = now_iso()
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            if self._is_chat_room(row):
                raise HubError(409, "chat rooms do not support auto-parallel strategy")
            _mode, cstate = parse_collab_fields(row)
            cstate = dict(cstate)
            had_pending = cstate.get("pending_parallel") is not None
            if not enabled:
                cstate["pending_parallel"] = None
            updated = conn.execute(
                "UPDATE rooms SET auto_parallel_enabled=?, collab_state_json=?, version=version+1, updated_at=? "
                "WHERE id=? AND version=?",
                (1 if enabled else 0, dumps(cstate), now, room_id, row["version"]),
            )
            if updated.rowcount != 1:
                raise HubError(409, "room state changed concurrently; retry auto-parallel")
            self._audit(conn, room_id, "owner", "auto_parallel_changed", {
                "enabled": bool(enabled),
                "previous": bool(int(row.get("auto_parallel_enabled") or 0)),
                "collab_mode": _mode,
                "pending_parallel_cleared": bool(not enabled and had_pending),
            })
            room_obj = self._room_public_with_conn(conn, self._room_row(conn, room_id))
        await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        return {"room": room_obj, "auto_parallel_enabled": bool(enabled)}

    async def create_room(self, role: str, data: dict) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can create rooms")
        title = data.get("title")
        initial_prompt = data.get("initial_prompt")
        stop_criteria = data.get("stop_criteria", "")
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise HubError(422, "title must be a non-empty string (max 200 chars)")
        title = title.strip()
        if not isinstance(initial_prompt, str) or not initial_prompt.strip():
            raise HubError(422, "initial_prompt must be a non-empty string")
        if not isinstance(stop_criteria, str) or len(stop_criteria) > 5000:
            raise HubError(422, "stop_criteria must be a string (max 5000 chars)")
        room_type = data.get("room_type", "task")
        if room_type not in ("task", "chat"):
            raise HubError(422, "room_type must be 'task' or 'chat'")
        try:
            burst_limit = int(data.get("burst_limit", 2))
        except (TypeError, ValueError):
            raise HubError(422, "burst_limit must be an integer")
        if not (1 <= burst_limit <= 6):
            raise HubError(422, "burst_limit must be between 1 and 6")
        task_mode = data.get("task_mode", "discuss")
        if task_mode not in ("discuss", "code"):
            raise HubError(422, "task_mode must be 'discuss' or 'code'")
        raw_perm = data.get("permission_mode")
        if raw_perm is None:
            permission_mode = "read_only"
        else:
            if not isinstance(raw_perm, str) or raw_perm not in VALID_PERMISSION_MODES:
                raise HubError(422, f"permission_mode must be one of {VALID_PERMISSION_MODES}")
            permission_mode = raw_perm
        confirm_full_rw = bool(data.get("confirm_full_rw", False))
        if permission_mode == "full_rw" and not confirm_full_rw:
            raise HubError(422, "permission_mode='full_rw' requires explicit confirm_full_rw=true")
        if room_type == "chat":
            # Chat rooms are unbounded by design; max_turns is always normalized to 0.
            max_turns = 0
        else:
            try:
                max_turns = int(data.get("max_turns", 6))
            except (TypeError, ValueError):
                raise HubError(422, "max_turns must be an integer")
            if not (1 <= max_turns <= self.settings.max_turns_limit):
                raise HubError(422, f"max_turns must be between 1 and {self.settings.max_turns_limit}")
        default_timeout = self.settings.default_discuss_timeout if task_mode == "discuss" else self.settings.default_code_timeout
        raw_timeout = data.get("turn_timeout_sec")
        if raw_timeout is None:
            turn_timeout = default_timeout
        else:
            try:
                turn_timeout = int(raw_timeout)
            except (TypeError, ValueError):
                raise HubError(422, "turn_timeout_sec must be an integer")
            if not (1 <= turn_timeout <= 7200):
                raise HubError(422, "turn_timeout_sec must be between 1 and 7200")
        starter = data.get("starter", "xiaoyu")
        if starter not in AGENTS:
            raise HubError(422, "starter must be 'xiaoqi' or 'xiaoyu'")
        write_scope = data.get("write_scope", [])
        if not isinstance(write_scope, list) or not all(isinstance(x, str) for x in write_scope) or len(write_scope) > 50:
            raise HubError(422, "write_scope must be a list of up to 50 path strings")
        if permission_mode == "workspace_rw":
            if write_scope:
                write_scope = [self._prevalidate_scope_entry(item) for item in write_scope]
            else:
                write_scope = ["@workspace"]
        adapter_xiaoqi = data.get("adapter_xiaoqi", "manual")
        adapter_xiaoyu = data.get("adapter_xiaoyu", "headless")
        if ("xiaoqi", adapter_xiaoqi) not in self._adapters:
            raise HubError(422, f"adapter '{adapter_xiaoqi}' is not available for xiaoqi")
        if ("xiaoyu", adapter_xiaoyu) not in self._adapters:
            raise HubError(422, f"adapter '{adapter_xiaoyu}' is not available for xiaoyu")
        auto_start = bool(data.get("auto_start", False))
        content, refs, mentions = self._validate_content_and_refs(initial_prompt, data.get("refs", []), data.get("mentions", []))

        now = now_iso()
        initial_msg_id = uuid.uuid4().hex
        initial_burst_remaining = 0
        with self.db.transaction() as conn:
            room_id = self._next_room_id(conn, now)
            expanded_write_scope = self._expand_scope_tokens(room_id, write_scope)
            conn.execute(
                """INSERT INTO rooms(id,title,initial_prompt,room_type,status,task_mode,permission_mode,turn_timeout_sec,max_turns,turn_count,
                   burst_limit,burst_remaining,
                   stop_criteria,starter,active_speaker,next_speaker,last_agent_sender,expected_seq,write_scope_json,
                   adapter_xiaoqi,adapter_xiaoyu,summary_path,last_reason,adapter_state_json,
                   current_stage,stage_start_seq,stage_start_turn,paused_at_seq,last_consumed_owner_seq,
                   owner_question,owner_input_asker,version,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    room_id, title, content, room_type, "DRAFT", task_mode, permission_mode, turn_timeout, max_turns, 0,
                    burst_limit, initial_burst_remaining,
                    stop_criteria, starter, None, starter, None, 1, dumps(expanded_write_scope),
                    adapter_xiaoqi, adapter_xiaoyu, None, None, dumps({}),
                    1, 0, 0, None, 0, None, None, 1, now, now,
                ),
            )
            conn.execute(
                """INSERT INTO room_stages(room_id,stage,stop_criteria,start_seq,start_turn,
                   ready_msg_id,approved_msg_id,completed_at,created_at)
                   VALUES(?,1,?,0,0,NULL,NULL,NULL,?)""",
                (room_id, stop_criteria, now),
            )
            conn.execute(
                """INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (room_id, 1, initial_msg_id, "owner", dumps(mentions), "owner_cmd", None, 0, 1, content, dumps(refs), now),
            )
            if permission_mode == "workspace_rw" and expanded_write_scope:
                expires = (datetime.now().astimezone() + timedelta(seconds=86400)).isoformat(timespec="seconds")
                approval_id = uuid.uuid4().hex
                conn.execute(
                    "INSERT INTO approvals(id,room_id,scope_json,status,approved_by,expires_at,created_at) VALUES(?,?,?,?,?,?,?)",
                    (approval_id, room_id, dumps(expanded_write_scope), "approved", "owner", expires, now),
                )
                self._audit(conn, room_id, "owner", "permission_mode_initialized", {
                    "permission_mode": "workspace_rw", "approval_id": approval_id, "scope": expanded_write_scope,
                })
            elif permission_mode == "full_rw":
                self._audit(conn, room_id, "owner", "permission_mode_initialized", {
                    "permission_mode": "full_rw", "high_risk": True, "confirmed_by_owner": True,
                })
            self._audit(conn, room_id, "owner", "room_created", {
                "title": title, "max_turns": max_turns, "task_mode": task_mode, "permission_mode": permission_mode,
                "starter": starter, "room_type": room_type, "burst_limit": burst_limit,
                "adapter_xiaoqi": adapter_xiaoqi, "adapter_xiaoyu": adapter_xiaoyu,
            })
            self._audit(conn, room_id, "owner", "message_created", {"seq": 1, "kind": "owner_cmd"})
            init_row = _row_dict(conn.execute("SELECT * FROM messages WHERE room_id=? AND seq=1", (room_id,)).fetchone())
            room_row = self._room_row(conn, room_id)
            room_obj = self._room_public_with_conn(conn, room_row)
        initial_message = message_public(init_row)
        await self.events.broadcast(room_id, {"event": "message_created", "message": initial_message, "room": room_obj})
        await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        self._refresh_room_cache(room_id)
        if auto_start:
            started = await self.start_room("owner", room_id, starter=None)
            room_obj = started["room"]
        return {"room": room_obj, "initial_message": initial_message}

    async def start_room(self, role: str, room_id: str, starter: str | None = None) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can start rooms")
        self._check_not_deleting(room_id)
        if starter is not None and starter not in AGENTS:
            raise HubError(422, "starter must be 'xiaoqi' or 'xiaoyu'")
        now = now_iso()
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            status = row["status"]
            if status == "COMPLETED":
                raise HubError(409, "room already completed; call /new-stage to start a new stage")
            cur_turns = count_formal_turns_db(conn, room_id)
            was_paused = status in INTERRUPTED_STATUSES
            owner_replied_since_agent = self._owner_spoke_since_last_agent(conn, room_id)
            if self._is_chat_room(row):
                if status != "RUNNING":
                    if starter is not None:
                        target, budget = self._chat_wave_start(row, explicit_starter=starter)
                    elif status == "PAUSED_NEEDS_OWNER_INPUT" and row.get("owner_input_asker") in AGENTS:
                        target, budget = row["owner_input_asker"], int(row.get("burst_limit") or 2)
                    elif cur_turns == 0:
                        first = conn.execute(
                            "SELECT mentions_json FROM messages WHERE room_id=? AND seq=1", (room_id,)
                        ).fetchone()
                        init_mentions = loads(first["mentions_json"], []) if first is not None else []
                        target, budget = self._chat_wave_start(row, initial_mentions=init_mentions)
                    else:
                        target, budget = self._chat_wave_start(row)
                    conn.execute(
                        "UPDATE rooms SET status='RUNNING', next_speaker=?, active_speaker=NULL, burst_remaining=?, "
                        "last_reason=NULL, owner_question=NULL, owner_input_asker=NULL, "
                        "version=version+1, updated_at=? WHERE id=? AND version=?",
                        (target, budget, now, room_id, row["version"]),
                    )
                    self._audit(conn, room_id, "owner", "room_started", {
                        "from": status, "starter": target, "room_type": "chat", "burst_remaining": budget,
                    })
                    if was_paused:
                        self._audit(conn, room_id, "owner", "room_resumed", {
                            "from": status,
                            "resumed_at_seq": int(row["expected_seq"]),
                            "paused_at_seq": row.get("paused_at_seq"),
                            "next_speaker": target,
                        })
                elif row["active_speaker"] is None:
                    if row["next_speaker"] is None or (starter is not None and starter != row["next_speaker"]):
                        target, budget = self._chat_wave_start(row, explicit_starter=starter)
                        conn.execute(
                            "UPDATE rooms SET next_speaker=?, burst_remaining=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                            (target, budget, now, room_id, row["version"]),
                        )
                        self._audit(conn, room_id, "owner", "chat_wave_started", {
                            "starter": target, "burst_remaining": budget,
                        })
            else:
                _start_mode, _start_cstate = parse_collab_fields(row)
                if status != "RUNNING":
                    if _start_mode == "async_window" and self._async_resume_budget_blocks(conn, row):
                        raise HubError(409, "async_window budget insufficient for remaining agents + Closer; call /extend first")
                    if starter is not None:
                        target = starter
                    elif status == "PAUSED_NEEDS_OWNER_INPUT" and row.get("owner_input_asker") in AGENTS:
                        target = row["owner_input_asker"]
                    elif _start_cstate.get("awaiting_closer") is True and _start_cstate.get("closer") in AGENTS:
                        target = _start_cstate.get("closer")
                    else:
                        target = row["next_speaker"] or row["starter"]
                    if target not in AGENTS:
                        raise HubError(400, "no valid next_speaker for this room")
                    allow_same_as_last = (
                        status == "PAUSED_NEEDS_OWNER_INPUT" or owner_replied_since_agent
                        or (_start_cstate.get("awaiting_closer") is True and _start_cstate.get("closer") == target)
                    )
                    if (
                        _start_mode != "async_window"
                        and row["last_agent_sender"] and target == row["last_agent_sender"] and not allow_same_as_last
                    ):
                        raise HubError(409, "next_speaker cannot equal last_agent_sender")
                    if cur_turns >= int(row["max_turns"]):
                        raise HubError(409, "max_turns reached; call /extend before resuming")
                    conn.execute(
                        "UPDATE rooms SET status='RUNNING', next_speaker=?, active_speaker=NULL, last_reason=NULL, "
                        "owner_question=NULL, owner_input_asker=NULL, "
                        "version=version+1, updated_at=? WHERE id=? AND version=?",
                        (target, now, room_id, row["version"]),
                    )
                    self._audit(conn, room_id, "owner", "room_started", {"from": status, "starter": target})
                    if was_paused:
                        self._audit(conn, room_id, "owner", "room_resumed", {
                            "from": status,
                            "resumed_at_seq": int(row["expected_seq"]),
                            "paused_at_seq": row.get("paused_at_seq"),
                            "next_speaker": target,
                        })
                elif starter is not None and starter != row["next_speaker"] and row["active_speaker"] is None and _start_mode == "sync":
                    if row["last_agent_sender"] and starter == row["last_agent_sender"] and not owner_replied_since_agent:
                        raise HubError(409, "next_speaker cannot equal last_agent_sender")
                    conn.execute(
                        "UPDATE rooms SET next_speaker=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                        (starter, now, room_id, row["version"]),
                    )
            room_row = self._room_row(conn, room_id)
            room_obj = self._room_public_with_conn(conn, room_row)
        await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        self._ensure_dispatch(room_id)
        return {"room": self.get_room("owner", room_id)["room"]}

    async def extend_room(self, role: str, room_id: str, add_turns: int, auto_resume: bool = True) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can extend rooms")
        self._check_not_deleting(room_id)
        if not isinstance(add_turns, int) or not (1 <= add_turns <= 100):
            raise HubError(422, "add_turns must be an integer between 1 and 100")
        now = now_iso()
        resumed = False
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            if self._is_chat_room(row):
                raise HubError(409, "chat rooms have unlimited turns; /extend is not supported")
            if row["status"] == "COMPLETED":
                raise HubError(409, "cannot extend a completed room; call /new-stage instead")
            cur_turns = count_formal_turns_db(conn, room_id)
            new_max = int(row["max_turns"]) + add_turns
            _ext_mode, _ext_cstate = parse_collab_fields(row)
            new_status = row["status"]
            new_next = row["next_speaker"]
            new_reason = row["last_reason"]
            clear_owner_q = False
            if auto_resume and row["status"] in {"DRAFT"} | INTERRUPTED_STATUSES:
                if row["status"] == "PAUSED_NEEDS_OWNER_INPUT" and row.get("owner_input_asker") in AGENTS:
                    target = row["owner_input_asker"]
                elif _ext_cstate.get("awaiting_closer") is True and _ext_cstate.get("closer") in AGENTS:
                    target = _ext_cstate.get("closer")
                else:
                    target = row["next_speaker"] or row["starter"]
                if target not in AGENTS:
                    raise HubError(400, "no valid next_speaker to resume")
                allow_same = (
                    row["status"] == "PAUSED_NEEDS_OWNER_INPUT"
                    or self._owner_spoke_since_last_agent(conn, room_id)
                    or (_ext_cstate.get("awaiting_closer") is True and _ext_cstate.get("closer") == target)
                )
                if _ext_mode != "async_window" and row["last_agent_sender"] and target == row["last_agent_sender"] and not allow_same:
                    raise HubError(409, "next_speaker cannot equal last_agent_sender")
                if cur_turns >= new_max:
                    raise HubError(409, "turn_count already reached the extended max_turns")
                if _ext_mode == "async_window":
                    probe_row = dict(row)
                    probe_row["max_turns"] = new_max
                    if self._async_resume_budget_blocks(conn, probe_row):
                        raise HubError(409, "async_window budget insufficient for remaining agents + Closer")
                new_status = "RUNNING"
                new_next = target
                new_reason = None
                clear_owner_q = True
                resumed = True
            conn.execute(
                "UPDATE rooms SET max_turns=?, status=?, next_speaker=?, last_reason=?, "
                "owner_question=CASE WHEN ? THEN NULL ELSE owner_question END, "
                "owner_input_asker=CASE WHEN ? THEN NULL ELSE owner_input_asker END, "
                "active_speaker=CASE WHEN ? THEN NULL ELSE active_speaker END, "
                "version=version+1, updated_at=? WHERE id=? AND version=?",
                (new_max, new_status, new_next, new_reason, 1 if clear_owner_q else 0, 1 if clear_owner_q else 0, 1 if resumed else 0, now, room_id, row["version"]),
            )
            self._audit(conn, room_id, "owner", "room_extended", {
                "add_turns": add_turns, "max_turns": new_max, "auto_resume": bool(auto_resume), "resumed": resumed,
            })
            if resumed and row["status"] in INTERRUPTED_STATUSES:
                self._audit(conn, room_id, "owner", "room_resumed", {
                    "from": row["status"],
                    "resumed_at_seq": int(row["expected_seq"]),
                    "paused_at_seq": row.get("paused_at_seq"),
                    "next_speaker": new_next,
                })
            room_row = self._room_row(conn, room_id)
            room_obj = self._room_public_with_conn(conn, room_row)
        await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        if resumed:
            self._ensure_dispatch(room_id)
        return {"room": self.get_room("owner", room_id)["room"]}

    async def start_new_stage(
        self,
        role: str,
        room_id: str,
        *,
        add_turns: int = 6,
        stop_criteria: str | None = None,
        starter: str | None = None,
        auto_resume: bool = True,
    ) -> dict:
        """Explicitly open a new stage after completion/pause while keeping old dual-sign records immutable."""
        if role != "owner":
            raise HubError(403, "only owner can start a new stage")
        self._check_not_deleting(room_id)
        if not isinstance(add_turns, int) or not (1 <= add_turns <= 100):
            raise HubError(422, "add_turns must be an integer between 1 and 100")
        if starter is not None and starter not in AGENTS:
            raise HubError(422, "starter must be 'xiaoqi' or 'xiaoyu'")
        if stop_criteria is not None and (not isinstance(stop_criteria, str) or len(stop_criteria) > 5000):
            raise HubError(422, "stop_criteria must be a string (max 5000 chars)")
        now = now_iso()
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            if self._is_chat_room(row):
                raise HubError(409, "chat rooms do not use stages")
            if row["status"] == "RUNNING":
                raise HubError(409, "pause the room before starting a new stage")
            if row["status"] not in ({"COMPLETED"} | INTERRUPTED_STATUSES):
                raise HubError(409, f"cannot start a new stage from room status {row['status']}")
            cur_turns = count_formal_turns_db(conn, room_id)
            new_stage = int(row.get("current_stage") or 1) + 1
            new_max = max(int(row["max_turns"]), cur_turns) + add_turns
            new_stop = stop_criteria.strip() if isinstance(stop_criteria, str) and stop_criteria.strip() else row["stop_criteria"]
            target = starter if starter is not None else (row["starter"] if row["starter"] in AGENTS else "xiaoyu")
            sep_seq = int(row["expected_seq"]) + 1
            sep_msg_id = uuid.uuid4().hex
            sep_content = (
                f"--- 开启第 {new_stage} 阶段（追加 +{add_turns} 轮，总上限 {new_max} 轮；"
                f"本阶段目标：{new_stop or '延续讨论'}）---"
            )
            conn.execute(
                """INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (room_id, sep_seq, sep_msg_id, "system", dumps([]), "system", None, cur_turns, new_stage, sep_content, dumps([]), now),
            )
            conn.execute(
                """INSERT INTO room_stages(room_id,stage,stop_criteria,start_seq,start_turn,
                   ready_msg_id,approved_msg_id,completed_at,created_at)
                   VALUES(?,?,?,?,?,NULL,NULL,NULL,?)""",
                (room_id, new_stage, new_stop, sep_seq, cur_turns, now),
            )
            new_status = "RUNNING" if auto_resume else "PAUSED_BY_OWNER"
            conn.execute(
                "UPDATE rooms SET status=?, current_stage=?, stage_start_seq=?, stage_start_turn=?, "
                "stop_criteria=?, max_turns=?, turn_count=?, last_agent_sender=NULL, active_speaker=NULL, "
                "next_speaker=?, expected_seq=?, last_reason=NULL, owner_question=NULL, owner_input_asker=NULL, "
                "collab_mode='sync', collab_state_json='{}', "
                "version=version+1, updated_at=? WHERE id=? AND version=?",
                (new_status, new_stage, sep_seq, cur_turns, new_stop, new_max, cur_turns, target, sep_seq, now, room_id, row["version"]),
            )
            self._audit(conn, room_id, "owner", "stage_started", {
                "stage": new_stage, "add_turns": add_turns, "max_turns": new_max,
                "start_seq": sep_seq, "start_turn": cur_turns, "starter": target, "auto_resume": bool(auto_resume),
            })
            sep_row = _row_dict(conn.execute("SELECT * FROM messages WHERE room_id=? AND seq=?", (room_id, sep_seq)).fetchone())
            updated = self._room_row(conn, room_id)
            room_obj = self._room_public_with_conn(conn, updated)
        sep_msg = message_public(sep_row)
        await self.events.broadcast(room_id, {"event": "message_created", "message": sep_msg, "room": room_obj})
        await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        self._refresh_room_cache(room_id)
        if auto_resume:
            self._ensure_dispatch(room_id)
        return {"room": self.get_room("owner", room_id)["room"], "stage_message": sep_msg}

    def _mark_running_dispatches_aborted(self, conn, room_id: str, error: str) -> list[dict]:
        rows = [_row_dict(r) for r in conn.execute(
            "SELECT id, agent, turn_no, adapter FROM dispatches WHERE room_id=? AND status IN ('pending','running')",
            (room_id,),
        ).fetchall()]
        now = now_iso()
        for r in rows:
            conn.execute(
                "UPDATE dispatches SET status='aborted', finished_at=?, error=? WHERE id=? AND status IN ('pending','running')",
                (now, error, r["id"]),
            )
            self._audit(conn, room_id, "system", "dispatch_aborted", {"dispatch_id": r["id"], "agent": r["agent"], "reason": error})
        return rows

    async def _cancel_dispatch_rows(self, room_id: str, rows: list[dict]) -> None:
        if not rows:
            return
        ids = {r["id"] for r in rows}
        for r in rows:
            adapter = self._dispatch_adapters.get(r["id"])
            if adapter is not None:
                try:
                    await adapter.cancel(r["id"])
                except Exception:
                    pass
        tasks_to_wait: list[asyncio.Task] = []
        for _agent, did, task in self._slot_entries(room_id):
            if did in ids:
                if not task.done():
                    task.cancel()
                    tasks_to_wait.append(task)
                self._slot_drop(room_id, did)
        if tasks_to_wait:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks_to_wait, return_exceptions=True), timeout=3.0)
            except Exception:
                pass
        for r in rows:
            await self.events.broadcast(room_id, {
                "event": "dispatch_status", "room_id": room_id, "agent": r["agent"],
                "status": "aborted", "turn_no": r["turn_no"], "detail": "cancelled",
            })

    async def _interrupt_active_dispatch(self, room_id: str, reason: str) -> list[dict]:
        """Abort all in-flight automatic dispatches while keeping room RUNNING (sync/async)."""
        now = now_iso()
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            mode, cstate = parse_collab_fields(row)
            cstate = dict(cstate)
            has_active = bool(row["active_speaker"]) or bool(cstate.get("active_speakers")) or bool(self._room_has_inflight_slot(room_id))
            if row["status"] != "RUNNING" or not has_active:
                return []
            rows = self._mark_running_dispatches_aborted(conn, room_id, reason)
            if rows:
                cstate["active_speakers"] = []
                if reason == "owner_interjection":
                    cstate["awaiting_closer"] = False
                    cstate["pending_parallel"] = None
                conn.execute(
                    "UPDATE rooms SET active_speaker=NULL, collab_state_json=?, version=version+1, updated_at=? WHERE id=?",
                    (dumps(cstate), now, room_id),
                )
                self._audit(conn, room_id, "owner", "owner_interjection", {"reason": reason})
        if rows:
            await self._cancel_dispatch_rows(room_id, rows)
            await self.events.broadcast(room_id, {"event": "room_updated", "room": self.get_room("owner", room_id)["room"]})
        return rows

    async def pause_room(self, role: str, room_id: str, reason: str | None = None) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can pause rooms")
        self._check_not_deleting(room_id)
        now = now_iso()
        reason_text = reason or "paused by owner"
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            if row["status"] != "RUNNING":
                raise HubError(409, f"only RUNNING rooms can be paused (current status {row['status']})")
            rows = self._mark_running_dispatches_aborted(conn, room_id, "owner_pause")
            pause_anchor = self._compute_pause_anchor(conn, row, int(row["expected_seq"]))
            _mode, cstate = parse_collab_fields(row)
            cstate = dict(cstate)
            cstate["active_speakers"] = []
            cstate["pending_parallel"] = None
            conn.execute(
                "UPDATE rooms SET status='PAUSED_BY_OWNER', active_speaker=NULL, collab_state_json=?, last_reason=?, "
                "paused_at_seq=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                (dumps(cstate), reason_text, pause_anchor, now, room_id, row["version"]),
            )
            self._audit(conn, room_id, "owner", "room_paused", {"reason": reason_text, "paused_at_seq": pause_anchor})
        await self._cancel_dispatch_rows(room_id, rows)
        await self.events.broadcast(room_id, {"event": "room_updated", "room": self.get_room("owner", room_id)["room"]})
        await self.finalize_room(room_id)
        return {"room": self.get_room("owner", room_id)["room"]}

    async def stop_room(self, role: str, room_id: str, reason: str | None = None) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can stop rooms")
        self._check_not_deleting(room_id)
        with self.db.read() as conn:
            row = self._room_row(conn, room_id)
            reports = self._latest_report(conn, room_id)
            pub_row = self._room_public_with_conn(conn, row)
        if row["status"] == "COMPLETED":
            if reports is None:
                await self.finalize_room(room_id)
                reports = self.get_room("owner", room_id)["latest_report"]
            return {"room": pub_row, "report": reports}
        if row["status"] == "PAUSED_BY_OWNER" and reports is not None:
            return {"room": pub_row, "report": reports}
        now = now_iso()
        reason_text = reason or "stopped by owner"
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            rows = self._mark_running_dispatches_aborted(conn, room_id, "owner_stop")
            pause_anchor = self._compute_pause_anchor(conn, row, int(row["expected_seq"]))
            _mode, cstate = parse_collab_fields(row)
            cstate = dict(cstate)
            cstate["active_speakers"] = []
            cstate["pending_parallel"] = None
            conn.execute(
                "UPDATE rooms SET status='PAUSED_BY_OWNER', active_speaker=NULL, collab_state_json=?, last_reason=?, "
                "paused_at_seq=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                (dumps(cstate), reason_text, pause_anchor, now, room_id, row["version"]),
            )
            self._audit(conn, room_id, "owner", "room_stopped", {"reason": reason_text, "paused_at_seq": pause_anchor})
        await self._cancel_dispatch_rows(room_id, rows)
        await self.events.broadcast(room_id, {"event": "room_updated", "room": self.get_room("owner", room_id)["room"]})
        report = await self.finalize_room(room_id)
        return {"room": self.get_room("owner", room_id)["room"], "report": report}

    # ------------------------------------------------------------------
    # Explicit room deletion (Phase 3)
    # ------------------------------------------------------------------
    def _safe_delete_summary(self, room_id: str, recorded_path: Any) -> bool:
        if not ROOM_ID_RE.fullmatch(room_id):
            return False
        try:
            tasks_root = self.settings.tasks_dir.resolve()
            expected = (tasks_root / f"{room_id}_summary.md").resolve()
            raw = Path(str(recorded_path))
            if raw.is_symlink() or getattr(raw, "is_junction", lambda: False)():
                return False
            resolved = raw.resolve(strict=True)
            if resolved != expected or resolved.parent != tasks_root or resolved.name != f"{room_id}_summary.md":
                return False
            if not resolved.is_file():
                return False
            resolved.unlink()
            return True
        except (OSError, ValueError):
            self.log.warning("summary cleanup skipped for room %s", room_id)
            return False

    @staticmethod
    def _is_link_or_junction(path: Path) -> bool:
        try:
            return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())
        except OSError:
            return True

    def _deleted_workspaces_root(self) -> Path:
        base = self.settings.archive_dir or (self.settings.rooms_dir.parent / "archive")
        return base / DELETED_WORKSPACES_SUBDIR

    def _scan_dir_stats(
        self,
        root: Path,
        *,
        max_preview: int = 12,
        exclude_names: set[str] | None = None,
    ) -> tuple[int, int, list[str]]:
        excluded = exclude_names or set()
        file_count = 0
        total_bytes = 0
        preview: list[str] = []
        try:
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dp = Path(dirpath)
                # Never recurse into symlinks or junctions.
                dirnames[:] = sorted(d for d in dirnames if not self._is_link_or_junction(dp / d))
                for fname in sorted(filenames):
                    if dp == root and fname in excluded:
                        continue
                    fp = dp / fname
                    if self._is_link_or_junction(fp):
                        continue
                    try:
                        st = fp.stat()
                    except OSError:
                        continue
                    file_count += 1
                    total_bytes += int(st.st_size)
                    if len(preview) < max_preview:
                        try:
                            rel = fp.relative_to(root).as_posix()
                        except ValueError:
                            rel = fname
                        preview.append(rel)
        except OSError:
            pass
        return file_count, total_bytes, preview

    def _safe_archive_workspace(
        self,
        room_id: str,
        *,
        title: str = "",
        room_type: str = "task",
        summary_deleted: bool = False,
    ) -> tuple[bool, str | None, str | None]:
        if not ROOM_ID_RE.fullmatch(room_id):
            return False, None, "invalid room_id"
        try:
            rooms_root = self.settings.rooms_dir.resolve()
            target = rooms_root / room_id
            if self._is_link_or_junction(target):
                return False, None, "refusing to archive symlink or junction"
            if not target.exists() or not target.is_dir():
                return False, None, None
            resolved = target.resolve()
            if resolved.parent != rooms_root or resolved.name != room_id:
                return False, None, "workspace resolved outside rooms_dir"

            archive_root = self._deleted_workspaces_root()
            archive_root.mkdir(parents=True, exist_ok=True)
            archive_root_resolved = archive_root.resolve()
            ts = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M%S")
            archive_id = f"{room_id}_{ts}"
            suffix = 2
            while (archive_root_resolved / archive_id).exists():
                archive_id = f"{room_id}_{ts}-{suffix}"
                suffix += 1
            dest = archive_root_resolved / archive_id
            if dest.resolve(strict=False).parent != archive_root_resolved:
                return False, None, "archive destination outside deleted_workspaces"

            file_count, total_bytes, preview = self._scan_dir_stats(target)
            # Prefer atomic directory rename on same volume so a locked handle
            # never leaves a half-emptied workspace directory behind.
            try:
                target.rename(dest)
            except OSError as move_exc:
                if getattr(move_exc, "errno", None) == errno.EXDEV:
                    shutil.copytree(target, dest, symlinks=True)
                    shutil.rmtree(target)
                else:
                    raise

            meta = {
                "archive_id": archive_id,
                "room_id": room_id,
                "title": title or room_id,
                "room_type": room_type or "task",
                "archived_at": now_iso(),
                "original_path": str(resolved),
                "file_count": file_count,
                "total_bytes": total_bytes,
                "files_preview": preview,
                "summary_deleted_with_room": bool(summary_deleted),
            }
            try:
                atomic_write_text(dest / ARCHIVE_META_FILENAME, dumps(meta))
            except OSError as meta_exc:
                self.log.warning("archive metadata write skipped for %s: %s", archive_id, meta_exc)
            return True, archive_id, None
        except (OSError, ValueError) as exc:
            self.log.warning("workspace archive skipped for room %s: %s", room_id, exc)
            return False, None, str(exc)

    def _safe_delete_workspace(self, room_id: str) -> bool:
        """Deprecated wrapper kept for compatibility; archives instead of hard-deleting."""
        archived, _archive_id, _err = self._safe_archive_workspace(room_id)
        return archived

    def _deleted_room_meta_map(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        try:
            with self.db.read() as conn:
                rows = conn.execute(
                    "SELECT room_id, payload_json, created_at FROM audit_events "
                    "WHERE event_type='room_deleted' AND room_id IS NOT NULL ORDER BY id DESC"
                ).fetchall()
            for r in rows:
                rid = r["room_id"]
                if rid in out:
                    continue
                payload = loads(r["payload_json"], {})
                out[rid] = {
                    "title": str(payload.get("title") or rid),
                    "room_type": str(payload.get("room_type") or "task"),
                    "deleted_at": r["created_at"],
                }
        except Exception:
            pass
        return out

    def list_archived_workspaces(self, role: str) -> dict:
        if role not in ALL_AGENTS or role == "system":
            raise HubError(401, "authentication required")
        archive_root = self._deleted_workspaces_root()
        archives: list[dict[str, Any]] = []
        if archive_root.exists() and archive_root.is_dir() and not self._is_link_or_junction(archive_root):
            root_resolved = archive_root.resolve()
            for entry in sorted(archive_root.iterdir(), key=lambda p: p.name, reverse=True):
                if not entry.is_dir() or self._is_link_or_junction(entry):
                    continue
                aid = entry.name
                if not ARCHIVE_ID_RE.fullmatch(aid):
                    continue
                try:
                    resolved = entry.resolve(strict=True)
                    if resolved.parent != root_resolved:
                        continue
                except OSError:
                    continue
                meta_path = resolved / ARCHIVE_META_FILENAME
                meta: dict[str, Any] = {}
                if meta_path.is_file() and not self._is_link_or_junction(meta_path):
                    try:
                        meta = loads(meta_path.read_text(encoding="utf-8"), {})
                    except OSError:
                        meta = {}
                file_count, total_bytes, preview = self._scan_dir_stats(
                    resolved, exclude_names={ARCHIVE_META_FILENAME}
                )
                try:
                    mtime = datetime.fromtimestamp(resolved.stat().st_mtime, timezone(timedelta(hours=8))).isoformat(timespec="seconds")
                except OSError:
                    mtime = now_iso()
                room_id = str(meta.get("room_id") or aid.split("_", 1)[0])
                archives.append({
                    "archive_id": aid,
                    "room_id": room_id,
                    "title": str(meta.get("title") or room_id),
                    "room_type": str(meta.get("room_type") or "task"),
                    "archived_at": str(meta.get("archived_at") or mtime),
                    "original_path": str(meta.get("original_path") or (self.settings.rooms_dir / room_id)),
                    "archive_path": str(resolved),
                    "file_count": file_count,
                    "total_bytes": total_bytes,
                    "files_preview": preview,
                })
        archives.sort(key=lambda item: item["archived_at"], reverse=True)

        retained: list[dict[str, Any]] = []
        with self.db.read() as conn:
            active_ids = {r["id"] for r in conn.execute("SELECT id FROM rooms").fetchall()}
        deleted_meta = self._deleted_room_meta_map()
        if self.settings.rooms_dir.exists() and self.settings.rooms_dir.is_dir():
            rooms_root = self.settings.rooms_dir.resolve()
            for entry in sorted(self.settings.rooms_dir.iterdir(), key=lambda p: p.name, reverse=True):
                if not entry.is_dir() or self._is_link_or_junction(entry):
                    continue
                rid = entry.name
                if not ROOM_ID_RE.fullmatch(rid) or rid in active_ids:
                    continue
                try:
                    resolved = entry.resolve(strict=True)
                    if resolved.parent != rooms_root:
                        continue
                except OSError:
                    continue
                file_count, total_bytes, preview = self._scan_dir_stats(resolved)
                try:
                    mtime = datetime.fromtimestamp(resolved.stat().st_mtime, timezone(timedelta(hours=8))).isoformat(timespec="seconds")
                except OSError:
                    mtime = now_iso()
                info = deleted_meta.get(rid, {})
                retained.append({
                    "room_id": rid,
                    "title": str(info.get("title") or rid),
                    "room_type": str(info.get("room_type") or "task"),
                    "deleted_at": info.get("deleted_at"),
                    "modified_at": mtime,
                    "path": str(resolved),
                    "file_count": file_count,
                    "total_bytes": total_bytes,
                    "files_preview": preview,
                })

        return {
            "archive_root": str(archive_root.resolve(strict=False)),
            "archives": archives,
            "retained_workspaces": retained,
        }

    def archive_retained_workspace(self, role: str, room_id: str) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can archive workspaces")
        if not ROOM_ID_RE.fullmatch(room_id):
            raise HubError(400, "invalid room_id")
        with self.db.read() as conn:
            exists = conn.execute("SELECT 1 FROM rooms WHERE id=?", (room_id,)).fetchone()
        if exists:
            raise HubError(409, f"room {room_id} is still active; delete the room first before archiving its workspace")
        target = self.settings.rooms_dir / room_id
        if not target.exists() or not target.is_dir() or self._is_link_or_junction(target):
            raise HubError(404, f"retained workspace not found: {room_id}")
        info = self._deleted_room_meta_map().get(room_id, {})
        archived, archive_id, err = self._safe_archive_workspace(
            room_id,
            title=str(info.get("title") or room_id),
            room_type=str(info.get("room_type") or "task"),
        )
        if not archived or not archive_id:
            raise HubError(500, f"failed to archive workspace {room_id}: {err or 'unknown error'}")
        with self.db.transaction() as conn:
            self._audit(conn, room_id, "owner", "workspace_archived_manually", {"archive_id": archive_id})
        payload = self.list_archived_workspaces(role)
        match = next((item for item in payload["archives"] if item["archive_id"] == archive_id), None)
        return {"archived": True, "room_id": room_id, "archive_id": archive_id, "archive": match}

    def delete_archived_workspace(self, role: str, archive_id: str, *, confirm: bool = False) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can permanently delete archived workspaces")
        if not confirm:
            raise HubError(400, "explicit confirmation (confirm=true) is required to permanently delete an archived workspace")
        if not ARCHIVE_ID_RE.fullmatch(archive_id):
            raise HubError(400, "invalid archive_id")
        archive_root = self._deleted_workspaces_root()
        if not archive_root.exists() or not archive_root.is_dir() or self._is_link_or_junction(archive_root):
            raise HubError(404, f"archived workspace not found: {archive_id}")
        root_resolved = archive_root.resolve()
        target = archive_root / archive_id
        if self._is_link_or_junction(target):
            raise HubError(400, "refusing to delete symlink or junction")
        if not target.exists() or not target.is_dir():
            raise HubError(404, f"archived workspace not found: {archive_id}")
        resolved = target.resolve(strict=True)
        if resolved.parent != root_resolved or resolved.name != archive_id:
            raise HubError(400, "archive resolved outside deleted_workspaces")
        meta_path = resolved / ARCHIVE_META_FILENAME
        room_id = archive_id.split("_", 1)[0]
        if meta_path.is_file() and not self._is_link_or_junction(meta_path):
            try:
                meta = loads(meta_path.read_text(encoding="utf-8"), {})
                room_id = str(meta.get("room_id") or room_id)
            except OSError:
                pass
        _fc, freed_bytes, _prev = self._scan_dir_stats(resolved, exclude_names={ARCHIVE_META_FILENAME})
        try:
            shutil.rmtree(resolved)
        except OSError as exc:
            self.log.warning("archived workspace delete failed for %s: %s", archive_id, exc)
            raise HubError(500, f"failed to delete archived workspace {archive_id}: {exc}")
        with self.db.transaction() as conn:
            self._audit(conn, room_id, "owner", "archive_workspace_deleted", {
                "archive_id": archive_id,
                "freed_bytes": freed_bytes,
            })
        return {"deleted": True, "archive_id": archive_id, "room_id": room_id, "freed_bytes": freed_bytes}

    async def delete_room(
        self,
        role: str,
        room_id: str,
        *,
        force: bool = False,
        delete_summary: bool = False,
        delete_workspace: bool = False,
    ) -> dict:
        if role != "owner":
            raise HubError(403, "only owner can delete rooms")
        if room_id in self._deleting_rooms:
            raise HubError(409, f"room deletion already in progress: {room_id}")
        now = now_iso()
        with self.db.read() as conn:
            row = self._room_row(conn, room_id)
            inflight = int(conn.execute(
                "SELECT COUNT(*) AS n FROM dispatches WHERE room_id=? AND status IN ('pending','running')",
                (room_id,),
            ).fetchone()["n"])
        _del_mode, _del_state = parse_collab_fields(row)
        has_active_task = self._room_has_inflight_slot(room_id)
        has_inflight = (
            bool(row["active_speaker"]) or bool(_del_state.get("active_speakers"))
            or inflight > 0 or has_active_task
        )
        if has_inflight and not force:
            raise HubError(409, "room has an in-flight dispatch; pause/stop it first or retry with force=true")
        self._deleting_rooms.add(room_id)
        summary_deleted = False
        workspace_archived = False
        archive_id: str | None = None
        workspace_error: str | None = None
        try:
            async def _cancel_lingering() -> None:
                entries = self._slot_entries(room_id)
                if not entries:
                    return
                for _agent, did, _task in entries:
                    adapter = self._dispatch_adapters.get(did)
                    if adapter is not None:
                        try:
                            await adapter.cancel(did)
                        except Exception:
                            pass
                tasks = []
                for _agent, did, task in entries:
                    if not task.done():
                        task.cancel()
                        tasks.append(task)
                    self._slot_drop(room_id, did)
                if tasks:
                    try:
                        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=3.0)
                    except Exception:
                        pass

            if has_inflight:
                # Same stop-before-delete guard as pause/stop, but deliberately
                # NEVER calls finalize_room: a forced deletion must not create a
                # new report/summary while its files are about to be removed.
                with self.db.transaction() as conn:
                    row_cur = self._room_row(conn, room_id)
                    aborted_rows = self._mark_running_dispatches_aborted(conn, room_id, "room_deleted")
                    _m, cstate = parse_collab_fields(row_cur)
                    cstate = dict(cstate)
                    cstate["active_speakers"] = []
                    conn.execute(
                        "UPDATE rooms SET status='PAUSED_BY_OWNER', active_speaker=NULL, collab_state_json=?, next_speaker=NULL, "
                        "burst_remaining=0, last_reason=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                        (dumps(cstate), "deleting by owner", now, room_id, row_cur["version"]),
                    )
                    self._audit(conn, room_id, "owner", "room_deletion_started", {"force": bool(force)})
                await self._cancel_dispatch_rows(room_id, aborted_rows)
                await _cancel_lingering()
            else:
                await _cancel_lingering()

            # Snapshot + best-effort close BEFORE the cascade deletes adapter_state_json.
            await self._close_sessions_for_room(room_id, reason="room_deleted", persist=False, mark_invalidated=False)

            with self.db.transaction() as conn:
                row_del = self._room_row(conn, room_id)
                # FK-safe order; audit_events has no FK and is intentionally kept.
                conn.execute("DELETE FROM room_stages WHERE room_id=?", (room_id,))
                conn.execute("DELETE FROM room_agent_models WHERE room_id=?", (room_id,))
                conn.execute("DELETE FROM approvals WHERE room_id=?", (room_id,))
                conn.execute("DELETE FROM reports WHERE room_id=?", (room_id,))
                conn.execute("DELETE FROM messages WHERE room_id=?", (room_id,))
                conn.execute("DELETE FROM dispatches WHERE room_id=?", (room_id,))
                conn.execute("DELETE FROM rooms WHERE id=?", (room_id,))
                self._audit(conn, room_id, "owner", "room_deleted", {
                    "title": row_del["title"], "room_type": row_del.get("room_type", "task"),
                    "force": bool(force), "delete_summary_requested": bool(delete_summary),
                    "delete_workspace_requested": bool(delete_workspace),
                })
            # Broadcast only after the DB commit; never emit room events afterwards.
            await self.events.broadcast(room_id, {"event": "room_deleted", "room_id": room_id})
            await self.events.close_room(room_id)
            if delete_summary and row_del.get("summary_path"):
                summary_deleted = self._safe_delete_summary(room_id, row_del["summary_path"])
            self._delete_room_cache(room_id)
            if delete_workspace:
                workspace_archived, archive_id, workspace_error = self._safe_archive_workspace(
                    room_id,
                    title=str(row_del.get("title") or room_id),
                    room_type=str(row_del.get("room_type") or "task"),
                    summary_deleted=bool(summary_deleted),
                )
                with self.db.transaction() as conn:
                    self._audit(
                        conn,
                        room_id,
                        "owner",
                        "room_workspace_archived" if workspace_archived else "room_workspace_archive_failed",
                        {
                            "archive_id": archive_id,
                            "summary_deleted": bool(summary_deleted),
                            "error": workspace_error,
                        },
                    )
            result: dict[str, Any] = {
                "deleted": True,
                "room_id": room_id,
                "summary_deleted": bool(summary_deleted),
                "workspace_deleted": False,
                "workspace_archived": bool(workspace_archived),
                "archive_id": archive_id,
            }
            if workspace_error:
                result["workspace_error"] = workspace_error
            return result
        finally:
            self._deleting_rooms.discard(room_id)
            self._failure_reports.pop(room_id, None)

    # ------------------------------------------------------------------
    # Message API (owner + manual agents)
    # ------------------------------------------------------------------
    async def post_message(self, role: str, room_id: str, data: dict) -> dict:
        sender = role
        if sender not in ("owner", "xiaoqi", "xiaoyu"):
            raise HubError(401, "authentication required")
        self._check_not_deleting(room_id)
        kind = data.get("kind")
        if not isinstance(kind, str):
            raise HubError(422, "kind is required")
        content, refs, mentions = self._validate_content_and_refs(
            data.get("content"), data.get("refs", []), data.get("mentions", [])
        )
        reply_to = data.get("reply_to")
        if reply_to is not None and not isinstance(reply_to, str):
            raise HubError(422, "reply_to must be a string or null")
        expected_seq = data.get("expected_seq")
        if expected_seq is not None:
            try:
                expected_seq = int(expected_seq)
            except (TypeError, ValueError):
                raise HubError(422, "expected_seq must be an integer")
        next_speaker = data.get("next_speaker")
        if next_speaker is not None:
            if sender != "owner":
                raise HubError(403, "only owner may specify next_speaker")
            if next_speaker not in AGENTS:
                raise HubError(422, "next_speaker must be 'xiaoqi' or 'xiaoyu'")
        needs_owner_input = bool(data.get("needs_owner_input", False))
        raw_owner_q = data.get("owner_question")
        owner_question = (
            raw_owner_q.strip()[:500]
            if isinstance(raw_owner_q, str) and raw_owner_q.strip()
            else None
        )
        resume_after = bool(data.get("resume", False))
        parallel_spec_raw = data.get("parallel_spec")
        if resume_after and sender != "owner":
            raise HubError(403, "only owner may pass resume=true")

        if sender == "owner":
            # Pre-validate BEFORE interrupting an in-flight dispatch: a stale,
            # malformed or out-of-state owner request must never kill a healthy turn.
            with self.db.read() as conn:
                pre = self._room_row(conn, room_id)
                pre_status = pre["status"]
                if pre_status != "RUNNING" and pre_status not in OWNER_POSTABLE_PAUSED_STATUSES:
                    raise HubError(
                        409,
                        f"owner messages cannot be posted in room status {pre_status}",
                    )
                if expected_seq is not None and expected_seq != int(pre["expected_seq"]):
                    raise HubError(409, f"expected_seq mismatch: current expected_seq is {pre['expected_seq']}")
                self._validate_message_fields(
                    conn, room_id, "owner", kind, reply_to, current_stage=int(pre.get("current_stage") or 1)
                )
                if self._is_chat_room(pre) and next_speaker is not None:
                    raise HubError(400, "next_speaker override is not allowed in chat rooms; use mentions")
                pre_is_paused = pre_status in OWNER_POSTABLE_PAUSED_STATUSES
                if resume_after and pre_status == "COMPLETED":
                    raise HubError(409, "completed room requires /new-stage before resuming")
                if resume_after and not self._is_chat_room(pre):
                    if count_formal_turns_db(conn, room_id) >= int(pre["max_turns"]):
                        raise HubError(409, "max_turns reached; call /extend before resuming")
                    if self._async_resume_budget_blocks(conn, pre):
                        raise HubError(409, "async_window budget insufficient for remaining agents + Closer; call /extend first")
            now = now_iso()
            should_dispatch = False
            should_finalize = False
            aborted_rows: list[dict] = []
            with self.db.transaction() as conn:
                row = self._room_row(conn, room_id)
                cur_status = row["status"]
                if cur_status != "RUNNING" and cur_status not in OWNER_POSTABLE_PAUSED_STATUSES:
                    raise HubError(409, f"owner messages cannot be posted in room status {cur_status}")
                if expected_seq is not None and expected_seq != int(row["expected_seq"]):
                    raise HubError(409, f"expected_seq mismatch: current expected_seq is {row['expected_seq']}")
                cur_stage = int(row.get("current_stage") or 1)
                self._validate_message_fields(conn, room_id, sender, kind, reply_to, current_stage=cur_stage)
                if self._is_chat_room(row) and next_speaker is not None:
                    raise HubError(400, "next_speaker override is not allowed in chat rooms; use mentions")
                cur_turns = count_formal_turns_db(conn, room_id)
                seq = int(row["expected_seq"]) + 1
                msg_id = uuid.uuid4().hex
                is_paused_post = cur_status in OWNER_POSTABLE_PAUSED_STATUSES
                collab_mode, cstate = parse_collab_fields(row)
                cstate = dict(cstate)
                # Any owner message (running or paused) invalidates a pending parallel-ready proposal.
                pending_parallel_cleared = cstate.get("pending_parallel") is not None
                cstate["pending_parallel"] = None
                # Owner interjection in a RUNNING room aborts all in-flight slots atomically
                # (preserving arrived progress) and clears the awaiting_closer authorization.
                if cur_status == "RUNNING":
                    aborted_rows = self._mark_running_dispatches_aborted(conn, room_id, "owner_interjection")
                    if aborted_rows or row["active_speaker"] or cstate.get("active_speakers"):
                        cstate["active_speakers"] = []
                        cstate["awaiting_closer"] = False
                        self._audit(conn, room_id, "owner", "owner_interjection", {
                            "reason": "owner_interjection", "aborted": len(aborted_rows),
                        })
                else:
                    cstate["active_speakers"] = []
                    cstate["awaiting_closer"] = False
                if is_paused_post:
                    if resume_after:
                        if cur_status == "COMPLETED":
                            raise HubError(409, "completed room requires /new-stage before resuming")
                        if not self._is_chat_room(row) and cur_turns >= int(row["max_turns"]):
                            raise HubError(409, "max_turns reached; call /extend before resuming")
                        if not self._is_chat_room(row) and self._async_resume_budget_blocks(conn, row):
                            raise HubError(409, "async_window budget insufficient for remaining agents + Closer; call /extend first")
                        if self._is_chat_room(row):
                            new_next, new_remaining = self._chat_wave_start(row, mentions=mentions)
                        else:
                            new_next = (
                                next_speaker
                                or (row.get("owner_input_asker") if cur_status == "PAUSED_NEEDS_OWNER_INPUT" else None)
                                or row["next_speaker"]
                                or row["starter"]
                            )
                            new_remaining = int(row["burst_remaining"] or 0)
                        new_status = "RUNNING"
                        new_reason = None
                        new_owner_q = None
                        new_asker = None
                        should_dispatch = True
                    else:
                        new_status = cur_status
                        new_reason = row["last_reason"]
                        new_next = next_speaker if next_speaker is not None else row["next_speaker"]
                        new_remaining = int(row["burst_remaining"] or 0)
                        new_owner_q = row.get("owner_question")
                        new_asker = row.get("owner_input_asker")
                        should_dispatch = False
                elif self._is_chat_room(row):
                    # Every owner message starts a brand-new wave (any old in-flight
                    # turn was already cancelled above); chat never hits PAUSED_LIMIT.
                    new_next, new_remaining = self._chat_wave_start(row, mentions=mentions)
                    new_status = "RUNNING"
                    new_reason = row["last_reason"]
                    new_owner_q = None
                    new_asker = None
                    should_dispatch = True
                else:
                    new_next = next_speaker if next_speaker is not None else row["next_speaker"]
                    new_remaining = int(row["burst_remaining"] or 0)
                    new_owner_q = None
                    new_asker = None
                    if cur_turns >= int(row["max_turns"]):
                        new_status = "PAUSED_LIMIT"
                        new_reason = f"max_turns ({row['max_turns']}) reached before dual-sign completion"
                        should_finalize = True
                    else:
                        new_status = "RUNNING"
                        new_reason = row["last_reason"]
                        should_dispatch = True
                # Owner messages NEVER increment turn_count!
                conn.execute(
                    """INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (room_id, seq, msg_id, "owner", dumps(mentions), kind, reply_to, cur_turns, cur_stage, content, dumps(refs), now),
                )
                # Ensure paused_at_seq is set if posting while paused and not yet anchored.
                new_paused_seq = row.get("paused_at_seq")
                if is_paused_post and new_paused_seq is None:
                    new_paused_seq = int(row["expected_seq"])
                conn.execute(
                    "UPDATE rooms SET status=?, last_reason=?, expected_seq=?, next_speaker=?, active_speaker=NULL, collab_state_json=?, "
                    "turn_count=?, burst_remaining=?, paused_at_seq=?, owner_question=?, owner_input_asker=?, "
                    "version=version+1, updated_at=? WHERE id=? AND version=?",
                    (
                        new_status, new_reason, seq, new_next, dumps(cstate), cur_turns, new_remaining,
                        new_paused_seq, new_owner_q, new_asker, now, room_id, row["version"],
                    ),
                )
                self._audit(conn, room_id, "owner", "owner_message_while_paused" if is_paused_post else "message_created", {
                    "seq": seq, "kind": kind, "next_speaker": new_next, "burst_remaining": new_remaining,
                    "paused_post": is_paused_post, "resumed": bool(is_paused_post and resume_after),
                    "pending_parallel_cleared": pending_parallel_cleared,
                })
                if is_paused_post and resume_after:
                    self._audit(conn, room_id, "owner", "room_resumed", {
                        "from": cur_status,
                        "resumed_at_seq": seq,
                        "paused_at_seq": new_paused_seq,
                        "next_speaker": new_next,
                        "via": "send_and_resume",
                    })
                msg_row = _row_dict(conn.execute("SELECT * FROM messages WHERE room_id=? AND seq=?", (room_id, seq)).fetchone())
                room_row = self._room_row(conn, room_id)
                room_obj = self._room_public_with_conn(conn, room_row)
            msg_obj = message_public(msg_row)
            if aborted_rows:
                await self._cancel_dispatch_rows(room_id, aborted_rows)
            await self.events.broadcast(room_id, {"event": "message_created", "message": msg_obj, "room": room_obj})
            await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
            self._refresh_room_cache(room_id)
            if should_finalize:
                await self.finalize_room(room_id)
            elif should_dispatch:
                self._ensure_dispatch(room_id)
            return {"message": msg_obj, "room": self.get_room("owner", room_id)["room"]}

        # Manual agent message path.
        if sender != "owner" and kind == "approved_done" and not needs_owner_input:
            with self.db.read() as conn:
                pre_room = self._room_row(conn, room_id)
                pre_is_chat = self._is_chat_room(pre_room)
                pre_mode, _pre_state = parse_collab_fields(pre_room)
            if not pre_is_chat and pre_mode != "async_window":
                pre_gate = check_closing_stale_gate(self.settings.rooms_dir / room_id / "workspace")
                if not pre_gate.ok:
                    self._record_blocked_gate_audit(room_id, sender, pre_gate)
                    raise HubError(409, self._gate_block_detail(pre_gate))
        now = now_iso()
        with self.db.transaction() as conn:
            row = self._room_row(conn, room_id)
            if row["status"] != "RUNNING":
                raise HubError(409, f"messages can only be posted while room is RUNNING (current status {row['status']})")
            if expected_seq is not None and expected_seq != int(row["expected_seq"]):
                raise HubError(409, f"expected_seq mismatch: current expected_seq is {row['expected_seq']}")
            is_chat = self._is_chat_room(row)
            cur_stage = int(row.get("current_stage") or 1)
            collab_mode, cstate_raw = parse_collab_fields(row)
            cstate = dict(cstate_raw)
            if collab_mode == "async_window":
                raise HubError(409, "manual agent posts are not supported during async_window")
            effective_kind = kind
            effective_reply_to = reply_to
            parallel_spec_norm: dict[str, Any] | None = None
            manual_auto_open: dict[str, Any] | None = None
            manual_open_info: dict[str, Any] | None = None
            manual_sys_row: dict[str, Any] | None = None
            manual_created: list[tuple[str, str, str, BaseAdapter]] = []
            if is_chat:
                # Chat rooms never complete/dual-sign; normalize stray control kinds.
                if effective_kind == "ready_to_finish":
                    effective_kind, effective_reply_to = "chat", None
                elif effective_kind == "approved_done":
                    effective_kind, effective_reply_to = "review", None
                elif effective_kind == "ready_to_parallel":
                    effective_kind, effective_reply_to = "chat", None
                elif effective_kind == "approve_parallel":
                    effective_kind, effective_reply_to = "review", None
            # Fail-safe mutual exclusion: needs_owner_input cannot complete or dual-sign.
            if needs_owner_input and effective_kind in (
                "ready_to_finish", "approved_done", "ready_to_parallel", "approve_parallel"
            ):
                effective_kind = (
                    "proposal"
                    if effective_kind in ("ready_to_finish", "ready_to_parallel")
                    else "review"
                )
                effective_reply_to = None
            if effective_kind == "ready_to_parallel":
                ok, _code, detail = self._parallel_ready_check(row, cstate)
                if not ok:
                    raise HubError(409, detail)
                parallel_spec_norm = self._normalize_parallel_spec(parallel_spec_raw)
            elif effective_kind == "approve_parallel":
                pre_turns = count_formal_turns_db(conn, room_id)
                ok, _code, detail, spec, _target = self._parallel_approval_check(
                    conn, row, cstate, sender, effective_reply_to, cur_stage,
                    pre_turns + 1, self.settings.rooms_dir / room_id / "workspace",
                )
                if not ok or spec is None:
                    raise HubError(409, detail or "auto-parallel approval rejected")
                manual_auto_open = {"spec": spec, "ready_msg_id": effective_reply_to}
            # Semantic dual-sign checks first so a self-approval attempt gets an explicit 4xx.
            self._validate_message_fields(
                conn, room_id, sender, effective_kind, effective_reply_to, current_stage=cur_stage
            )
            owner_intervened = self._owner_spoke_since_last_agent(conn, room_id)
            if not is_chat and row["last_agent_sender"] == sender and not owner_intervened:
                raise HubError(409, "same agent cannot speak twice consecutively (last_agent_sender)")
            if row["active_speaker"] is not None:
                raise HubError(409, "an automatic dispatch is currently in progress")
            if row["next_speaker"] != sender:
                raise HubError(409, f"not your turn: next_speaker is {row['next_speaker']}")
            adapter_name = self._adapter_name(row, sender)
            if adapter_name != "manual":
                raise HubError(409, f"agent {sender} is driven by automatic adapter '{adapter_name}', not manual posting")
            cur_turns = count_formal_turns_db(conn, room_id)
            if not is_chat and cur_turns >= int(row["max_turns"]):
                raise HubError(409, "max_turns reached; call /extend before another agent turn")
            seq = int(row["expected_seq"]) + 1
            msg_id = uuid.uuid4().hex
            provisional_turn = cur_turns + 1
            conn.execute(
                """INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (room_id, seq, msg_id, sender, dumps(mentions), effective_kind, effective_reply_to, provisional_turn, cur_stage, content, dumps(refs), now),
            )
            new_turn = count_formal_turns_db(conn, room_id)
            other = other_agent(sender)
            new_paused_seq = None
            new_owner_q = None
            new_asker = None
            if needs_owner_input:
                new_remaining = 0 if is_chat else int(row["burst_remaining"] or 0)
                new_status = "PAUSED_NEEDS_OWNER_INPUT"
                new_next = sender
                new_reason = f"waiting for owner input ({sender})"
                new_paused_seq = seq
                new_owner_q = owner_question or content[:160]
                new_asker = sender
            elif is_chat:
                new_remaining = max(0, int(row["burst_remaining"] or 0) - 1)
                new_status = "RUNNING"
                new_next = other if new_remaining > 0 else None
                new_reason = row["last_reason"] if row["status"] == "RUNNING" else None
            else:
                new_remaining = int(row["burst_remaining"] or 0)
                if effective_kind == "approved_done":
                    new_status = "COMPLETED"
                    new_next = None
                    new_reason = None
                    new_paused_seq = seq
                    conn.execute(
                        "UPDATE room_stages SET ready_msg_id=?, approved_msg_id=?, completed_at=? "
                        "WHERE room_id=? AND stage=?",
                        (effective_reply_to, msg_id, now, room_id, cur_stage),
                    )
                elif manual_auto_open is not None:
                    state_for_binding = self._safe_adapter_state(row.get("adapter_state_json"))
                    manual_open_info = self._open_auto_parallel_window_locked(
                        conn, row, cstate, sender, msg_id, seq, new_turn, cur_stage,
                        manual_auto_open["spec"], str(manual_auto_open["ready_msg_id"]),
                        now, state_for_binding, source="manual_post",
                    )
                    cstate = manual_open_info["cstate"]
                    manual_sys_row = manual_open_info["sys_row"]
                    manual_created = manual_open_info["created"]
                    new_status = "RUNNING"
                    new_next = other
                    new_reason = row["last_reason"] if row["status"] == "RUNNING" else None
                    new_paused_seq = None
                elif new_turn >= int(row["max_turns"]):
                    new_status = "PAUSED_LIMIT"
                    new_next = other
                    new_reason = f"max_turns ({row['max_turns']}) reached before dual-sign completion"
                    new_paused_seq = seq
                else:
                    new_status = "RUNNING"
                    new_next = other
                    new_reason = row["last_reason"] if row["status"] == "RUNNING" else None
            if manual_open_info is None:
                cstate["active_speakers"] = []
                if cstate.get("awaiting_closer") is True and cstate.get("closer") == sender and not needs_owner_input:
                    cstate["awaiting_closer"] = False
                if effective_kind == "ready_to_parallel":
                    cstate["pending_parallel"] = {
                        "ready_msg_id": msg_id,
                        "sender": sender,
                        "seq": seq,
                        "stage": cur_stage,
                        "spec": parallel_spec_norm or self._normalize_parallel_spec(None),
                    }
                else:
                    cstate["pending_parallel"] = None
                if effective_kind == "ready_to_finish":
                    try:
                        obs = validate_room_workspace(self.settings.rooms_dir / room_id / "workspace")
                        cstate = self._merge_gate_into_state(cstate, obs)
                    except Exception:
                        pass
            collab_mode_out = "async_window" if manual_open_info is not None else collab_mode
            expected_seq_out = int(manual_open_info["sys_seq"]) if manual_open_info is not None else seq
            new_last_consumed = expected_seq_out
            conn.execute(
                "UPDATE rooms SET status=?, turn_count=?, last_agent_sender=?, active_speaker=NULL, next_speaker=?, "
                "burst_remaining=?, expected_seq=?, last_reason=?, paused_at_seq=?, last_consumed_owner_seq=?, "
                "owner_question=?, owner_input_asker=?, collab_mode=?, collab_state_json=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                (
                    new_status, new_turn, sender, new_next, new_remaining, expected_seq_out, new_reason,
                    new_paused_seq, new_last_consumed, new_owner_q, new_asker, collab_mode_out, dumps(cstate),
                    now, room_id, row["version"],
                ),
            )
            self._audit(conn, room_id, sender, "message_created", {
                "seq": seq, "kind": effective_kind, "turn_no": new_turn, "stage": cur_stage,
                "needs_owner_input": needs_owner_input,
            })
            if needs_owner_input:
                self._audit(conn, room_id, sender, "room_paused_needs_owner_input", {
                    "seq": seq, "asker": sender, "owner_question": new_owner_q,
                })
            msg_row = _row_dict(conn.execute("SELECT * FROM messages WHERE room_id=? AND seq=?", (room_id, seq)).fetchone())
            room_row = self._room_row(conn, room_id)
            room_obj = self._room_public_with_conn(conn, room_row)
        msg_obj = message_public(msg_row)
        manual_sys_msg = message_public(manual_sys_row) if manual_sys_row is not None else None
        self._failure_reports.pop(room_id, None)
        if manual_created:
            self._spawn_created_dispatches(room_id, manual_created)
        await self.events.broadcast(room_id, {"event": "message_created", "message": msg_obj, "room": room_obj})
        if manual_sys_msg is not None:
            await self.events.broadcast(room_id, {"event": "message_created", "message": manual_sys_msg, "room": room_obj})
        if manual_open_info is not None:
            await self.events.broadcast(room_id, {
                "event": "collab_mode_changed", "room_id": room_id,
                "collab_mode": "async_window",
                "window_id": manual_open_info["window_id"],
                "barrier_id": manual_open_info["barrier_id"],
                "closer": None, "cancelled_dispatches": 0, "room": room_obj,
            })
        await self.events.broadcast(room_id, {"event": "room_updated", "room": room_obj})
        self._refresh_room_cache(room_id)
        if new_status in ("COMPLETED", "PAUSED_LIMIT"):
            await self.finalize_room(room_id)
        elif manual_open_info is None and new_status == "RUNNING":
            self._ensure_dispatch(room_id)
        return {"message": msg_obj, "room": self.get_room("owner", room_id)["room"]}

    # ------------------------------------------------------------------
    # Outbox dispatch
    # ------------------------------------------------------------------
    def _ensure_dispatch(self, room_id: str) -> str | None:
        if self._stopping or room_id in self._deleting_rooms:
            return None
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return None
        now = now_iso()
        created: list[tuple[str, str, str, BaseAdapter]] = []
        with self.db.transaction() as conn:
            try:
                row = self._room_row(conn, room_id)
            except HubError as exc:
                if exc.status_code == 404:
                    return None
                raise
            if room_id in self._deleting_rooms:
                return None
            if row["status"] != "RUNNING":
                return None
            is_chat = self._is_chat_room(row)
            collab_mode, cstate = parse_collab_fields(row)
            cstate = dict(cstate)
            cur_turns = count_formal_turns_db(conn, room_id)
            next_turn_no = cur_turns + 1
            if collab_mode == "async_window":
                if is_chat:
                    return None
                required = [a for a in (cstate.get("required_agents") or []) if a in AGENTS]
                if not required or cstate.get("awaiting_closer") is True:
                    return None
                window_id = cstate.get("window_id")
                if not isinstance(window_id, str) or not window_id:
                    return None
                arrived = cstate.get("arrived") if isinstance(cstate.get("arrived"), dict) else {}
                db_active_rows = conn.execute(
                    "SELECT DISTINCT agent FROM dispatches WHERE room_id=? AND window_id=? AND status IN ('pending','running')",
                    (room_id, window_id),
                ).fetchall()
                db_active = {str(r["agent"]) for r in db_active_rows if str(r["agent"]) in AGENTS}
                pending = [
                    a for a in required
                    if a not in arrived and a not in db_active and self._adapter_name(row, a) != "manual"
                ]
                if not pending:
                    desired = sorted(db_active)
                    current = sorted({a for a in (cstate.get("active_speakers") or []) if a in AGENTS})
                    if desired != current:
                        cstate["active_speakers"] = desired
                        conn.execute(
                            "UPDATE rooms SET active_speaker=NULL, collab_state_json=?, version=version+1, updated_at=? "
                            "WHERE id=? AND status='RUNNING' AND version=?",
                            (dumps(cstate), now, room_id, row["version"]),
                        )
                    return None
                remaining = int(row["max_turns"]) - cur_turns
                if remaining < len(pending) + 1:
                    self.log.warning("async_window budget guard skipped dispatch for room %s (remaining=%s pending=%s)", room_id, remaining, len(pending))
                    return None
                for target in pending:
                    adapter_name = self._adapter_name(row, target)
                    adapter = self._resolve_adapter(target, adapter_name)
                    binding = self._resolve_agent_session_binding(row, target)
                    dispatch_id = uuid.uuid4().hex
                    conn.execute(
                        """INSERT INTO dispatches(id,room_id,turn_no,agent,adapter,trigger_session_id,expected_seq,window_id,idempotency_key,
                           status,runtime_backend,started_at,finished_at,error,result_msg_id,created_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            dispatch_id, room_id, next_turn_no, target, adapter_name, binding["trigger_session_id"],
                            int(row["expected_seq"]), window_id, uuid.uuid4().hex, "pending", None, None, None, None, None, now,
                        ),
                    )
                    self._audit(conn, room_id, "system", "dispatch_created", {
                        "dispatch_id": dispatch_id, "agent": target, "adapter": adapter_name,
                        "turn_no": next_turn_no, "window_id": window_id,
                    })
                    created.append((dispatch_id, target, adapter_name, adapter))
                cstate["active_speakers"] = sorted(db_active | set(pending))
                updated = conn.execute(
                    "UPDATE rooms SET active_speaker=NULL, collab_state_json=?, version=version+1, updated_at=? "
                    "WHERE id=? AND status='RUNNING' AND version=?",
                    (dumps(cstate), now, room_id, row["version"]),
                )
                if updated.rowcount != 1:
                    return None
            else:
                if row["active_speaker"] is not None or self._room_has_inflight_slot(room_id):
                    return None
                target = row["next_speaker"]
                if target not in AGENTS:
                    return None
                if is_chat and int(row["burst_remaining"] or 0) <= 0:
                    return None
                owner_intervened = self._owner_spoke_since_last_agent(conn, room_id)
                awaiting_closer = cstate.get("awaiting_closer") is True and cstate.get("closer") == target
                sync_once = cstate.get("sync_dispatch_once") is True and target == row["next_speaker"]
                if not is_chat and target == row["last_agent_sender"] and not owner_intervened and not awaiting_closer and not sync_once:
                    self.log.error("refusing self-consecutive dispatch for room %s agent %s", room_id, target)
                    return None
                if not is_chat and cur_turns >= int(row["max_turns"]):
                    return None
                adapter_name = self._adapter_name(row, target)
                if adapter_name == "manual":
                    return None
                adapter = self._resolve_adapter(target, adapter_name)
                dispatch_id = uuid.uuid4().hex
                binding = self._resolve_agent_session_binding(row, target)
                cstate["active_speakers"] = [target]
                cstate.pop("sync_dispatch_once", None)
                updated = conn.execute(
                    "UPDATE rooms SET active_speaker=?, collab_state_json=?, version=version+1, updated_at=? "
                    "WHERE id=? AND status='RUNNING' AND active_speaker IS NULL AND version=?",
                    (target, dumps(cstate), now, room_id, row["version"]),
                )
                if updated.rowcount != 1:
                    return None
                conn.execute(
                    """INSERT INTO dispatches(id,room_id,turn_no,agent,adapter,trigger_session_id,expected_seq,window_id,idempotency_key,
                       status,runtime_backend,started_at,finished_at,error,result_msg_id,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        dispatch_id, room_id, next_turn_no, target, adapter_name, binding["trigger_session_id"],
                        int(row["expected_seq"]), None, uuid.uuid4().hex, "pending", None, None, None, None, None, now,
                    ),
                )
                self._audit(conn, room_id, "system", "dispatch_created", {
                    "dispatch_id": dispatch_id, "agent": target, "adapter": adapter_name, "turn_no": next_turn_no,
                })
                created.append((dispatch_id, target, adapter_name, adapter))
        if not created:
            return None
        return self._spawn_created_dispatches(room_id, created)

    def _spawn_created_dispatches(
        self, room_id: str, created: list[tuple[str, str, str, BaseAdapter]]
    ) -> str | None:
        if not created:
            return None
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return None
        first_id: str | None = None
        for dispatch_id, agent, _adapter_name, adapter in created:
            task = asyncio.create_task(
                self._run_dispatch(dispatch_id), name=f"coral-dispatch:{room_id}:{agent}:{dispatch_id[:8]}"
            )
            self._slot_put(room_id, agent, dispatch_id, task)
            self._dispatch_adapters[dispatch_id] = adapter
            task.add_done_callback(lambda t, rid=room_id, did=dispatch_id: self._on_task_done(rid, did, t))
            if first_id is None:
                first_id = dispatch_id
        return first_id

    def _on_task_done(self, room_id: str, dispatch_id: str, task: asyncio.Task) -> None:
        self._slot_drop(room_id, dispatch_id)
        self._dispatch_adapters.pop(dispatch_id, None)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except asyncio.CancelledError:
            return
        if exc is not None:
            self.log.error("dispatch task failed: %s", self._redact_secrets(exc))

    def _mark_dispatch_aborted_sync(self, dispatch_id: str, error: str) -> None:
        try:
            with self.db.transaction() as conn:
                row = conn.execute("SELECT * FROM dispatches WHERE id=?", (dispatch_id,)).fetchone()
                if row is None:
                    return
                if row["status"] in ("pending", "running"):
                    conn.execute(
                        "UPDATE dispatches SET status='aborted', finished_at=?, error=? WHERE id=? AND status IN ('pending','running')",
                        (now_iso(), error, dispatch_id),
                    )
                    self._audit(conn, row["room_id"], "system", "dispatch_aborted", {"dispatch_id": dispatch_id, "reason": error})
        except Exception:
            pass

    async def _run_dispatch(self, dispatch_id: str) -> None:
        room_id: str | None = None
        continue_dispatch = False
        try:
            now = now_iso()
            with self.db.transaction() as conn:
                drow = _row_dict(conn.execute("SELECT * FROM dispatches WHERE id=?", (dispatch_id,)).fetchone())
                if drow is None:
                    return
                room_id = drow["room_id"]
                if room_id in self._deleting_rooms:
                    return
                try:
                    room_row = self._room_row(conn, room_id)
                except HubError as exc:
                    if exc.status_code == 404:
                        return
                    raise
                if drow["status"] != "pending" or room_row["status"] != "RUNNING":
                    return
                _run_mode, _run_cstate = parse_collab_fields(room_row)
                if drow.get("window_id"):
                    if (
                        _run_mode != "async_window"
                        or _run_cstate.get("window_id") != drow["window_id"]
                        or drow["agent"] not in (_run_cstate.get("active_speakers") or [])
                    ):
                        conn.execute(
                            "UPDATE dispatches SET status='aborted', finished_at=?, error=? WHERE id=? AND status='pending'",
                            (now, "stale async window before dispatch start", dispatch_id),
                        )
                        return
                elif room_row["active_speaker"] != drow["agent"]:
                    conn.execute(
                        "UPDATE dispatches SET status='aborted', finished_at=?, error=? WHERE id=? AND status='pending'",
                        (now, "stale sync active_speaker before dispatch start", dispatch_id),
                    )
                    return
                conn.execute(
                    "UPDATE dispatches SET status='running', started_at=? WHERE id=? AND status='pending'",
                    (now, dispatch_id),
                )
                drow["status"] = "running"
                drow["started_at"] = now
                agent = drow["agent"]
                self._audit(conn, room_id, "system", "dispatch_started", {"dispatch_id": dispatch_id, "agent": agent})

            public_room = room_public(room_row)
            await self.events.broadcast(room_id, {
                "event": "dispatch_status", "room_id": room_id, "agent": agent, "status": "running",
                "turn_no": int(drow["turn_no"]), "detail": f"adapter={drow['adapter']}",
            })
            await self.events.broadcast(room_id, {"event": "room_updated", "room": public_room})

            adapter = self._resolve_adapter(agent, drow["adapter"])
            self._dispatch_adapters[dispatch_id] = adapter
            workspace_dir = self.settings.rooms_dir / room_id / "workspace"
            with self.db.read() as conn:
                messages = [message_public(m) for m in self._messages_rows(conn, room_id)]
                fresh_room_row = self._room_row(conn, room_id)
                public_room = self._room_public_with_conn(conn, fresh_room_row)
                write_grant = self._resolve_effective_write_grant(conn, fresh_room_row, workspace_dir, agent=agent)
                unconsumed_anchor, pause_boundary = self._unconsumed_owner_anchor(conn, fresh_room_row)
                binding = self._resolve_agent_session_binding(fresh_room_row, agent)
                run_collab_mode, run_collab_state = parse_collab_fields(fresh_room_row)
                agent_model, agent_reasoning_effort = self._room_agent_model_dispatch_values(
                    conn, fresh_room_row, agent
                )
            cache_result = self._refresh_room_cache(room_id, messages=messages)
            cache_index_path: Path | None = None
            cache_latest_seq = 0
            if cache_result is not None and cache_result.ok:
                if getattr(self.settings, "context_cache_mirror_in_workspace", False):
                    if cache_result.mirror_ok and cache_result.mirror_index_path is not None:
                        cache_index_path = cache_result.mirror_index_path
                        cache_latest_seq = int(cache_result.latest_seq or 0)
                else:
                    cache_index_path = cache_result.index_path
                    cache_latest_seq = int(cache_result.latest_seq or 0)
            # Fail-open contract: when the derived cache is unavailable this turn,
            # force full_legacy context while keeping the persistent session binding
            # intact (last_delivered=None makes the shared builder choose legacy).
            effective_last_delivered = binding["last_delivered_seq"] if cache_index_path is not None else None
            context_room = dict(public_room)
            context_room["initial_prompt"] = room_row.get("initial_prompt", "")
            ctx = DispatchContext(
                dispatch_id=dispatch_id,
                room_id=room_id,
                room=context_room,
                messages=messages,
                agent=agent,
                other_agent=other_agent(agent),
                turn_no=int(drow["turn_no"]),
                timeout_sec=float(room_row["turn_timeout_sec"]),
                trigger_session_id=binding["trigger_session_id"],
                workspace_dir=workspace_dir,
                write_scope=loads(fresh_room_row["write_scope_json"], []),
                effective_write_scope=write_grant["effective_write_scope"],
                active_approval_id=write_grant["active_approval_id"],
                permission_mode=write_grant["permission_mode"],
                unconsumed_owner_anchor_seq=unconsumed_anchor,
                pause_boundary_seq=pause_boundary,
                current_stage=int(fresh_room_row.get("current_stage") or 1),
                last_delivered_seq=effective_last_delivered,
                session_meta=dict(binding["session_meta"]),
                context_cache_index_path=cache_index_path,
                context_cache_latest_seq=cache_latest_seq,
                session_lifecycle_managed=True,
                collab_mode=run_collab_mode,
                collab_state=dict(run_collab_state),
                auto_parallel_enabled=bool(
                    str(fresh_room_row.get("room_type") or "task") == "task"
                    and int(fresh_room_row.get("auto_parallel_enabled") or 0)
                ),
                model=agent_model,
                reasoning_effort=agent_reasoning_effort,
            )
            try:
                result = await asyncio.wait_for(adapter.dispatch(ctx), timeout=float(room_row["turn_timeout_sec"]))
            except asyncio.TimeoutError as exc:
                try:
                    await adapter.cancel(dispatch_id)
                except Exception:
                    pass
                raise AdapterTimeout(
                    f"adapter timed out after {float(room_row['turn_timeout_sec']):.1f}s; process tree cancelled"
                ) from exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._handle_dispatch_failure(dispatch_id, exc)
                return
            await self._commit_dispatch_result(dispatch_id, result)
            continue_dispatch = True
        except asyncio.CancelledError:
            self._mark_dispatch_aborted_sync(dispatch_id, "cancelled")
            raise
        except Exception as exc:
            await self._handle_dispatch_failure(dispatch_id, exc)
        finally:
            self._dispatch_adapters.pop(dispatch_id, None)
            if room_id:
                self._slot_drop(room_id, dispatch_id)
            if continue_dispatch and room_id and not self._stopping:
                self._ensure_dispatch(room_id)

    async def _handle_dispatch_failure(self, dispatch_id: str, exc: BaseException) -> None:
        raw_text = f"{getattr(exc, 'code', type(exc).__name__)}: {exc}"
        now = now_iso()
        now_mono = time.monotonic()
        room_id = None
        agent = None
        turn_no = 0
        should_finalize = False
        sibling_rows: list[dict] = []
        safe = self._sanitize_failure_text(raw_text)
        stale_failure = False
        try:
            with self.db.transaction() as conn:
                drow = _row_dict(conn.execute("SELECT * FROM dispatches WHERE id=?", (dispatch_id,)).fetchone())
                if drow is None:
                    return
                room_id = drow["room_id"]
                agent = drow["agent"]
                turn_no = int(drow["turn_no"] or 0)
                if room_id in self._deleting_rooms:
                    return
                try:
                    room_row = self._room_row(conn, room_id)
                except HubError as room_exc:
                    if room_exc.status_code == 404:
                        return
                    raise
                if drow["status"] not in ("pending", "running"):
                    return
                f_mode, f_state = parse_collab_fields(room_row)
                f_state = dict(f_state)
                is_async_drow = bool(drow.get("window_id"))
                if is_async_drow:
                    failure_still_valid = (
                        room_row["status"] == "RUNNING"
                        and f_mode == "async_window"
                        and f_state.get("window_id") == drow["window_id"]
                        and drow["agent"] in (f_state.get("active_speakers") or [])
                    )
                else:
                    failure_still_valid = (
                        room_row["status"] == "RUNNING"
                        and room_row["active_speaker"] == drow["agent"]
                        and int(room_row["expected_seq"]) == int(drow["expected_seq"])
                    )
                if not failure_still_valid:
                    conn.execute(
                        "UPDATE dispatches SET status='aborted', finished_at=?, error=? WHERE id=? AND status IN ('pending','running')",
                        (now, "stale or aborted failure discarded", dispatch_id),
                    )
                    self._audit(conn, room_id, "system", "dispatch_aborted", {
                        "dispatch_id": dispatch_id, "agent": agent, "reason": "stale_or_aborted_failure",
                    })
                    stale_failure = True
                else:
                    state = self._safe_adapter_state(room_row["adapter_state_json"])
                    session_ids = self._collect_state_session_ids(state)
                    safe = self._sanitize_failure_text(raw_text, session_ids=session_ids)
                    fingerprint = self._failure_fingerprint(room_id, safe)
                    previous = self._failure_reports.get(room_id)
                    should_finalize = True
                    if previous is not None:
                        prev_fp, prev_ts = previous
                        if prev_fp == fingerprint and (now_mono - prev_ts) < FAILURE_REPORT_COOLDOWN_SEC:
                            should_finalize = False
                    conn.execute(
                        "UPDATE dispatches SET status='failed', finished_at=?, error=? WHERE id=?",
                        (now, safe, dispatch_id),
                    )
                    # T-11: atomically invalidate all sibling in-flight dispatches;
                    # preserve arrived progress for resume/switch-sync.
                    sibling_rows = self._mark_running_dispatches_aborted(conn, room_id, "sibling_failed")
                    f_state["active_speakers"] = []
                    reason = f"adapter failure: {safe}"
                    pause_anchor = self._compute_pause_anchor(conn, room_row, int(room_row["expected_seq"]))
                    conn.execute(
                        "UPDATE rooms SET status='PAUSED_ERROR', active_speaker=NULL, collab_state_json=?, last_reason=?, "
                        "paused_at_seq=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                        (dumps(f_state), reason, pause_anchor, now, room_id, room_row["version"]),
                    )
                    self._audit(conn, room_id, "system", "dispatch_failed", {
                        "dispatch_id": dispatch_id, "error": safe,
                        "retryable": bool(getattr(exc, "retryable", False)),
                    })
                    self._audit(conn, room_id, "system", "room_paused_error", {"reason": reason})
                    if should_finalize:
                        self._failure_reports[room_id] = (fingerprint, now_mono)
                        self._audit(conn, room_id, "system", "failure_report_scheduled", {"fingerprint": fingerprint})
                    else:
                        self._audit(conn, room_id, "system", "failure_report_suppressed", {"fingerprint": fingerprint})
        except Exception:
            self.log.exception("failed to record dispatch failure")
            return
        try:
            if stale_failure:
                await self.events.broadcast(room_id, {
                    "event": "dispatch_status", "room_id": room_id, "agent": agent,
                    "status": "aborted", "turn_no": turn_no, "detail": "stale_or_aborted",
                })
                return
            if sibling_rows:
                await self._cancel_dispatch_rows(room_id, sibling_rows)
            await self.events.broadcast(room_id, {
                "event": "dispatch_status", "room_id": room_id, "agent": agent, "status": "failed",
                "turn_no": turn_no, "detail": safe,
            })
            current = self.get_room("owner", room_id)
            await self.events.broadcast(room_id, {"event": "room_updated", "room": current["room"]})
            if should_finalize:
                await self.finalize_room(room_id)
        except HubError as room_exc:
            if room_exc.status_code != 404:
                self.log.warning("failed to broadcast dispatch failure for room %s", room_id)
        except Exception:
            self.log.exception("failed to broadcast dispatch failure for room %s", room_id)

    async def _commit_dispatch_result(self, dispatch_id: str, result: DispatchResult) -> None:
        if not isinstance(result, DispatchResult):
            raise AdapterProtocolError("adapter returned an invalid result object")
        if result.kind not in AGENT_KINDS:
            raise AdapterProtocolError(f"adapter returned unsupported message kind: {result.kind}")
        try:
            content, refs, mentions = self._validate_content_and_refs(result.content, result.refs, result.mentions)
        except HubError as exc:
            raise AdapterProtocolError(f"adapter returned invalid content/refs: {exc.detail}") from exc
        reply_to = result.reply_to
        now = now_iso()
        stale = False
        new_status = None
        room_id = None
        msg_obj = None
        updated_room = None
        agent = None
        turn_no = None
        barrier_sys_msg = None
        barrier_closed = False
        auto_sys_msg = None
        auto_open_info = None
        auto_created: list[tuple[str, str, str, BaseAdapter]] = []
        parallel_action: dict[str, Any] | None = None
        sibling_rows: list[dict] = []
        try:
            with self.db.transaction() as conn:
                drow = _row_dict(conn.execute("SELECT * FROM dispatches WHERE id=?", (dispatch_id,)).fetchone())
                if drow is None:
                    return
                room_id = drow["room_id"]
                agent = drow["agent"]
                turn_no = int(drow["turn_no"])
                if room_id in self._deleting_rooms:
                    return
                try:
                    room_row = self._room_row(conn, room_id)
                except HubError as exc:
                    if exc.status_code == 404:
                        return
                    raise
                is_chat = self._is_chat_room(room_row)
                cur_stage = int(room_row.get("current_stage") or 1)
                collab_mode, cstate_raw = parse_collab_fields(room_row)
                cstate = dict(cstate_raw)
                is_async_dispatch = bool(drow.get("window_id"))
                mode_async = collab_mode == "async_window"
                effective_kind = result.kind
                effective_reply_to = reply_to
                needs_owner_input = bool(getattr(result, "needs_owner_input", False))
                raw_q = getattr(result, "owner_question", None)
                owner_q = raw_q.strip()[:500] if isinstance(raw_q, str) and raw_q.strip() else None
                if is_chat:
                    if effective_kind == "ready_to_finish":
                        effective_kind, effective_reply_to = "chat", None
                    elif effective_kind == "approved_done":
                        effective_kind, effective_reply_to = "review", None
                    elif effective_kind == "ready_to_parallel":
                        effective_kind, effective_reply_to = "chat", None
                    elif effective_kind == "approve_parallel":
                        effective_kind, effective_reply_to = "review", None
                # T-11: async window forbids unilateral ready_to_finish / approved_done.
                if mode_async:
                    if effective_kind == "ready_to_finish":
                        effective_kind, effective_reply_to = "proposal", None
                    elif effective_kind == "approved_done":
                        effective_kind, effective_reply_to = "review", None
                    elif effective_kind == "ready_to_parallel":
                        effective_kind, effective_reply_to = "proposal", None
                    elif effective_kind == "approve_parallel":
                        effective_kind, effective_reply_to = "review", None
                # Fail-safe mutual exclusion: needs_owner_input cannot complete or dual-sign.
                if needs_owner_input and effective_kind in (
                    "ready_to_finish", "approved_done", "ready_to_parallel", "approve_parallel"
                ):
                    effective_kind = (
                        "proposal"
                        if effective_kind in ("ready_to_finish", "ready_to_parallel")
                        else "review"
                    )
                    effective_reply_to = None
                dispatch_status_ok = drow["status"] in ("pending", "running")
                if is_async_dispatch:
                    still_valid = (
                        dispatch_status_ok
                        and room_row["status"] == "RUNNING"
                        and mode_async
                        and cstate.get("window_id") == drow["window_id"]
                        and agent in (cstate.get("active_speakers") or [])
                    )
                else:
                    still_valid = (
                        dispatch_status_ok
                        and room_row["status"] == "RUNNING"
                        and room_row["active_speaker"] == agent
                        and int(room_row["expected_seq"]) == int(drow["expected_seq"])
                    )
                if not still_valid:
                    if dispatch_status_ok:
                        conn.execute(
                            "UPDATE dispatches SET status='aborted', finished_at=?, error=? WHERE id=? AND status IN ('pending','running')",
                            (now, "stale or aborted response discarded", dispatch_id),
                        )
                        self._audit(conn, room_id, "system", "dispatch_aborted", {"dispatch_id": dispatch_id, "reason": "stale_or_aborted"})
                    stale = True
                else:
                    workspace_dir = self.settings.rooms_dir / room_id / "workspace"
                    gate_obj: ProtocolGateResult | None = None
                    gate_blocked = False
                    if effective_kind == "approved_done" and result.kind == "approved_done" and not is_chat and not mode_async:
                        try:
                            gate_obj = check_closing_stale_gate(workspace_dir)
                        except Exception:
                            gate_obj = ProtocolGateResult(ok=False, has_protocol_files=True, error_codes=["SCHEMA_INVALID"], errors=["protocol gate execution failed"])
                        if not gate_obj.ok:
                            gate_blocked = True
                            gd = self._gate_dict(gate_obj)
                            codes = ",".join(str(c) for c in (gd.get("error_codes") or [])) or "GATE_BLOCKED"
                            stale_hids_text = ",".join(str(h) for h in (gd.get("stale_hids") or [])) or "none"
                            effective_kind = "review"
                            # Keep effective_reply_to pointing at the ready_to_finish message.
                            content = (
                                f"[⚠️ 协议门禁拦截：{codes}｜stale_hids={stale_hids_text}，"
                                "已自动降级为 review，请发起方刷新 ref_hashes 后重新 ready_to_finish]\n\n"
                            ) + content
                    seq = int(room_row["expected_seq"]) + 1
                    msg_id = uuid.uuid4().hex
                    cur_turns_before = count_formal_turns_db(conn, room_id)
                    proposed_turn = cur_turns_before + 1
                    parallel_action = None
                    if effective_kind == "ready_to_parallel":
                        ready_ok, ready_code, ready_detail = self._parallel_ready_check(room_row, cstate)
                        if ready_ok:
                            parallel_action = {
                                "type": "pending",
                                "spec": self._normalize_parallel_spec(getattr(result, "parallel_spec", None)),
                            }
                        else:
                            parallel_action = {
                                "type": "blocked",
                                "kind": "proposal",
                                "code": ready_code,
                                "detail": ready_detail,
                            }
                    elif effective_kind == "approve_parallel":
                        ap_ok, ap_code, ap_detail, ap_spec, _ap_target = self._parallel_approval_check(
                            conn, room_row, cstate, agent, effective_reply_to, cur_stage,
                            proposed_turn, workspace_dir,
                        )
                        if ap_ok and ap_spec is not None:
                            parallel_action = {
                                "type": "open",
                                "spec": ap_spec,
                                "ready_msg_id": effective_reply_to,
                            }
                        else:
                            parallel_action = {
                                "type": "blocked",
                                "kind": "review",
                                "code": ap_code,
                                "detail": ap_detail,
                            }
                    if parallel_action is not None and parallel_action.get("type") == "blocked":
                        effective_kind = str(parallel_action["kind"])
                        effective_reply_to = None
                        content = (
                            f"[⚠️ 自动并行门禁拦截：{parallel_action['detail']}｜"
                            f"已自动降级为 {effective_kind}]\n\n"
                        ) + content
                        self._audit(conn, room_id, "system", "auto_parallel_blocked", {
                            "actor": agent,
                            "requested_kind": result.kind,
                            "reason_code": parallel_action["code"],
                            "detail": parallel_action["detail"],
                            "dispatch_id": dispatch_id,
                            "degraded_to": effective_kind,
                        })
                    if effective_kind not in ("approved_done", "approve_parallel") and effective_reply_to:
                        exists_rt = conn.execute(
                            "SELECT 1 FROM messages WHERE room_id=? AND msg_id=?",
                            (room_id, effective_reply_to),
                        ).fetchone()
                        if exists_rt is None:
                            self._audit(conn, room_id, "system", "reply_to_downgraded", {
                                "actor": agent,
                                "kind": effective_kind,
                                "dropped_reply_to": str(effective_reply_to)[:80],
                                "dispatch_id": dispatch_id,
                                "reason": "reply_to_not_in_room",
                            })
                            effective_reply_to = None
                    try:
                        self._validate_message_fields(
                            conn, room_id, agent, effective_kind, effective_reply_to, current_stage=cur_stage
                        )
                    except HubError as exc:
                        raise AdapterProtocolError(f"adapter result rejected by state machine: {exc.detail}") from exc
                    if not mentions:
                        mentions = [other_agent(agent)]
                    committed_turn = proposed_turn
                    conn.execute(
                        """INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (room_id, seq, msg_id, agent, dumps(mentions), effective_kind, effective_reply_to, committed_turn, cur_stage, content, dumps(refs), now),
                    )
                    new_turn_count = count_formal_turns_db(conn, room_id)
                    updated = conn.execute(
                        "UPDATE dispatches SET status='completed', finished_at=?, runtime_backend=?, result_msg_id=?, error=NULL "
                        "WHERE id=? AND status IN ('pending','running')",
                        (now, result.runtime_backend or drow["adapter"], msg_id, dispatch_id),
                    )
                    if updated.rowcount != 1:
                        stale = True
                    else:
                        other = other_agent(agent)
                        new_remaining = int(room_row["burst_remaining"] or 0)
                        new_paused_seq = None
                        new_owner_q = None
                        new_asker = None
                        new_next = room_row.get("next_speaker")
                        new_reason = room_row.get("last_reason")
                        new_last_consumed = seq
                        final_seq = seq
                        collab_mode_out = collab_mode
                        cursor_seq = seq
                        old_state = self._safe_adapter_state(room_row["adapter_state_json"])

                        if needs_owner_input:
                            if is_async_dispatch:
                                sibling_rows = self._mark_running_dispatches_aborted(conn, room_id, "sibling_needs_owner_input")
                                cstate["active_speakers"] = []
                                cstate["awaiting_closer"] = False
                            new_remaining = 0 if is_chat else new_remaining
                            new_status = "PAUSED_NEEDS_OWNER_INPUT"
                            new_next = agent
                            new_reason = f"waiting for owner input ({agent})"
                            new_paused_seq = seq
                            new_owner_q = owner_q or content[:160]
                            new_asker = agent
                        elif is_chat:
                            new_remaining = max(0, new_remaining - 1)
                            new_status = "RUNNING"
                            new_next = other if new_remaining > 0 else None
                            new_reason = room_row["last_reason"]
                        elif is_async_dispatch:
                            active_list = [a for a in (cstate.get("active_speakers") or []) if a in AGENTS and a != agent]
                            arrived_raw = cstate.get("arrived")
                            arrived = dict(arrived_raw) if isinstance(arrived_raw, dict) else {}
                            arrived[agent] = {"seq": seq, "ts": now, "turn_no": new_turn_count}
                            cstate["arrived"] = arrived
                            cstate["active_speakers"] = sorted(active_list)
                            required = [a for a in (cstate.get("required_agents") or []) if a in AGENTS]
                            all_arrived = bool(required) and all(a in arrived for a in required)
                            expected_before = int(drow["expected_seq"])
                            if expected_before == seq - 1:
                                cursor_seq = seq
                            else:
                                last_map = old_state.get("last_delivered_seq") if isinstance(old_state, dict) else None
                                raw_old_last = last_map.get(agent) if isinstance(last_map, dict) else None
                                old_last = (
                                    int(raw_old_last)
                                    if isinstance(raw_old_last, int) and not isinstance(raw_old_last, bool) and raw_old_last >= 0
                                    else None
                                )
                                cursor_seq = min(old_last, expected_before) if old_last is not None else expected_before
                            if not all_arrived:
                                new_status = "RUNNING"
                                new_next = room_row.get("next_speaker")
                                new_reason = room_row.get("last_reason")
                                new_paused_seq = room_row.get("paused_at_seq")
                                new_last_consumed = int(room_row.get("last_consumed_owner_seq") or 0)
                            else:
                                closer = self._pick_barrier_closer(arrived, required, cstate.get("integrator"))
                                barrier_id = str(cstate.get("barrier_id") or "")
                                cstate["closer"] = closer
                                cstate["awaiting_closer"] = True
                                cstate["closed_at"] = now
                                cstate["active_speakers"] = []
                                sys_seq = seq + 1
                                sys_msg_id = uuid.uuid4().hex
                                sys_content = f"--- Barrier {barrier_id} 已汇合（后到者 {closer} 担任最后一棒进行联合验收）---"
                                conn.execute(
                                    """INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at)
                                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                                    (room_id, sys_seq, sys_msg_id, "system", dumps([]), "system", None, new_turn_count, cur_stage, sys_content, dumps([]), now),
                                )
                                barrier_closed = True
                                final_seq = sys_seq
                                collab_mode_out = "sync"
                                new_paused_seq = None
                                new_last_consumed = sys_seq
                                new_owner_q = None
                                new_asker = None
                                if new_turn_count >= int(room_row["max_turns"]):
                                    new_status = "PAUSED_LIMIT"
                                    new_next = closer
                                    new_reason = f"max_turns ({room_row['max_turns']}) reached before dual-sign completion"
                                    new_paused_seq = sys_seq
                                else:
                                    new_status = "RUNNING"
                                    new_next = closer
                                    new_reason = room_row.get("last_reason")
                        elif parallel_action is not None and parallel_action.get("type") == "open":
                            new_status = "RUNNING"
                            new_next = other
                            new_reason = room_row["last_reason"] if room_row["status"] == "RUNNING" else None
                            new_paused_seq = None
                        elif effective_kind == "approved_done":
                            new_status = "COMPLETED"
                            new_next = None
                            new_reason = None
                            new_paused_seq = seq
                            conn.execute(
                                "UPDATE room_stages SET ready_msg_id=?, approved_msg_id=?, completed_at=? "
                                "WHERE room_id=? AND stage=?",
                                (effective_reply_to, msg_id, now, room_id, cur_stage),
                            )
                        elif new_turn_count >= int(room_row["max_turns"]):
                            new_status = "PAUSED_LIMIT"
                            new_next = other
                            new_reason = f"max_turns ({room_row['max_turns']}) reached before dual-sign completion"
                            new_paused_seq = seq
                        else:
                            new_status = "RUNNING"
                            new_next = other
                            new_reason = room_row["last_reason"] if room_row["status"] == "RUNNING" else None

                        if not is_async_dispatch:
                            cstate["active_speakers"] = []
                            if cstate.get("awaiting_closer") is True and cstate.get("closer") == agent:
                                cstate["awaiting_closer"] = False
                            if (
                                effective_kind == "ready_to_parallel"
                                and parallel_action is not None
                                and parallel_action.get("type") == "pending"
                            ):
                                cstate["pending_parallel"] = {
                                    "ready_msg_id": msg_id,
                                    "sender": agent,
                                    "seq": seq,
                                    "stage": cur_stage,
                                    "spec": parallel_action["spec"],
                                }
                            else:
                                cstate["pending_parallel"] = None
                        elif needs_owner_input:
                            cstate["active_speakers"] = []
                            cstate["awaiting_closer"] = False
                            cstate["pending_parallel"] = None
                        elif barrier_closed and mode_async is False:
                            # Defensive: barrier close always exits async mode above.
                            cstate["active_speakers"] = []
                        else:
                            cstate["pending_parallel"] = None

                        # T-11 gate observability: ready_to_finish refreshes last_gate_result (read-only, non-blocking).
                        if effective_kind == "ready_to_finish":
                            try:
                                obs = validate_room_workspace(workspace_dir)
                                cstate = self._merge_gate_into_state(cstate, obs)
                            except Exception:
                                pass
                        if gate_blocked and gate_obj is not None:
                            cstate = self._merge_gate_into_state(cstate, gate_obj)

                        state, _adopted, effective_restarted = self._merge_state_after_result(
                            old_state,
                            agent,
                            result,
                            current_stage=cur_stage,
                            committed_seq=seq,
                            now=now,
                            cursor_seq=cursor_seq,
                        )
                        if parallel_action is not None and parallel_action.get("type") == "open":
                            auto_open_info = self._open_auto_parallel_window_locked(
                                conn, room_row, cstate, agent, msg_id, seq, new_turn_count, cur_stage,
                                parallel_action["spec"], str(parallel_action["ready_msg_id"]),
                                now, state, source="auto_dispatch",
                            )
                            cstate = auto_open_info["cstate"]
                            auto_sys_msg = message_public(auto_open_info["sys_row"])
                            auto_created = auto_open_info["created"]
                            collab_mode_out = "async_window"
                            final_seq = int(auto_open_info["sys_seq"])
                            new_last_consumed = final_seq
                            new_paused_seq = None
                            new_owner_q = None
                            new_asker = None
                            new_status = "RUNNING"
                            new_next = other
                            new_reason = room_row["last_reason"] if room_row["status"] == "RUNNING" else None
                        redaction_ids = self._collect_state_session_ids(old_state)
                        raw_result_sid = getattr(result, "session_id", None)
                        if isinstance(raw_result_sid, str) and raw_result_sid.strip():
                            redaction_ids.append(raw_result_sid.strip())
                        for sid in self._collect_state_session_ids(state):
                            if sid not in redaction_ids:
                                redaction_ids.append(sid)
                        safe_note = self._sanitize_failure_text(
                            getattr(result, "backend_note", "") or "", session_ids=redaction_ids
                        )[:800]
                        if gate_blocked:
                            safe_note = (safe_note + "; protocol_gate_blocked=" + self._gate_block_detail(gate_obj))[:800]
                        safe_model = self._sanitize_failure_text(
                            getattr(result, "resolved_model", "") or "", session_ids=redaction_ids
                        )[:80]
                        try:
                            prompt_chars = int(getattr(result, "prompt_chars", 0) or 0)
                        except (TypeError, ValueError):
                            prompt_chars = 0
                        try:
                            window_size = int(getattr(result, "window_size", 0) or 0)
                        except (TypeError, ValueError):
                            window_size = 0
                        try:
                            cache_latest_seq = int(getattr(result, "cache_latest_seq", 0) or 0)
                        except (TypeError, ValueError):
                            cache_latest_seq = 0
                        context_mode = str(getattr(result, "context_mode", "") or "")[:40]
                        reasoning_effort = str(getattr(result, "reasoning_effort", "") or "")[:20]
                        raw_usage = getattr(result, "usage", {}) or {}
                        safe_usage: dict[str, int] = {}
                        if isinstance(raw_usage, dict):
                            for key in (
                                "inputTokens", "outputTokens", "totalTokens",
                                "cacheReadTokens", "cacheWriteTokens", "reasoningTokens",
                                "steps", "tool_calls",
                            ):
                                value = raw_usage.get(key)
                                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                                    safe_usage[key] = value
                        conn.execute(
                            "UPDATE rooms SET status=?, turn_count=?, last_agent_sender=?, active_speaker=NULL, next_speaker=?, "
                            "burst_remaining=?, expected_seq=?, last_reason=?, adapter_state_json=?, collab_mode=?, collab_state_json=?, "
                            "paused_at_seq=?, last_consumed_owner_seq=?, owner_question=?, owner_input_asker=?, "
                            "version=version+1, updated_at=? WHERE id=? AND version=?",
                            (
                                new_status, new_turn_count, agent, new_next, new_remaining, final_seq, new_reason,
                                dumps(state), collab_mode_out, dumps(cstate), new_paused_seq, new_last_consumed,
                                new_owner_q, new_asker, now, room_id, room_row["version"],
                            ),
                        )
                        self._audit(conn, room_id, "system", "message_created", {
                            "seq": seq, "kind": effective_kind, "sender": agent, "turn_no": new_turn_count,
                            "stage": cur_stage, "needs_owner_input": needs_owner_input,
                        })
                        if needs_owner_input:
                            self._audit(conn, room_id, agent, "room_paused_needs_owner_input", {
                                "seq": seq, "asker": agent, "owner_question": new_owner_q,
                            })
                        if barrier_closed:
                            self._audit(conn, room_id, "system", "barrier_closed", {
                                "window_id": drow.get("window_id"), "barrier_id": cstate.get("barrier_id"),
                                "closer": cstate.get("closer"), "sys_seq": final_seq,
                                "arrived": {a: info.get("seq") for a, info in (cstate.get("arrived") or {}).items() if isinstance(info, dict)},
                            })
                        if gate_blocked and gate_obj is not None:
                            gd = self._gate_dict(gate_obj)
                            self._audit(conn, room_id, "system", "protocol_gate_blocked", {
                                "actor": "system", "mode": "auto_downgrade_to_review",
                                "dispatch_id": dispatch_id, "error_codes": list(gd.get("error_codes") or []),
                                "stale_hids": list(gd.get("stale_hids") or []), "ok": False,
                            })
                        self._audit(conn, room_id, "system", "dispatch_completed", {
                            "dispatch_id": dispatch_id,
                            "runtime_backend": result.runtime_backend or drow["adapter"],
                            "session_restarted": bool(effective_restarted),
                            "context_mode": context_mode,
                            "prompt_chars": prompt_chars,
                            "window_size": window_size,
                            "cache_latest_seq": cache_latest_seq,
                            "resolved_model": safe_model,
                            "configured_model": self._sanitize_failure_text(
                                getattr(result, "model", "") or "", session_ids=redaction_ids
                            )[:80],
                            "reasoning_effort": reasoning_effort,
                            "token_usage": safe_usage,
                            "backend_note": safe_note,
                        })
                        msg_row = _row_dict(conn.execute("SELECT * FROM messages WHERE room_id=? AND seq=?", (room_id, seq)).fetchone())
                        msg_obj = message_public(msg_row)
                        if barrier_closed:
                            sys_row = _row_dict(conn.execute("SELECT * FROM messages WHERE room_id=? AND seq=?", (room_id, final_seq)).fetchone())
                            barrier_sys_msg = message_public(sys_row)
                        updated_room = self._room_public_with_conn(conn, self._room_row(conn, room_id))
                        turn_no = new_turn_count
        except AdapterProtocolError:
            raise
        if stale or msg_obj is None:
            if stale and room_id and agent:
                await self.events.broadcast(room_id, {
                    "event": "dispatch_status", "room_id": room_id, "agent": agent,
                    "status": "aborted", "turn_no": int(turn_no or 0), "detail": "stale_or_aborted",
                })
            return
        self._failure_reports.pop(room_id, None)
        if sibling_rows:
            await self._cancel_dispatch_rows(room_id, sibling_rows)
        if auto_created:
            self._slot_drop(room_id, dispatch_id)
            self._spawn_created_dispatches(room_id, auto_created)
        await self.events.broadcast(room_id, {"event": "message_created", "message": msg_obj, "room": updated_room})
        if barrier_sys_msg is not None:
            await self.events.broadcast(room_id, {"event": "message_created", "message": barrier_sys_msg, "room": updated_room})
        if auto_sys_msg is not None:
            await self.events.broadcast(room_id, {"event": "message_created", "message": auto_sys_msg, "room": updated_room})
        if auto_open_info is not None:
            await self.events.broadcast(room_id, {
                "event": "collab_mode_changed", "room_id": room_id,
                "collab_mode": "async_window",
                "window_id": auto_open_info["window_id"],
                "barrier_id": auto_open_info["barrier_id"],
                "closer": None, "cancelled_dispatches": 0, "room": updated_room,
            })
        await self.events.broadcast(room_id, {"event": "room_updated", "room": updated_room})
        await self.events.broadcast(room_id, {
            "event": "dispatch_status", "room_id": room_id, "agent": agent, "status": "completed",
            "turn_no": turn_no, "detail": f"runtime_backend={result.runtime_backend or ''}",
        })
        self._refresh_room_cache(room_id)
        if new_status in ("COMPLETED", "PAUSED_LIMIT"):
            await self.finalize_room(room_id)

    # ------------------------------------------------------------------
    # Final report + archive export
    # ------------------------------------------------------------------
    async def finalize_room(self, room_id: str) -> dict:
        if room_id in self._deleting_rooms:
            return {}
        with self.db.read() as conn:
            room_row = self._room_row(conn, room_id)
            stages = self._stages_rows(conn, room_id)
            room_obj = self._room_public_with_conn(conn, room_row)
            messages = [message_public(m) for m in self._messages_rows(conn, room_id)]
        summary_path = str((self.settings.tasks_dir / f"{room_id}_summary.md").resolve())
        report_room = dict(room_obj)
        report_room["last_reason"] = room_row.get("last_reason")
        report = build_report(report_room, messages, summary_path, stages=stages)
        markdown = render_summary_markdown(room_obj, messages, report)
        atomic_write_text(Path(summary_path), markdown)
        now = now_iso()
        with self.db.transaction() as conn:
            room_row = self._room_row(conn, room_id)
            cur_stage = int(room_row.get("current_stage") or 1)
            cur_turns = count_formal_turns_db(conn, room_id)
            conn.execute(
                "UPDATE rooms SET summary_path=?, turn_count=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                (summary_path, cur_turns, now, room_id, room_row["version"]),
            )
            conn.execute(
                "INSERT INTO reports(room_id, report_json, created_at) VALUES(?,?,?)",
                (room_id, dumps(report), now),
            )
            self._audit(conn, room_id, "system", "report_generated", {
                "status": room_obj["status"], "turn_count": cur_turns, "stage": cur_stage, "summary_path": summary_path,
            })
            updated_room = self._room_public_with_conn(conn, self._room_row(conn, room_id))
        await self.events.broadcast(room_id, {"event": "room_updated", "room": updated_room})
        await self.events.broadcast(room_id, {"event": "report_ready", "room": updated_room, "report": report})
        self._refresh_room_cache(room_id)
        # Room-scoped session lifecycle: COMPLETED/PAUSED never close persistent
        # sessions; explicit room deletion is the only place that archives/closes them.
        return report
