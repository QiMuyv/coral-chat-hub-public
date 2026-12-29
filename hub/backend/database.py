"""SQLite WAL storage layer (single-writer, transaction-serialized)."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_tokens (
    role TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    initial_prompt TEXT NOT NULL DEFAULT '',
    room_type TEXT NOT NULL DEFAULT 'task' CHECK (room_type IN ('task','chat')),
    status TEXT NOT NULL CHECK (status IN ('DRAFT','RUNNING','COMPLETED','PAUSED_LIMIT','PAUSED_BY_OWNER','PAUSED_ERROR','PAUSED_NEEDS_OWNER_INPUT')),
    task_mode TEXT NOT NULL CHECK (task_mode IN ('discuss','code')),
    permission_mode TEXT NOT NULL DEFAULT 'read_only' CHECK (permission_mode IN ('read_only','workspace_rw','full_rw')),
    turn_timeout_sec INTEGER NOT NULL,
    max_turns INTEGER NOT NULL,
    turn_count INTEGER NOT NULL DEFAULT 0,
    burst_limit INTEGER NOT NULL DEFAULT 2,
    burst_remaining INTEGER NOT NULL DEFAULT 0,
    stop_criteria TEXT NOT NULL DEFAULT '',
    starter TEXT NOT NULL,
    active_speaker TEXT,
    next_speaker TEXT,
    last_agent_sender TEXT,
    expected_seq INTEGER NOT NULL DEFAULT 0,
    write_scope_json TEXT NOT NULL DEFAULT '[]',
    adapter_xiaoqi TEXT NOT NULL,
    adapter_xiaoyu TEXT NOT NULL,
    summary_path TEXT,
    last_reason TEXT,
    adapter_state_json TEXT NOT NULL DEFAULT '{}',
    collab_mode TEXT NOT NULL DEFAULT 'sync',
    collab_state_json TEXT NOT NULL DEFAULT '{}',
    auto_parallel_enabled INTEGER NOT NULL DEFAULT 0,
    current_stage INTEGER NOT NULL DEFAULT 1,
    stage_start_seq INTEGER NOT NULL DEFAULT 0,
    stage_start_turn INTEGER NOT NULL DEFAULT 0,
    paused_at_seq INTEGER,
    last_consumed_owner_seq INTEGER NOT NULL DEFAULT 0,
    owner_question TEXT,
    owner_input_asker TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    room_id TEXT NOT NULL REFERENCES rooms(id),
    seq INTEGER NOT NULL,
    msg_id TEXT NOT NULL UNIQUE,
    sender TEXT NOT NULL,
    mentions_json TEXT NOT NULL DEFAULT '[]',
    kind TEXT NOT NULL,
    reply_to TEXT,
    turn_no INTEGER NOT NULL DEFAULT 0,
    stage INTEGER NOT NULL DEFAULT 1,
    content TEXT NOT NULL,
    refs_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (room_id, seq)
);

CREATE TABLE IF NOT EXISTS room_stages (
    room_id TEXT NOT NULL REFERENCES rooms(id),
    stage INTEGER NOT NULL,
    stop_criteria TEXT NOT NULL DEFAULT '',
    start_seq INTEGER NOT NULL DEFAULT 0,
    start_turn INTEGER NOT NULL DEFAULT 0,
    ready_msg_id TEXT,
    approved_msg_id TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (room_id, stage)
);

CREATE TABLE IF NOT EXISTS room_agent_models (
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    model TEXT NOT NULL,
    reasoning_effort TEXT,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    PRIMARY KEY (room_id, agent_id)
);

CREATE TABLE IF NOT EXISTS dispatches (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    turn_no INTEGER NOT NULL,
    agent TEXT NOT NULL,
    adapter TEXT NOT NULL,
    trigger_session_id TEXT,
    expected_seq INTEGER NOT NULL,
    window_id TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('pending','running','completed','failed','aborted','unknown')),
    runtime_backend TEXT,
    started_at TEXT,
    finished_at TEXT,
    error TEXT,
    result_msg_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    scope_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    approved_by TEXT,
    expires_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    report_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS room_id_seq (
    prefix TEXT PRIMARY KEY,
    next_n INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rooms_updated ON rooms(updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_room_seq ON messages(room_id, seq);
CREATE INDEX IF NOT EXISTS idx_dispatches_room_status ON dispatches(room_id, status);
CREATE INDEX IF NOT EXISTS idx_reports_room_id ON reports(room_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_room_stages_room ON room_stages(room_id, stage);
CREATE INDEX IF NOT EXISTS idx_room_agent_models_room ON room_agent_models(room_id);
"""


