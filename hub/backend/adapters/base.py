"""Shared adapter contract."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class AdapterError(Exception):
    code = "ADAPTER_ERROR"
    retryable: bool = False

    def __init__(self, *args, retryable: bool = False):
        super().__init__(*args)
        self.retryable = bool(retryable)


class AdapterUnavailable(AdapterError):
    code = "ADAPTER_UNAVAILABLE"


class AdapterTimeout(AdapterError):
    code = "ADAPTER_TIMEOUT"


class AdapterProtocolError(AdapterError):
    code = "ADAPTER_PROTOCOL_ERROR"


@dataclass
class DispatchContext:
    dispatch_id: str
    room_id: str
    room: dict[str, Any]
    messages: list[dict[str, Any]]
    agent: str
    other_agent: str
    turn_no: int
    timeout_sec: float
    trigger_session_id: str | None
    workspace_dir: Path
    write_scope: list[str] = field(default_factory=list)
    effective_write_scope: list[str] = field(default_factory=list)
    active_approval_id: str | None = None
    permission_mode: str = "read_only"
    unconsumed_owner_anchor_seq: int | None = None
    pause_boundary_seq: int | None = None
    current_stage: int = 1
    last_delivered_seq: int | None = None
    session_meta: dict[str, Any] = field(default_factory=dict)
    context_cache_index_path: Path | None = None
    context_cache_latest_seq: int = 0
    session_lifecycle_managed: bool = False
    collab_mode: str = "sync"
    collab_state: dict[str, Any] = field(default_factory=dict)
    auto_parallel_enabled: bool = False
    # Optional per-room model settings resolved by Hub from room_agent_models.
    # Adapters that cannot switch mid-session must ignore unsafe values and
    # keep their existing behavior.
    model: str | None = None
    reasoning_effort: str | None = None


@dataclass
class DispatchResult:
    kind: str = "chat"
    content: str = ""
    mentions: list[str] = field(default_factory=list)
    reply_to: str | None = None
    refs: list[str] = field(default_factory=list)
    session_id: str | None = None
    runtime_backend: str = ""
    backend_note: str = ""
    needs_owner_input: bool = False
    owner_question: str | None = None
    session_meta: dict[str, Any] | None = None
    session_restarted: bool = False
    prompt_chars: int = 0
    context_mode: str = ""
    window_size: int = 0
    cache_latest_seq: int = 0
    resolved_model: str = ""
    model: str = ""
    parallel_spec: dict[str, Any] | None = None
    reasoning_effort: str = ""
    usage: dict[str, Any] = field(default_factory=dict)


class BaseAdapter(ABC):
    name = "base"

    @abstractmethod
    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        raise NotImplementedError

    async def cancel(self, dispatch_id: str) -> None:
        """Cancel an in-flight dispatch if the adapter owns external resources."""
        return None

    async def close_session(self, session_id: str, *, reason: str = "") -> bool:
        """Best-effort lifecycle hook called only on explicit room DELETE."""
        return False

    def describe_model_capabilities(
        self,
        *,
        room: dict[str, Any] | None = None,
        session_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Describe whether this adapter can switch model/reasoning effort.

        Safe default: locked/read-only so future adapters opt in explicitly.
        Hub merges persisted per-room overrides only for capabilities marked
        switchable.
        """
        return {
            "provider": self.name,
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
