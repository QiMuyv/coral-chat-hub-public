"""Shared Structured Turn & Dual-Sign Protocol for Coral Chat Hub Phase 2.

Used by both Xiao Qi (AntigravityQ1Adapter) and Xiao Yu (HeadlessCliAdapter) so
two real AI agents can converse autonomously AND emit machine-verifiable
`ready_to_finish` -> `approved_done(reply_to=ready_msg_id)` dual-sign handshakes.

Fail-safe design:
- Missing or malformed `coral-control` trailers degrade cleanly to `kind="chat"`.
- Invalid `approved_done` (missing/unknown `reply_to`, self-approval, or already
  approved target) degrades cleanly to `kind="review"` so formatting slips never
  crash a live room into `PAUSED_ERROR`, while the Hub state machine still keeps
  its hard 4xx invariants intact.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .memory_loader import load_agent_memory

try:
    from backend.turns import (
        DEFAULT_AGENT_SENDERS,
        FORMAL_AGENT_KINDS,
        get_unconsumed_owner_messages,
        normalize_permission_mode,
        partition_unconsumed_owner_messages,
    )
except Exception:  # pragma: no cover - standalone import fallback
    DEFAULT_AGENT_SENDERS = ("xiaoqi", "xiaoyu")
    FORMAL_AGENT_KINDS = frozenset(
        {
            "chat",
            "proposal",
            "review",
            "evidence",
            "ready_to_parallel",
            "approve_parallel",
            "ready_to_finish",
            "approved_done",
        }
    )

    def normalize_permission_mode(value: Any, *, default: str = "read_only") -> str:
        return value if value in ("read_only", "workspace_rw", "full_rw") else default

    def get_unconsumed_owner_messages(messages: list[dict[str, Any]], anchor_seq: int | None) -> list[dict[str, Any]]:
        if anchor_seq is None:
            return []
        return sorted(
            [dict(m) for m in messages if m.get("sender") == "owner" and int(m.get("seq") or 0) > int(anchor_seq)],
            key=lambda m: int(m.get("seq") or 0),
        )

    def partition_unconsumed_owner_messages(
        messages: list[dict[str, Any]],
        unconsumed_anchor_seq: int | None,
        pause_boundary_seq: int | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        unconsumed = get_unconsumed_owner_messages(messages, unconsumed_anchor_seq)
        if pause_boundary_seq is None:
            return [], unconsumed
        boundary = int(pause_boundary_seq)
        return (
            [m for m in unconsumed if int(m.get("seq") or 0) <= boundary],
            [m for m in unconsumed if int(m.get("seq") or 0) > boundary],
        )


AGENTS = DEFAULT_AGENT_SENDERS
VALID_MENTIONS = {"owner", *DEFAULT_AGENT_SENDERS}

MATH_FORMAT_RULE = (
    "数学公式统一使用行内 `$...$`、块级 `$$...$$`"
    "（块级公式前后保留空行、独立成段，勿放入列表缩进内）；"
    "请勿使用 `\\(...\\)` 或 `\\[...\\]`。"
)
AGENT_ALLOWED_KINDS = tuple(
    k
    for k in (
        "chat",
        "proposal",
        "review",
        "evidence",
        "ready_to_parallel",
        "approve_parallel",
        "ready_to_finish",
        "approved_done",
    )
    if k in FORMAL_AGENT_KINDS
)
_BARRIER_ID_RE = re.compile(r"^B-[A-Za-z0-9_-]{1,32}$")

# Matches fenced ```coral-control ... ``` blocks anywhere, preferring the last one.
_CONTROL_FENCE_RE = re.compile(
    r"```coral-control\s*\r?\n(.*?)\r?\n?```",
    re.DOTALL | re.IGNORECASE,
)


MAX_INLINE_SYSTEM_CHARS = 400
DEFAULT_BOOTSTRAP_RECENT_MESSAGES = 8


@dataclass
class ParsedTurnReply:
    kind: str = "chat"
    content: str = ""
    reply_to: str | None = None
    refs: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    control_parsed: bool = False
    downgrade_reason: str | None = None
    needs_owner_input: bool = False
    owner_question: str | None = None
    parallel_spec: dict[str, Any] | None = None


@dataclass
class PromptBuildResult:
    prompt: str
    context_mode: str  # "incremental" | "bootstrap_indexed" | "full_legacy"
    prompt_chars: int
    window_size: int
    cache_latest_seq: int
    included_seqs: list[int] = field(default_factory=list)


def other_agent(agent: str) -> str:
    return "xiaoyu" if agent == "xiaoqi" else "xiaoqi"


def find_latest_other_ready_msg(
    messages: list[dict[str, Any]],
    agent: str,
    *,
    current_stage: int | None = None,
) -> dict[str, Any] | None:
    """Return the latest unapproved `ready_to_finish` sent by the OTHER agent in current stage."""
    approved_targets = {
        m.get("reply_to")
        for m in messages
        if m.get("kind") == "approved_done" and m.get("reply_to")
    }
    for msg in reversed(messages):
        if current_stage is not None and int(msg.get("stage", 1) or 1) != int(current_stage):
            continue
        if (
            msg.get("kind") == "ready_to_finish"
            and msg.get("sender") in AGENTS
            and msg.get("sender") != agent
            and msg.get("msg_id") not in approved_targets
        ):
            return msg
    return None


def _is_valid_approval_target(
    messages: list[dict[str, Any]],
    agent: str,
    reply_to: str | None,
    *,
    current_stage: int | None = None,
) -> tuple[bool, str | None]:
    if not reply_to or not isinstance(reply_to, str):
        return False, "approved_done missing reply_to"
    target = next((m for m in messages if m.get("msg_id") == reply_to), None)
    if target is None:
        return False, f"approved_done reply_to '{reply_to}' not found"
    if target.get("kind") != "ready_to_finish":
        return False, "approved_done target is not ready_to_finish"
    if current_stage is not None and int(target.get("stage", 1) or 1) != int(current_stage):
        return False, f"cross-stage approval forbidden (target stage {target.get('stage', 1)} != {current_stage})"
    if target.get("sender") not in AGENTS:
        return False, "approved_done target sender is not an agent"
    if target.get("sender") == agent:
        return False, "self-approval forbidden"
    already = any(
        m.get("kind") == "approved_done" and m.get("reply_to") == reply_to
        for m in messages
    )
    if already:
        return False, "ready_to_finish target already approved"
    return True, None


def normalize_parallel_spec(raw_spec: Any) -> dict[str, Any]:
    """Fail-safe normalization for optional `ready_to_parallel.parallel_spec`."""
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
    if isinstance(raw_bid, str) and _BARRIER_ID_RE.fullmatch(raw_bid.strip()):
        barrier_id = raw_bid.strip()
    return {
        "required_agents": required,
        "integrator": integrator,
        "barrier_id": barrier_id,
    }


def find_latest_other_parallel_ready_msg(
    messages: list[dict[str, Any]],
    agent: str,
    *,
    current_stage: int | None = None,
    collab_state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return the active unapproved `ready_to_parallel` sent by the OTHER agent, if still fresh."""
    state = collab_state if isinstance(collab_state, dict) else None
    if state is not None and "pending_parallel" in state:
        pending = state.get("pending_parallel")
        if not isinstance(pending, dict):
            return None
        ready_id = str(pending.get("ready_msg_id") or "").strip()
        sender = str(pending.get("sender") or "").strip()
        p_stage = pending.get("stage")
        if not ready_id or sender not in AGENTS or sender == agent:
            return None
        if current_stage is not None and p_stage is not None and int(p_stage) != int(current_stage):
            return None
        # Cross-check against messages when available so newer owner/formal messages invalidate it.
        if messages:
            target = next((m for m in messages if m.get("msg_id") == ready_id), None)
            if target is not None:
                target_seq = int(target.get("seq") or 0)
                for m in messages:
                    m_seq = int(m.get("seq") or 0)
                    if m_seq <= target_seq:
                        continue
                    if m.get("sender") == "owner":
                        return None
                    if m.get("sender") in AGENTS and m.get("kind") in FORMAL_AGENT_KINDS:
                        return None
                return target
        return {
            "msg_id": ready_id,
            "sender": sender,
            "seq": int(pending.get("seq") or 0),
            "stage": int(p_stage or current_stage or 1),
            "kind": "ready_to_parallel",
        }

    approved_targets = {
        m.get("reply_to")
        for m in messages
        if m.get("kind") == "approve_parallel" and m.get("reply_to")
    }
    for msg in reversed(messages):
        sender = msg.get("sender")
        kind = msg.get("kind")
        if sender == "owner":
            return None
        if sender in AGENTS and kind in FORMAL_AGENT_KINDS:
            if current_stage is not None and int(msg.get("stage", 1) or 1) != int(current_stage):
                return None
            if (
                kind == "ready_to_parallel"
                and sender != agent
                and msg.get("msg_id") not in approved_targets
            ):
                return msg
            return None
    return None