class Database:
    """One connection guarded by a re-entrant lock.

    The service is designed for uvicorn with workers=1. Write transactions use
    BEGIN IMMEDIATE; WAL keeps readers non-blocking and synchronous=FULL gives
    durable commits for the orchestration state machine.
    """

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=FULL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """Idempotent additive migration for pre-Phase-3 and pre-T-08 databases.

        Existing rows keep their exact data and fail-closed defaults:
        - room_type='task', burst_limit=2, burst_remaining=0
        - permission_mode='read_only' (legacy/missing/invalid NEVER promoted!)
        - current_stage=1, stage_start_seq=0, stage_start_turn=0
        - paused_at_seq=NULL, last_consumed_owner_seq=0, owner_question=NULL, owner_input_asker=NULL
        - messages.stage=1, room_stages backfilled read-only for stage 1
        - Rebuilds `rooms` CHECK constraint if `PAUSED_NEEDS_OWNER_INPUT` is missing.
        """
        import re

        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(rooms)").fetchall()}
        additions = (
            ("room_type", "TEXT NOT NULL DEFAULT 'task'"),
            ("burst_limit", "INTEGER NOT NULL DEFAULT 2"),
            ("burst_remaining", "INTEGER NOT NULL DEFAULT 0"),
            ("permission_mode", "TEXT NOT NULL DEFAULT 'read_only'"),
            ("current_stage", "INTEGER NOT NULL DEFAULT 1"),
            ("stage_start_seq", "INTEGER NOT NULL DEFAULT 0"),
            ("stage_start_turn", "INTEGER NOT NULL DEFAULT 0"),
            ("paused_at_seq", "INTEGER"),
            ("last_consumed_owner_seq", "INTEGER NOT NULL DEFAULT 0"),
            ("owner_question", "TEXT"),
            ("owner_input_asker", "TEXT"),
            ("collab_mode", "TEXT NOT NULL DEFAULT 'sync'"),
            ("collab_state_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("auto_parallel_enabled", "INTEGER NOT NULL DEFAULT 0"),
        )
        for name, ddl in additions:
            if name not in cols:
                self._conn.execute(f"ALTER TABLE rooms ADD COLUMN {name} {ddl}")

        msg_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "stage" not in msg_cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN stage INTEGER NOT NULL DEFAULT 1")

        dispatch_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(dispatches)").fetchall()}
        if "window_id" not in dispatch_cols:
            self._conn.execute("ALTER TABLE dispatches ADD COLUMN window_id TEXT")

        # T-20261227-11: fail-closed normalize collab fields (old rows default sync/{}).
        self._conn.execute(
            "UPDATE rooms SET collab_mode='sync' "
            "WHERE collab_mode IS NULL OR collab_mode NOT IN ('sync','async_window')"
        )
        for collab_row in self._conn.execute("SELECT id, collab_state_json FROM rooms").fetchall():
            raw_state = collab_row["collab_state_json"]
            try:
                import json as _json
                parsed_state = _json.loads(raw_state) if isinstance(raw_state, str) else None
                if not isinstance(parsed_state, dict):
                    raise ValueError("collab_state_json must be an object")
            except Exception:
                self._conn.execute(
                    "UPDATE rooms SET collab_state_json='{}' WHERE id=?", (collab_row["id"],)
                )

        # T-20261226-09: idempotently backfill the legacy consumed-owner anchor.
        # Only rooms whose anchor was never initialized (last_consumed_owner_seq = 0)
        # are touched; messages / turn_count / room_stages remain immutable here.
        # The last committed formal agent seq is derived through the shared SSOT
        # whitelist (never through raw sender/kind checks duplicated here).
        from .turns import is_formal_agent_message

        legacy_anchor_rooms = self._conn.execute(
            "SELECT id FROM rooms WHERE last_consumed_owner_seq = 0"
        ).fetchall()
        for anchor_room in legacy_anchor_rooms:
            last_formal_seq = 0
            for msg in self._conn.execute(
                "SELECT seq, sender, kind FROM messages WHERE room_id=? ORDER BY seq ASC",
                (anchor_room["id"],),
            ).fetchall():
                if is_formal_agent_message({"sender": msg["sender"], "kind": msg["kind"]}):
                    last_formal_seq = int(msg["seq"] or 0)
            if last_formal_seq > 0:
                self._conn.execute(
                    "UPDATE rooms SET last_consumed_owner_seq=? "
                    "WHERE id=? AND last_consumed_owner_seq=0",
                    (last_formal_seq, anchor_room["id"]),
                )

        # T-20261226-09: normalize the invalid legacy sentinel paused_at_seq = 0
        # produced by pre-fix pause anchoring. The recovered boundary is the last
        # consumed agent seq when available, otherwise the current expected_seq
        # (so no existing messages can be mislabeled as newly added after pause).
        invalid_boundary_rooms = self._conn.execute(
            "SELECT id, last_consumed_owner_seq, expected_seq FROM rooms "
            "WHERE paused_at_seq IS NOT NULL AND paused_at_seq <= 0"
        ).fetchall()
        for boundary_room in invalid_boundary_rooms:
            consumed = int(boundary_room["last_consumed_owner_seq"] or 0)
            recovered_boundary = consumed if consumed > 0 else max(1, int(boundary_room["expected_seq"] or 0))
            self._conn.execute(
                "UPDATE rooms SET paused_at_seq=? "
                "WHERE id=? AND paused_at_seq IS NOT NULL AND paused_at_seq <= 0",
                (recovered_boundary, boundary_room["id"]),
            )

        # Fail-closed normalize any invalid permission_mode rows back to read_only.
        self._conn.execute(
            "UPDATE rooms SET permission_mode='read_only' "
            "WHERE permission_mode IS NULL OR permission_mode NOT IN ('read_only','workspace_rw','full_rw')"
        )

        # Upgrade legacy rooms CHECK constraint so PAUSED_NEEDS_OWNER_INPUT is permitted.
        ddl_row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='rooms'"
        ).fetchone()
        table_sql = str(ddl_row[0] or "") if ddl_row is not None else ""
        if "PAUSED_NEEDS_OWNER_INPUT" not in table_sql:
            self._rebuild_rooms_table()

        # Backfill stage-1 archive rows for legacy rooms (non-destructive, read-only inspect).
        # Note: rooms.turn_count is intentionally preserved verbatim during migration (T-08 §3.3:
        # historical turn counts are derived read-only via SSOT count_formal_turns_db).
        rooms_rows = self._conn.execute(
            "SELECT id, stop_criteria, status, created_at, updated_at FROM rooms"
        ).fetchall()
        for r in rooms_rows:
            exists = self._conn.execute(
                "SELECT 1 FROM room_stages WHERE room_id=? AND stage=1", (r["id"],)
            ).fetchone()
            if exists is not None:
                continue
            approved = self._conn.execute(
                "SELECT msg_id, reply_to, created_at FROM messages "
                "WHERE room_id=? AND kind='approved_done' ORDER BY seq DESC LIMIT 1",
                (r["id"],),
            ).fetchone()
            ready_id = None
            approved_id = None
            completed_at = None
            if approved is not None:
                approved_id = approved["msg_id"]
                ready_id = approved["reply_to"]
                completed_at = approved["created_at"]
            else:
                ready = self._conn.execute(
                    "SELECT msg_id FROM messages WHERE room_id=? AND kind='ready_to_finish' ORDER BY seq DESC LIMIT 1",
                    (r["id"],),
                ).fetchone()
                if ready is not None:
                    ready_id = ready["msg_id"]
            self._conn.execute(
                """INSERT INTO room_stages(room_id, stage, stop_criteria, start_seq, start_turn,
                   ready_msg_id, approved_msg_id, completed_at, created_at)
                   VALUES(?, 1, ?, 0, 0, ?, ?, ?, ?)""",
                (r["id"], r["stop_criteria"] or "", ready_id, approved_id, completed_at, r["created_at"]),
            )

        max_by_prefix: dict[str, int] = {}
        pattern = re.compile(r"^(R-(\d{8})-)(\d+)$")
        for row in self._conn.execute("SELECT id FROM rooms").fetchall():
            m = pattern.match(str(row[0] or ""))
            if m:
                max_by_prefix[m.group(1)] = max(max_by_prefix.get(m.group(1), 0), int(m.group(3)))
        for row in self._conn.execute("SELECT DISTINCT room_id FROM audit_events WHERE room_id IS NOT NULL").fetchall():
            m = pattern.match(str(row[0] or ""))
            if m:
                max_by_prefix[m.group(1)] = max(max_by_prefix.get(m.group(1), 0), int(m.group(3)))
        for prefix, max_n in max_by_prefix.items():
            next_n = max_n + 1
            self._conn.execute(
                "INSERT INTO room_id_seq(prefix, next_n) VALUES(?, ?) "
                "ON CONFLICT(prefix) DO UPDATE SET next_n=MAX(next_n, excluded.next_n)",
                (prefix, next_n),
            )

    def _rebuild_rooms_table(self) -> None:
        """12-step SQLite table rebuild to widen rooms.status CHECK safely."""
        cols = (
            "id", "title", "initial_prompt", "room_type", "status", "task_mode",
            "permission_mode", "turn_timeout_sec", "max_turns", "turn_count",
            "burst_limit", "burst_remaining", "stop_criteria", "starter",
            "active_speaker", "next_speaker", "last_agent_sender", "expected_seq",
            "write_scope_json", "adapter_xiaoqi", "adapter_xiaoyu", "summary_path",
            "last_reason", "adapter_state_json", "collab_mode", "collab_state_json",
            "auto_parallel_enabled", "current_stage", "stage_start_seq",
            "stage_start_turn", "paused_at_seq", "last_consumed_owner_seq",
            "owner_question", "owner_input_asker", "version", "created_at", "updated_at",
        )
        col_list = ", ".join(cols)
        self._conn.execute("PRAGMA foreign_keys=OFF;")
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute(
                """CREATE TABLE rooms_new (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    initial_prompt TEXT NOT NULL DEFAULT '',
                    room_type TEXT NOT NULL DEFAULT 'task' CHECK (room_type IN ('task','chat')),
                    status TEXT NOT NULL CHECK (status IN ('DRAFT','RUNNING','COMPLETED','PAUSED_LIMIT','PAUSED_BY_OWNER','PAUSED_ERROR','PAUSED_NEEDS_OWNER_INPUT')),
                    task_mode TEXT NOT NULL CHECK (task_mode IN ('discuss','code')),
                    permission_mode TEXT NOT NULL DEFAULT 'read_only' CHECK (permission_mode IN ('read_only','workspace_rw','full_rw')),
                    turn_timeout_sec INTEGER NOT NULL,
                    max_turns INTEGER NOT NULL,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    burst_limit INTEGER NOT NULL DEFAULT 2,
                    burst_remaining INTEGER NOT NULL DEFAULT 0,
                    stop_criteria TEXT NOT NULL DEFAULT '',
                    starter TEXT NOT NULL,
                    active_speaker TEXT,
                    next_speaker TEXT,
                    last_agent_sender TEXT,
                    expected_seq INTEGER NOT NULL DEFAULT 0,
                    write_scope_json TEXT NOT NULL DEFAULT '[]',
                    adapter_xiaoqi TEXT NOT NULL,
                    adapter_xiaoyu TEXT NOT NULL,
                    summary_path TEXT,
                    last_reason TEXT,
                    adapter_state_json TEXT NOT NULL DEFAULT '{}',
                    collab_mode TEXT NOT NULL DEFAULT 'sync',
                    collab_state_json TEXT NOT NULL DEFAULT '{}',
                    auto_parallel_enabled INTEGER NOT NULL DEFAULT 0,
                    current_stage INTEGER NOT NULL DEFAULT 1,
                    stage_start_seq INTEGER NOT NULL DEFAULT 0,
                    stage_start_turn INTEGER NOT NULL DEFAULT 0,
                    paused_at_seq INTEGER,
                    last_consumed_owner_seq INTEGER NOT NULL DEFAULT 0,
                    owner_question TEXT,
                    owner_input_asker TEXT,
                    version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            self._conn.execute(f"INSERT INTO rooms_new({col_list}) SELECT {col_list} FROM rooms")
            self._conn.execute("DROP TABLE rooms")
            self._conn.execute("ALTER TABLE rooms_new RENAME TO rooms")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_updated ON rooms(updated_at DESC, id DESC)")
            self._conn.execute("COMMIT")
        except BaseException:
            try:
                self._conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            self._conn.execute("PRAGMA foreign_keys=ON;")
        fk_errors = self._conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"foreign_key_check failed after rooms migration: {len(fk_errors)} errors")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            else:
                self._conn.execute("COMMIT")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._conn

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except sqlite3.Error:
                pass
            self._conn.close()
