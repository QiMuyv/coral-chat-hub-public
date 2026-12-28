"""Single Source of Truth (SSOT) for Coral Chat Hub turn counting & permission enums.

Implements T-20261225-08 v1.0 FINAL:
- Decouples timeline `seq` from formal agent `turn_count`.
- Uses an explicit whitelist derived from a central agent roster (never hardcoded
  separately across API, UI, prompt builder, and report exporter).
- Strictly excludes all owner messages (`owner_cmd`, `chat`, or any future owner kind),
  system/report/control records, unknown senders, and failed/aborted/retried dispatches.
- Enforces fail-closed `permission_mode` normalization (`read_only` fallback).
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

DEFAULT_AGENT_SENDERS: tuple[str, ...] = ("xiaoqi", "xiaoyu")
FORMAL_AGENT_KINDS: frozenset[str] = frozenset({
    "chat",
    "proposal",
    "review",
    "evidence",
    "ready_to_parallel",
    "approve_parallel",
    "ready_to_finish",
    "approved_done",
})
VALID_PERMISSION_MODES: tuple[str, ...] = ("read_only", "workspace_rw", "full_rw")
PAUSED_STATUSES: frozenset[str] = frozenset({
    "PAUSED_LIMIT",
    "PAUSED_BY_OWNER",
    "PAUSED_ERROR",
    "PAUSED_NEEDS_OWNER_INPUT",
})
OWNER_POSTABLE_PAUSED_STATUSES: frozenset[str] = frozenset({
    "PAUSED_LIMIT",
    "PAUSED_BY_OWNER",
    "PAUSED_ERROR",
    "PAUSED_NEEDS_OWNER_INPUT",
    "COMPLETED",
})


def resolve_agent_senders(
    room: Mapping[str, Any] | None = None,
    agent_senders: Iterable[str] | None = None,
) -> tuple[str, ...]:
    """Derive formal agent sender whitelist from explicit roster, room roster, or default."""
    if agent_senders is not None:
        cleaned = tuple(
            dict.fromkeys(
                str(s).strip()
                for s in agent_senders
                if isinstance(s, str) and str(s).strip() and str(s).strip() not in ("owner", "system")
            )
        )
        return cleaned
    if isinstance(room, Mapping):
        raw_roster = room.get("agent_senders") or room.get("agents")
        if isinstance(raw_roster, (list, tuple, set, frozenset)):
            cleaned = tuple(
                dict.fromkeys(
                    str(s).strip()
                    for s in raw_roster
                    if isinstance(s, str) and str(s).strip() and str(s).strip() not in ("owner", "system")
                )
            )
            if cleaned:
                return cleaned
    return DEFAULT_AGENT_SENDERS


def normalize_permission_mode(value: Any, *, default: str = "read_only") -> str:
    """Fail-closed normalization for room permission_mode."""
    fallback = default if default in VALID_PERMISSION_MODES else "read_only"
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned in VALID_PERMISSION_MODES:
            return cleaned
    return fallback


def is_formal_agent_message(
    msg: Mapping[str, Any],
    *,
    room: Mapping[str, Any] | None = None,
    agent_senders: Iterable[str] | None = None,
    stage: int | None = None,
) -> bool:
    """Return True iff `msg` counts as 1 formal agent turn under SSOT whitelist rules."""
    sender = msg.get("sender")
    kind = msg.get("kind")
    if sender == "owner" or not isinstance(sender, str):
        return False
    allowed_senders = resolve_agent_senders(room=room, agent_senders=agent_senders)
    if sender not in allowed_senders:
        return False
    if kind not in FORMAL_AGENT_KINDS:
        return False
    if stage is not None:
        msg_stage = int(msg.get("stage", 1) or 1)
        if msg_stage != int(stage):
            return False
    return True


def count_formal_turns(
    messages: Iterable[Mapping[str, Any]],
    *,
    room: Mapping[str, Any] | None = None,
    agent_senders: Iterable[str] | None = None,
    stage: int | None = None,
) -> int:
    """Single source of truth for counting committed formal agent turns."""
    allowed = resolve_agent_senders(room=room, agent_senders=agent_senders)
    total = 0
    for msg in messages:
        if is_formal_agent_message(msg, agent_senders=allowed, stage=stage):
            total += 1
    return total


def count_formal_turns_db(
    conn,
    room_id: str,
    *,
    room: Mapping[str, Any] | None = None,
    agent_senders: Iterable[str] | None = None,
    stage: int | None = None,
) -> int:
    """Compute formal turn count directly from SQLite `messages` via the SSOT function."""
    rows = conn.execute(
        "SELECT sender, kind, stage FROM messages WHERE room_id=? ORDER BY seq ASC",
        (room_id,),
    ).fetchall()
    return count_formal_turns(
        [{"sender": r["sender"], "kind": r["kind"], "stage": r["stage"]} for r in rows],
        room=room,
        agent_senders=agent_senders,
        stage=stage,
    )


def get_unconsumed_owner_messages(
    messages: Sequence[Mapping[str, Any]],
    anchor_seq: int | None,
) -> list[dict[str, Any]]:
    """Return owner messages strictly after `anchor_seq` in ascending `seq` order."""
    if anchor_seq is None:
        return []
    anchor = int(anchor_seq)
    out = [
        dict(m)
        for m in messages
        if m.get("sender") == "owner" and int(m.get("seq") or 0) > anchor
    ]
    out.sort(key=lambda m: int(m.get("seq") or 0))
    return out


def partition_unconsumed_owner_messages(
    messages: Sequence[Mapping[str, Any]],
    unconsumed_anchor_seq: int | None,
    pause_boundary_seq: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split unconsumed owner messages into (pre_pause_unconsumed, post_pause_added).

    Implements T-20261226-09 Scheme B:
    - When `pause_boundary_seq is None` (legacy single-bucket mode):
      returns `([], get_unconsumed_owner_messages(messages, unconsumed_anchor_seq))`.
    - When `pause_boundary_seq is not None` (dual-bucket mode):
      * `pre_pause_unconsumed`: owner messages with `unconsumed_anchor_seq < seq <= pause_boundary_seq`
      * `post_pause_added`:     owner messages with `seq > pause_boundary_seq`
      Both lists are strictly sorted in ascending `seq` order.
    """
    unconsumed = get_unconsumed_owner_messages(messages, unconsumed_anchor_seq)
    if pause_boundary_seq is None:
        return [], unconsumed
    boundary = int(pause_boundary_seq)
    pre_pause: list[dict[str, Any]] = []
    post_pause: list[dict[str, Any]] = []
    for m in unconsumed:
        if int(m.get("seq") or 0) > boundary:
            post_pause.append(m)
        else:
            pre_pause.append(m)
    return pre_pause, post_pause