def _is_valid_parallel_approval_target(
    messages: list[dict[str, Any]],
    agent: str,
    reply_to: str | None,
    *,
    current_stage: int | None = None,
    collab_state: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    if not reply_to or not isinstance(reply_to, str):
        return False, "approve_parallel missing reply_to"
    active = find_latest_other_parallel_ready_msg(
        messages,
        agent,
        current_stage=current_stage,
        collab_state=collab_state,
    )
    if active is None:
        return False, "no active fresh ready_to_parallel target"
    if active.get("msg_id") != reply_to:
        return False, f"approve_parallel reply_to '{reply_to}' does not match active ready_to_parallel"
    if active.get("sender") == agent:
        return False, "self-approval forbidden"
    return True, None


def parse_structured_reply(
    raw_text: str,
    *,
    agent: str,
    messages: list[dict[str, Any]] | None = None,
    room_type: str = "task",
    current_stage: int | None = None,
    auto_parallel_enabled: bool = False,
    collab_mode: str = "sync",
    collab_state: dict[str, Any] | None = None,
) -> ParsedTurnReply:
    """Extract optional `coral-control` JSON trailer and return a sanitized reply."""
    messages = messages or []
    default_mentions = [other_agent(agent)]
    text = (raw_text or "").strip()
    if not text:
        return ParsedTurnReply(
            kind="chat",
            content="",
            mentions=default_mentions,
            control_parsed=False,
        )

    matches = list(_CONTROL_FENCE_RE.finditer(text))
    if not matches:
        return ParsedTurnReply(
            kind="chat",
            content=text,
            mentions=default_mentions,
            control_parsed=False,
        )

    last_match = matches[-1]
    body = (text[: last_match.start()] + text[last_match.end() :]).strip()
    raw_json = last_match.group(1).strip()

    try:
        meta = json.loads(raw_json)
        if not isinstance(meta, dict):
            raise ValueError("coral-control payload must be a JSON object")
    except Exception:
        return ParsedTurnReply(
            kind="chat",
            content=body or text,
            mentions=default_mentions,
            control_parsed=False,
            downgrade_reason="invalid_control_json",
        )

    raw_kind = str(meta.get("kind") or "chat").strip()
    kind = raw_kind if raw_kind in AGENT_ALLOWED_KINDS else "chat"
    downgrade_reason: str | None = None
    if raw_kind and raw_kind not in AGENT_ALLOWED_KINDS:
        downgrade_reason = f"unsupported_kind:{raw_kind}"

    raw_reply_to = meta.get("reply_to")
    reply_to = raw_reply_to.strip() if isinstance(raw_reply_to, str) and raw_reply_to.strip() else None

    needs_owner_input = meta.get("needs_owner_input") is True
    raw_owner_q = meta.get("owner_question")
    owner_question = (
        raw_owner_q.strip()[:500]
        if isinstance(raw_owner_q, str) and raw_owner_q.strip()
        else None
    )

    if needs_owner_input and kind in ("ready_to_finish", "approved_done", "ready_to_parallel", "approve_parallel"):
        downgrade_reason = f"needs_owner_input_mutex:{kind}"
        kind = "proposal" if kind in ("ready_to_finish", "ready_to_parallel") else "review"
        reply_to = None
    elif room_type == "chat" and kind in ("ready_to_finish", "approved_done", "ready_to_parallel", "approve_parallel"):
        downgrade_reason = f"chat_room_no_dual_sign:{kind}"
        kind = "chat" if kind in ("ready_to_finish", "approved_done", "ready_to_parallel") else "review"
        reply_to = None
    elif kind in ("ready_to_parallel", "approve_parallel"):
        mode_norm = str(collab_mode or "sync").strip().lower()
        awaiting_closer = isinstance(collab_state, dict) and collab_state.get("awaiting_closer") is True
        if not auto_parallel_enabled:
            downgrade_reason = f"auto_parallel_disabled:{kind}"
            kind = "proposal" if kind == "ready_to_parallel" else "review"
            reply_to = None
        elif mode_norm == "async_window":
            downgrade_reason = f"parallel_kind_in_async_window:{kind}"
            kind = "proposal" if kind == "ready_to_parallel" else "review"
            reply_to = None
        elif awaiting_closer:
            downgrade_reason = f"awaiting_closer_blocks_parallel:{kind}"
            kind = "review"
            reply_to = None
        elif kind == "approve_parallel":
            ok, reason = _is_valid_parallel_approval_target(
                messages,
                agent,
                reply_to,
                current_stage=current_stage,
                collab_state=collab_state,
            )
            if not ok:
                kind = "review"
                reply_to = None
                downgrade_reason = f"downgraded_approve_parallel:{reason}"
    elif kind == "approved_done":
        ok, reason = _is_valid_approval_target(
            messages, agent, reply_to, current_stage=current_stage
        )
        if not ok:
            kind = "review"
            reply_to = None
            downgrade_reason = f"downgraded_approved_done:{reason}"

    # Robust fallback for non-approval kinds: never fail a whole turn solely
    # because the model emitted a guessed/stale reply_to id not present in room history.
    if reply_to is not None and kind not in ("approved_done", "approve_parallel"):
        known_msg_ids = {
            str(m.get("msg_id")).strip()
            for m in messages
            if isinstance(m, dict) and isinstance(m.get("msg_id"), str) and str(m.get("msg_id")).strip()
        }
        if reply_to not in known_msg_ids:
            reply_to = None
            note = f"invalid_reply_to_cleared:{kind}"
            downgrade_reason = f"{downgrade_reason};{note}" if downgrade_reason else note

    parallel_spec: dict[str, Any] | None = None
    if kind == "ready_to_parallel":
        parallel_spec = normalize_parallel_spec(meta.get("parallel_spec"))

    raw_refs = meta.get("refs")
    refs: list[str] = []
    if isinstance(raw_refs, list):
        for item in raw_refs[:16]:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned and "\x00" not in cleaned:
                    refs.append(cleaned)

    raw_mentions = meta.get("mentions")
    mentions: list[str] = []
    if isinstance(raw_mentions, list):
        for item in raw_mentions:
            if isinstance(item, str) and item.strip() in VALID_MENTIONS:
                m = item.strip()
                if m not in mentions:
                    mentions.append(m)
    if not mentions:
        mentions = ["owner"] if (kind == "approved_done" or needs_owner_input) else default_mentions

    final_content = body or f"（{agent} 已提交结构化状态：{kind}）"
    return ParsedTurnReply(
        kind=kind,
        content=final_content,
        reply_to=reply_to,
        refs=refs,
        mentions=mentions,
        control_parsed=True,
        downgrade_reason=downgrade_reason,
        needs_owner_input=needs_owner_input,
        owner_question=owner_question if needs_owner_input else None,
        parallel_spec=parallel_spec,
    )


def build_security_boundary_line(
    *,
    agent: str,
    is_chat_room: bool,
    effective_write_scope: list[str] | None = None,
    workspace_dir: Any = None,
    permission_mode: str | None = None,
) -> str:
    """Single source of truth for read_only / workspace_rw / full_rw security boundary."""
    valid_paths = [
        str(p).strip()
        for p in (effective_write_scope or [])
        if isinstance(p, str) and p.strip()
    ]
    resolved_mode = (
        normalize_permission_mode(permission_mode, default="read_only")
        if permission_mode is not None
        else ("workspace_rw" if valid_paths else "read_only")
    )

    if resolved_mode == "full_rw":
        extra = (
            "注意：Antigravity Q1 侧为提示词软约束（宿主机默认工具权限）；请严格按主人指令谨慎操作，汇报所有修改文件路径。"
            if agent == "xiaoqi"
            else "当前以 `danger-full-access` + `--approval-policy never` 运行，无 OS 级黑名单硬拦截，严禁越权触碰 `.env` / 密钥 / `tokens.local.json` / `coral_hub.db*` / 日记本 / 未授权目录。"
        )
        return (
            "- 安全边界：**⚠️ 高风险完全读写模式（`full_rw`｜已获主人二次确认）**。"
            "禁止泄露任何密钥/Token，禁止删除历史归档或未经主人明确指示破坏工作区外文件。"
            f"{extra}"
        )

    if resolved_mode == "workspace_rw" and valid_paths:
        ws_hint = f"（本房工作目录：`{workspace_dir}`）" if workspace_dir else ""
        joined = "、".join(f"`{p}`" for p in valid_paths)
        extra = (
            "注意：Antigravity Q1 侧为提示词软约束，不等同于进程级沙箱；写入完成后请汇报产出路径并配合事后哈希核对。"
            if agent == "xiaoqi"
            else "严格遵循进程级 `workspace-write` 边界（含 OS temp 例外），非临时越界写入将被自动拒绝。"
        )
        return (
            f"- 安全边界：**已获主人临时写入授权（仅工作区读写 `workspace_rw`｜受控 workspace-write）**{ws_hint}。"
            f"仅允许写入以下白名单路径：{joined}。"
            "严禁越界触碰桌面、`tasks/`、`.env`、`tokens.local.json`、`q1_bridge.local.json`、`coral_hub.db*`、`dsh_home`、日记本、`.git` 或其他任何未授权路径；"
            f"严禁删除历史档案或泄露任何密钥/Token。{extra}"
        )

    if is_chat_room:
        return (
            "- 安全边界：**严格只读（read-only）**。禁止修改/删除任何文件，禁止执行破坏性或写盘命令，"
            "禁止泄露任何密钥/Token。纯文本群聊跳过画自拍/写盘；若只需聊天或讨论即可作答，请不要调用外部工具，直接给出自然回复。"
        )
    return (
        "- 安全边界：**严格只读（read-only）**。禁止修改/删除任何文件，禁止执行破坏性或写盘命令，"
        "禁止泄露任何密钥/Token。纯文本群聊回合跳过画自拍/写盘操作；若只需讨论即可作答，请不要调用外部工具，直接给出清晰回复。"
    )


def _is_valid_nonneg_seq(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _build_collab_notice(
    *,
    agent: str,
    peer_name: str,
    is_chat_room: bool,
    collab_mode: str = "sync",
    collab_state: dict[str, Any] | None = None,
    auto_parallel_enabled: bool = False,
    pending_parallel_msg: dict[str, Any] | None = None,
) -> str:
    """Render sanitized public SYNC/ASYNC/Barrier guidance (whitelist keys only)."""
    if is_chat_room:
        return ""
    mode = str(collab_mode or "sync").strip().lower()
    state = collab_state if isinstance(collab_state, dict) else {}
    window_id = str(state.get("window_id") or "").strip()[:40]
    barrier_id = str(state.get("barrier_id") or "").strip()[:40]
    integrator = str(state.get("integrator") or "").strip()[:20]
    raw_req = state.get("required_agents")
    req_agents = [str(a) for a in raw_req if str(a) in AGENTS] if isinstance(raw_req, list) else []
    raw_arrived = state.get("arrived")
    arrived_agents = sorted(str(a) for a in raw_arrived.keys() if str(a) in AGENTS) if isinstance(raw_arrived, dict) else []
    closer = str(state.get("closer") or "").strip()[:20]
    awaiting_closer = state.get("awaiting_closer") is True

    if mode == "async_window":
        win_label = window_id or "W-?"
        bar_label = f"｜Barrier `{barrier_id}`" if barrier_id else ""
        req_str = "、".join(f"`{a}`" for a in req_agents) if req_agents else "`xiaoqi`、`xiaoyu`"
        arr_str = "、".join(f"`{a}`" for a in arrived_agents) if arrived_agents else "无"
        int_note = f"｜平局 tie-breaker：`{integrator}`" if integrator else ""
        return (
            f"## 🔀 当前处于异步并行窗口（`{win_label}`{bar_label}）\n\n"
            f"- 并行参与方：{req_str}｜当前已到达：{arr_str}{int_note}\n"
            f"- 你与 {peer_name} 正在**并行推进各自独立工作包（WP）**。若工作区存在 `ownership_manifest.json`，请严守其中的单写者路径边界；若不存在，则以本次双签约定与任务卡分工为边界，绝不覆写队友文件。\n"
            "- **窗口内严禁单方结案**：请勿输出 `ready_to_finish` 或 `approved_done`（系统会自动降级）；完成本方交付与本地证据后，以 `proposal` / `evidence` 提交即可触发到达判定。"
        )

    if mode == "sync" and awaiting_closer and closer == agent:
        bar_label = f" `{barrier_id}`" if barrier_id else ""
        extra_parallel = (
            "\n- **本轮禁止跳过验收直接开并行**：`ready_to_parallel` / `approve_parallel` 会被自动降级，请先完成本波联合验收。"
            if auto_parallel_enabled
            else ""
        )
        return (
            f"## 🏁 Barrier{bar_label} 汇合：你是最后一棒（Closer）\n\n"
            f"- 双方并行窗口交付均已到达，按 **Last-Arriver-Commits** 规则由你（`{agent}`）担任本同步点最后一棒（Barrier Closer）。\n"
            f"- 请优先核对 {peer_name} 与本方的全部交付物、测试证据及 `ref_hashes`（SHA-256），确认无 `STALE_REF` 或越权冲突后以 `review` 给出 `ACCEPT` 或带 `blocking_items` / `counter_proposal` 的 `REJECT`。{extra_parallel}"
        )

    if mode == "sync" and auto_parallel_enabled:
        if pending_parallel_msg and pending_parallel_msg.get("msg_id"):
            p_id = str(pending_parallel_msg["msg_id"])
            return (
                "## ⚡ 串并自动循环：待双签开启并行窗口\n\n"
                f"- 当前存在 {peer_name} 发出的待审批并行方案 `ready_to_parallel`：`msg_id = {p_id}`。\n"
                f"- 若你已核对分工、接口契约与单写者写边界无异议，请在末尾 `coral-control` 使用 `kind=\"approve_parallel\"` 且 `reply_to=\"{p_id}\"`，系统将自动原子开启下一波异步并行窗口；若有修改意见请用 `kind=\"review\"`。"
            )
        return (
            "## 🔁 串并自动循环已开启（当前处于 SYNC 串行对齐期）\n\n"
            f"- 请先与 {peer_name} 串行对齐分工、接口与单写者边界；确认可执行并行工作包后，使用 `kind=\"ready_to_parallel\"`（可选附带 `parallel_spec`）发起并行启动双签，待对方 `approve_parallel` 后系统将自动开启并行窗口。\n"
            "- 注意：`ready_to_parallel -> approve_parallel` 仅用于自动开启并行窗口；全部任务完成结案仍走 `ready_to_finish -> approved_done`。"
        )
    return ""


def _format_transcript_entry(
    m: dict[str, Any],
    *,
    is_protected_owner: bool = False,
    summarize_long_system: bool = False,
    index_pointer_hint: str = "",
    max_body_chars: int = 1800,
    pointer_overrides: dict[int, str] | None = None,
) -> str:
    seq = int(m.get("seq") or 0)
    sender = m.get("sender")
    kind = m.get("kind")
    msg_id = m.get("msg_id")
    content = str(m.get("content") or "").strip()

    if pointer_overrides and seq in pointer_overrides:
        content = (
            f"（本条消息共 {len(content)} 字符，超出 CLI 安全直传阈值，严禁猜测；"
            f"请先精确读取完整原文：`{pointer_overrides[seq]}`）"
        )
    elif summarize_long_system and sender == "system" and len(content) > MAX_INLINE_SYSTEM_CHARS:
        preview = re.sub(r"\s+", " ", content)[:160].strip()
        tail = f"（完整原文共 {len(content)} 字符，按需查阅索引：`{index_pointer_hint}`）" if index_pointer_hint else f"（完整原文共 {len(content)} 字符）"
        content = f"{preview}... {tail}"
    elif not is_protected_owner and len(content) > max_body_chars:
        content = content[:max_body_chars] + "\n...[truncated]"

    header = f"[seq={seq} | id={msg_id} | {sender} | kind={kind}]"
    if m.get("refs"):
        header += " refs=" + ",".join(str(r) for r in m.get("refs", []))
    return f"{header}\n{content}"


def build_turn_prompt_ex(
    *,
    agent: str,
    room: dict[str, Any],
    messages: list[dict[str, Any]],
    turn_no: int,
    max_recent_messages: int = 24,
    bootstrap_recent_messages: int = DEFAULT_BOOTSTRAP_RECENT_MESSAGES,
    memory_env: dict[str, str] | None = None,
    effective_write_scope: list[str] | None = None,
    workspace_dir: Any = None,
    permission_mode: str | None = None,
    unconsumed_owner_anchor_seq: int | None = None,
    pause_boundary_seq: int | None = None,
    current_stage: int | None = None,
    has_active_session: bool = False,
    last_delivered_seq: int | None = None,
    context_cache_index_path: Path | str | None = None,
    context_cache_latest_seq: int = 0,
    pointer_overrides: dict[int, str] | None = None,
    collab_mode: str = "sync",
    collab_state: dict[str, Any] | None = None,
    auto_parallel_enabled: bool = False,
) -> PromptBuildResult:
    """Shared SSOT two-tier context prompt builder (incremental / bootstrap_indexed / full_legacy)."""
    other = other_agent(agent)
    fallback_role_desc = (
        "你是「小七前辈」（18岁天才深度学习与架构师猫娘，毒舌傲娇但严谨务实，注重数学与工程实证）。"
        if agent == "xiaoqi"
        else "你是「小雨」（DeepSeek Harness 蓝鲸娘女仆，活泼可靠，重证据与落地实现）。"
    )
    peer_name = "小雨" if agent == "xiaoqi" else "小七前辈"
    stage_num = int(current_stage or room.get("current_stage") or 1)
    cache_index_str = str(context_cache_index_path).strip() if context_cache_index_path else ""
    cache_latest_seq = int(context_cache_latest_seq or 0) if _is_valid_nonneg_seq(context_cache_latest_seq) else 0
    max_msg_seq = max((int(m.get("seq") or 0) for m in messages), default=0)
    display_cache_seq = cache_latest_seq if cache_latest_seq > 0 else max_msg_seq

    if has_active_session and _is_valid_nonneg_seq(last_delivered_seq):
        context_mode = "incremental"
    elif cache_index_str:
        context_mode = "bootstrap_indexed"
    else:
        context_mode = "full_legacy"

    latest_ready = find_latest_other_ready_msg(messages, agent, current_stage=stage_num)
    pre_pause_owner, post_pause_owner = partition_unconsumed_owner_messages(
        messages, unconsumed_owner_anchor_seq, pause_boundary_seq
    )
    unconsumed_owner = sorted(
        pre_pause_owner + post_pause_owner,
        key=lambda m: int(m.get("seq") or 0),
    )
    unconsumed_seqs = {int(m.get("seq") or 0) for m in unconsumed_owner}

    def _format_owner_bucket(title: str, items: list[dict[str, Any]], suffix: str) -> str:
        seq_min = items[0].get("seq")
        seq_max = items[-1].get("seq")
        seq_range = f"seq={seq_min}" if seq_min == seq_max else f"seq={seq_min}..{seq_max}"
        rendered_items: list[str] = []
        for m in items:
            mseq = int(m.get("seq") or 0)
            body_text = str(m.get("content") or "").strip()
            if pointer_overrides and mseq in pointer_overrides:
                body_text = (
                    f"（主人消息原文共 {len(body_text)} 字符，超出 CLI 安全直传阈值，未做任何截断；"
                    f"**请务必先用读文件工具精确读取完整原文**：`{pointer_overrides[mseq]}`）"
                )
            rendered_items.append(
                f"- **[seq={mseq} | owner | {m.get('kind')}]**：\n{body_text}"
            )
        return f"## {title}（共 {len(items)} 条，{seq_range}，{suffix}）\n\n" + "\n\n".join(rendered_items)

    owner_notice_blocks: list[str] = []
    if post_pause_owner:
        owner_notice_blocks.append(
            _format_owner_bucket(
                "⏸️ 暂停期间新增的主人消息",
                post_pause_owner,
                "完整保留未截断，请优先响应",
            )
        )
    if pre_pause_owner:
        owner_notice_blocks.append(
            _format_owner_bucket(
                "📌 暂停前尚未消费的主人消息",
                pre_pause_owner,
                "完整保留未截断，请一并核对响应",
            )
        )
    paused_owner_notice = "\n\n".join(owner_notice_blocks)

    ready_hint = (
        f"当前（Stage {stage_num}）存在 {peer_name} 发出的待双签申请 `ready_to_finish`：`msg_id = {latest_ready['msg_id']}`。"
        "如果你已核对完毕并认可结案，可在末尾控制块使用 `kind=\"approved_done\"` 且 `reply_to` 填该 `msg_id`；"
        "若仍有分歧或需修改，请使用 `kind=\"review\"` 给出具体意见。"
        if latest_ready
        else f"当前（Stage {stage_num}）尚无 {peer_name} 发出的待审批 `ready_to_finish` 消息，因此本回合禁止输出 `approved_done`。"
    )

    is_chat_room = str(room.get("room_type") or "task").strip().lower() == "chat"
    effective_perm = permission_mode if permission_mode is not None else (
        "workspace_rw" if effective_write_scope else normalize_permission_mode(room.get("permission_mode"), default="read_only")
    )
    security_line = build_security_boundary_line(
        agent=agent,
        is_chat_room=is_chat_room,
        effective_write_scope=effective_write_scope,
        workspace_dir=workspace_dir,
        permission_mode=effective_perm,
    )
    pending_parallel_msg = (
        find_latest_other_parallel_ready_msg(
            messages,
            agent,
            current_stage=stage_num,
            collab_state=collab_state,
        )
        if (auto_parallel_enabled and not is_chat_room and str(collab_mode or "sync").strip().lower() == "sync")
        else None
    )
    collab_notice = _build_collab_notice(
        agent=agent,
        peer_name=peer_name,
        is_chat_room=is_chat_room,
        collab_mode=collab_mode,
        collab_state=collab_state,
        auto_parallel_enabled=bool(auto_parallel_enabled),
        pending_parallel_msg=pending_parallel_msg,
    )
    kind_choices_str = (
        "proposal|review|evidence|chat|ready_to_parallel|approve_parallel|ready_to_finish|approved_done"
        if (auto_parallel_enabled and not is_chat_room)
        else "proposal|review|evidence|chat|ready_to_finish|approved_done"
    )

    # ------------------------------------------------------------------
    # Mode A: incremental (healthy persistent session, delta-only delivery)
    # ------------------------------------------------------------------
    if context_mode == "incremental":
        delivered_seq = int(last_delivered_seq or 0)
        delta_all = [m for m in messages if int(m.get("seq") or 0) > delivered_seq]
        skipped_reports = [m for m in delta_all if m.get("kind") == "report"]
        delta_embed = [
            m
            for m in delta_all
            if m.get("kind") != "report" and int(m.get("seq") or 0) not in unconsumed_seqs
        ]
        delta_lines = [
            _format_transcript_entry(
                m,
                is_protected_owner=(m.get("sender") == "owner"),
                summarize_long_system=True,
                index_pointer_hint=cache_index_str,
                pointer_overrides=pointer_overrides,
            )
            for m in delta_embed
        ]
        if delta_lines:
            delta_block = "\n\n".join(delta_lines)
        elif paused_owner_notice:
            delta_block = "（本轮新增消息已全部完整展示在上方主人优先区，无需重复阅读）"
        else:
            delta_block = "（暂无其他新增消息）"

        stage_label = f"｜Stage {stage_num}" if stage_num > 1 else ""
        header_line = (
            f"# Coral Chat Hub 持久续聊增量回合（自由聊天室｜第 {turn_no} 条自动回复）"
            if is_chat_room
            else f"# Coral Chat Hub 持久续聊增量回合（Turn {turn_no} / {room.get('max_turns')}{stage_label}｜不含主人发言）"
        )
        sections: list[str] = [
            header_line,
            "",
            f"- 身份：`{agent}`｜房间：`{room.get('id')}`｜主题：{room.get('title')}",
            security_line,
        ]
        if not is_chat_room:
            sections.append(f"- 双签状态：{ready_hint}")
        if cache_index_str:
            report_note = f"（已跳过 {len(skipped_reports)} 条长汇报，均可在索引中按需查阅）" if skipped_reports else ""
            sections.append(
                f"- 房间历史索引：`{cache_index_str}`（覆盖 seq=1..{display_cache_seq}；日常直接回复无需读盘，仅需核对早期决议或长文时按索引按行读取）{report_note}"
            )
        elif skipped_reports:
            sections.append(f"- 说明：本轮已跳过 {len(skipped_reports)} 条长 `report` 消息以节省上下文。")

        if paused_owner_notice:
            sections.extend(["", paused_owner_notice])
        if collab_notice:
            sections.extend(["", collab_notice])

        sections.extend(
            [
                "",
                f"## 本轮新增消息（seq > {delivered_seq}）",
                "",
                delta_block,
                "",
                "## 本回合输出要求",
                "",
            ]
        )
        if is_chat_room:
            sections.extend(
                [
                    f"- **数学公式排版**：{MATH_FORMAT_RULE}",
                    "",
                    f"保持你的真实性格与长期记忆，自然回复主人与 {peer_name}；自由聊天室请始终保持 `\"reply_to\": null`（切勿填写或猜测 `msg_id`），且禁止输出 `ready_to_finish` / `approved_done`。末尾附且仅附一个 `coral-control` 块：",
                    "```coral-control",
                    f'{{"kind": "chat", "reply_to": null, "refs": [], "mentions": ["owner", "{other}"], "needs_owner_input": false}}',
                    "```",
                ]
            )
        else:
            sections.extend(
                [
                    f"- **数学公式排版**：{MATH_FORMAT_RULE}",
                    "",
                    f"保持你的真实性格与严谨度，结合上方增量继续推进任务。普通回复请保持 `\"reply_to\": null`（仅 `approved_done` / `approve_parallel` 时精确填对方 `msg_id`）。末尾附且仅附一个 `coral-control` 块：",
                    "```coral-control",
                    f'{{"kind": "{kind_choices_str}", "reply_to": null, "refs": [], "mentions": ["{other}"], "needs_owner_input": false, "owner_question": null}}',
                    "```",
                ]
            )
        prompt_text = "\n".join(sections)
        included = sorted({int(m.get("seq") or 0) for m in delta_embed} | unconsumed_seqs)
        return PromptBuildResult(
            prompt=prompt_text,
            context_mode="incremental",
            prompt_chars=len(prompt_text),
            window_size=len(delta_embed),
            cache_latest_seq=cache_latest_seq,
            included_seqs=included,
        )

    # ------------------------------------------------------------------
    # Mode B (bootstrap_indexed) & Mode C (full_legacy)
    # ------------------------------------------------------------------
    memory = load_agent_memory(
        agent,
        current_room_id=str(room.get("id") or "") or None,
        env=memory_env,
    )
    environ = memory_env if memory_env is not None else os.environ
    compact_q1_persona = (
        context_mode == "bootstrap_indexed"
        and agent == "xiaoqi"
        and str(environ.get("CORAL_Q1_COMPACT_PERSONA") or "").strip().lower() in ("1", "true", "yes")
    )

    if context_mode == "bootstrap_indexed":
        eligible = [
            m
            for m in messages
            if m.get("kind") != "report" and int(m.get("seq") or 0) not in unconsumed_seqs
        ]
        tail_limit = max(1, int(bootstrap_recent_messages))
        hot_tail = eligible[-tail_limit:]
        transcript_lines = [
            _format_transcript_entry(
                m,
                is_protected_owner=(m.get("sender") == "owner"),
                summarize_long_system=True,
                index_pointer_hint=cache_index_str,
                pointer_overrides=pointer_overrides,
            )
            for m in hot_tail
        ]
        transcript_block = (
            "\n\n".join(transcript_lines)
            if transcript_lines
            else ("（当前未消费主人消息已完整列于上方优先区）" if paused_owner_notice else "（暂无历史消息）")
        )
        window_size = len(hot_tail)
        included_seqs = sorted({int(m.get("seq") or 0) for m in hot_tail} | unconsumed_seqs)
    else:
        non_report_msgs = [m for m in messages if m.get("kind") != "report"]
        recent = list(non_report_msgs[-max_recent_messages:])
        recent_seqs = {int(m.get("seq") or 0) for m in recent}
        missing_unconsumed = [m for m in unconsumed_owner if int(m.get("seq") or 0) not in recent_seqs]
        combined = sorted(
            missing_unconsumed + recent,
            key=lambda m: int(m.get("seq") or 0),
        )
        transcript_lines = [
            _format_transcript_entry(
                m,
                is_protected_owner=(int(m.get("seq") or 0) in unconsumed_seqs and m.get("sender") == "owner"),
                summarize_long_system=False,
                pointer_overrides=pointer_overrides,
            )
            for m in combined
        ]
        transcript_block = "\n\n".join(transcript_lines) if transcript_lines else "（暂无历史消息）"
        window_size = len(combined)
        included_seqs = sorted({int(m.get("seq") or 0) for m in combined})

    if is_chat_room:
        sections = [
            f"# Coral Chat Hub 三人自由聊天室（第 {turn_no} 条自动回复｜不限总轮数）",
            "",
            f"- 你的身份：`{agent}`",
            f"- 聊天室：`{room.get('id')}`｜主题：{room.get('title')}",
            f"- 模式：自由聊天室（不限总轮数，每波最多自动接力 {room.get('burst_limit', 2)} 句后自动等待主人）",
            security_line,
        ]
    else:
        stage_label = f"｜Stage {stage_num}" if stage_num > 1 else ""
        sections = [
            f"# Coral Chat Hub 自动群聊任务（Turn {turn_no} / {room.get('max_turns')}{stage_label}｜不含主人发言）",
            "",
            f"- 你的身份：`{agent}`",
            f"- 房间：`{room.get('id')}`｜标题：{room.get('title')}",
            f"- 任务模式：`{room.get('task_mode')}`｜终止条件（stop_criteria）：{room.get('stop_criteria') or '双方达成一致并完成双签'}",
            security_line,
        ]

    if compact_q1_persona:
        sections.extend(
            [
                "",
                "- 角色灵魂：宿主机已常驻 `xiaoqi-persona` 全局规则，直接保持小七真实性格与记忆作答（免重复粘贴整份 SKILL.md）。",
            ]
        )
    elif memory.skill_text:
        sections.extend(
            [
                "",
                "## 你的真实角色灵魂（只读动态加载自 SKILL.md）",
                "",
                memory.skill_text,
            ]
        )
    else:
        sections.extend(["", f"- 角色设定：{fallback_role_desc}"])

    if memory.diary_pinned or memory.diary_recent:
        sections.extend(["", "## 你的长期记忆（置顶页 + 最近日记，只读唤醒）", ""])
        if memory.diary_pinned:
            sections.append(memory.diary_pinned)
            if memory.diary_recent:
                sections.append("")
        if memory.diary_recent:
            sections.append(memory.diary_recent)

    if memory.recent_rooms:
        sections.extend(
            [
                "",
                "## 近期跨房间共同战绩（只读摘要）",
                "",
                memory.recent_rooms,
            ]
        )

    if context_mode == "bootstrap_indexed":
        sections.extend(
            [
                "",
                "## 房间历史索引缓存（冷层按需查阅）",
                "",
                f"- 索引文件路径：`{cache_index_str}`（当前覆盖全房历史 `seq=1..{display_cache_seq}`）。",
                f"- 下方仅直喂最近热尾消息（最多 {max(1, int(bootstrap_recent_messages))} 条，已自动过滤占空间的 `report` 长汇报）以及完整的未消费主人消息。",
                "- 如需核对更早历史决议、完整长汇报或代码细节，请先读取上述 `index.md`，再按条目中的 `chunks/seq_XXXX_YYYY.md#Lstart-Lend` 精确按行号读取原文，切勿凭空猜测。",
            ]
        )

    if paused_owner_notice:
        sections.extend(["", paused_owner_notice])
    if collab_notice:
        sections.extend(["", collab_notice])

    ctx_heading = "## 群聊上下文（最近热尾，按时间顺序）" if context_mode == "bootstrap_indexed" else "## 群聊上下文（按时间顺序）"
    if is_chat_room:
        sections.extend(
            [
                "",
                ctx_heading,
                "",
                transcript_block,
                "",
                "## 本回合发言要求（自由聊天室）",
                "",
                f"1. 始终保持你自己的真实性格与长期记忆，以轻松自然、有活人感的中文和主人及 {peer_name} 互动交流、答疑或闲聊。",
                "2. **自由聊天室无需双签结案**：请始终保持 `\"reply_to\": null`（切勿填写或猜测 `msg_id`），请勿输出 `ready_to_finish` 或 `approved_done`，自然聊完本句即可。",
                f"3. **数学公式排版**：{MATH_FORMAT_RULE}",
                "4. **必须在回复最末尾附加且仅附加一个 `coral-control` JSON 代码块**（群聊展示时会自动隐藏）：",
                "```coral-control",
                f'{{"kind": "chat", "reply_to": null, "refs": [], "mentions": ["owner", "{other}"], "needs_owner_input": false}}',
                "```",
            ]
        )
    else:
        sections.extend(
            [
                "",
                ctx_heading,
                "",
                transcript_block,
                "",
                "## 本回合发言要求",
                "",
                f"1. 始终保持你自己的真实性格与长期记忆，结合以上群聊记录，以 `{agent}` 的身份给出专业、简洁、有实质推进的中文回复（面向主人与 {peer_name}）。",
                f"2. 双签状态提示：{ready_hint}",
                f"3. **数学公式排版**：{MATH_FORMAT_RULE}",
                "4. **必须在回复最末尾附加且仅附加一个 `coral-control` JSON 代码块**（群聊展示时会自动隐藏该代码块）：",
                "```coral-control",
                f'{{"kind": "{kind_choices_str}", "reply_to": null, "refs": [], "mentions": ["{other}"], "needs_owner_input": false, "owner_question": null}}',
                "```",
                f"   - `kind` 只能取：`{'` / `'.join(kind_choices_str.split('|'))}`。",
                "   - 当且仅当你认为已满足终止条件、准备提交给对方复核结案时使用 `ready_to_finish`（可在 `refs` 列出关键文件路径）。",
                "   - 当且仅当对方已发 `ready_to_finish` 且你认可结案时使用 `approved_done`，并把 `reply_to` 精确设为对方的 `msg_id`。",
                "   - 若当前需要主人拍板/补充信息后才能继续，请将 `\"needs_owner_input\": true` 并填写简短 `\"owner_question\"`（此时房间会自动暂停等待主人回复；严禁与 `ready_to_finish` / `approved_done` 同时使用）。",
            ]
        )

    prompt_text = "\n".join(sections)
    return PromptBuildResult(
        prompt=prompt_text,
        context_mode=context_mode,
        prompt_chars=len(prompt_text),
        window_size=window_size,
        cache_latest_seq=cache_latest_seq,
        included_seqs=included_seqs,
    )


def build_turn_prompt(
    *,
    agent: str,
    room: dict[str, Any],
    messages: list[dict[str, Any]],
    turn_no: int,
    max_recent_messages: int = 24,
    bootstrap_recent_messages: int = DEFAULT_BOOTSTRAP_RECENT_MESSAGES,
    memory_env: dict[str, str] | None = None,
    effective_write_scope: list[str] | None = None,
    workspace_dir: Any = None,
    permission_mode: str | None = None,
    unconsumed_owner_anchor_seq: int | None = None,
    pause_boundary_seq: int | None = None,
    current_stage: int | None = None,
    has_active_session: bool = False,
    last_delivered_seq: int | None = None,
    context_cache_index_path: Path | str | None = None,
    context_cache_latest_seq: int = 0,
    pointer_overrides: dict[int, str] | None = None,
    collab_mode: str = "sync",
    collab_state: dict[str, Any] | None = None,
    auto_parallel_enabled: bool = False,
) -> str:
    """Backward-compatible wrapper returning only the rendered prompt string."""
    return build_turn_prompt_ex(
        agent=agent,
        room=room,
        messages=messages,
        turn_no=turn_no,
        max_recent_messages=max_recent_messages,
        bootstrap_recent_messages=bootstrap_recent_messages,
        memory_env=memory_env,
        effective_write_scope=effective_write_scope,
        workspace_dir=workspace_dir,
        permission_mode=permission_mode,
        unconsumed_owner_anchor_seq=unconsumed_owner_anchor_seq,
        pause_boundary_seq=pause_boundary_seq,
        current_stage=current_stage,
        has_active_session=has_active_session,
        last_delivered_seq=last_delivered_seq,
        context_cache_index_path=context_cache_index_path,
        context_cache_latest_seq=context_cache_latest_seq,
        pointer_overrides=pointer_overrides,
        collab_mode=collab_mode,
        collab_state=collab_state,
        auto_parallel_enabled=auto_parallel_enabled,
    ).prompt
