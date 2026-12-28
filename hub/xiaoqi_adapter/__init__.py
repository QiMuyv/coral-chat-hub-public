"""Antigravity Q1 Adapter + Shared Structured Dual-Sign Protocol package.

Designed to plug cleanly into the Coral Chat Hub backend (`hub/backend/`).
"""
from .antigravity_q1 import (
    VALID_Q1_MODELS,
    AntigravityQ1Adapter,
    Q1BridgeConfig,
    TranscriptBaseline,
    TranscriptExtraction,
    extract_last_model_reply,
    extract_model_reply_after,
    is_loopback_address,
    load_q1_config,
    resolve_agentapi_command,
    sanitize_resolved_model,
    save_q1_bridge,
    snapshot_transcript_baseline,
)
from .memory_loader import (
    AgentMemoryBundle,
    load_agent_memory,
    load_recent_room_summaries,
    sanitize_skill_markdown,
    slice_diary_markdown,
)
from .protocol import (
    AGENT_ALLOWED_KINDS,
    ParsedTurnReply,
    PromptBuildResult,
    build_turn_prompt,
    build_turn_prompt_ex,
    find_latest_other_ready_msg,
    parse_structured_reply,
)

__all__ = [
    "AGENT_ALLOWED_KINDS",
    "AgentMemoryBundle",
    "AntigravityQ1Adapter",
    "ParsedTurnReply",
    "PromptBuildResult",
    "Q1BridgeConfig",
    "TranscriptBaseline",
    "TranscriptExtraction",
    "VALID_Q1_MODELS",
    "build_turn_prompt",
    "build_turn_prompt_ex",
    "extract_last_model_reply",
    "extract_model_reply_after",
    "find_latest_other_ready_msg",
    "is_loopback_address",
    "load_agent_memory",
    "load_q1_config",
    "load_recent_room_summaries",
    "parse_structured_reply",
    "resolve_agentapi_command",
    "sanitize_resolved_model",
    "sanitize_skill_markdown",
    "save_q1_bridge",
    "slice_diary_markdown",
    "snapshot_transcript_baseline",
]
