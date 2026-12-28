"""ReportCard construction and read-only Markdown archive export."""
from __future__ import annotations

from .turns import count_formal_turns, normalize_permission_mode
from .util import now_iso


def build_report(
    room: dict,
    messages: list[dict],
    summary_path: str,
    *,
    stages: list[dict] | None = None,
) -> dict:
    """Build the canonical ReportCard object defined in API_CONTRACT.md (v1.4)."""
    current_stage = int(room.get("current_stage") or 1)
    stage_messages = [m for m in messages if int(m.get("stage", 1) or 1) == current_stage]
    scope_msgs = stage_messages if stage_messages else messages

    ready_msgs = [m for m in scope_msgs if m.get("kind") == "ready_to_finish"]
    approved_msgs = [m for m in scope_msgs if m.get("kind") == "approved_done"]
    approved = approved_msgs[-1] if approved_msgs else None
    ready = None
    if approved and approved.get("reply_to"):
        ready = next((m for m in ready_msgs if m.get("msg_id") == approved.get("reply_to")), None)
    if ready is None and ready_msgs:
        ready = ready_msgs[-1]

    deliverables = list(ready.get("refs", [])) if ready else []
    status = room.get("status")
    if status == "COMPLETED":
        open_risks: list[str] = []
    else:
        reason = room.get("last_reason") or f"room ended in {status}"
        open_risks = [reason]

    # SSOT: always derive formal turn count from committed formal agent messages.
    formal_turns = count_formal_turns(messages, room=room)

    return {
        "room_id": room.get("id"),
        "final_status": status,
        "turn_count": int(formal_turns),
        "max_turns": int(room.get("max_turns", 0)),
        "current_stage": current_stage,
        "permission_mode": normalize_permission_mode(room.get("permission_mode"), default="read_only"),
        "ready_msg_id": ready.get("msg_id") if ready else None,
        "approved_msg_id": approved.get("msg_id") if approved else None,
        "deliverables": deliverables,
        "open_risks": open_risks,
        "stages": list(stages or room.get("stages") or []),
        "summary_md_path": summary_path,
        "generated_at": now_iso(),
    }


def _enforcement_summary(permission_mode: str) -> str:
    mode = normalize_permission_mode(permission_mode, default="read_only")
    if mode == "full_rw":
        return "小雨：DSH `danger-full-access`（`--approval-policy never`，无 OS 级黑名单拦截）｜小七：Antigravity Q1 提示词软约束"
    if mode == "workspace_rw":
        return "小雨：DSH `workspace-write` 进程沙盒（含 OS temp 例外）｜小七：Antigravity Q1 提示词软约束"
    return "小雨：DSH `read-only` 进程只读｜小七：Antigravity Q1 提示词软约束"


def render_summary_markdown(room: dict, messages: list[dict], report: dict) -> str:
    """Human-readable read-only archive generated from SQLite truth."""
    perm_mode = normalize_permission_mode(
        report.get("permission_mode") or room.get("permission_mode"), default="read_only"
    )
    current_stage = int(report.get("current_stage") or room.get("current_stage") or 1)
    lines = [
        f"# Coral Chat Hub 结案归档｜{room.get('title', '')}",
        "",
        f"> 自动生成：{report.get('generated_at')}｜只读归档，不反向修改历史 `inbox/*.md` 或旧任务卡。",
        "",
        "## 1. 房间概要",
        "",
        f"- **Room ID**：`{room.get('id')}`",
        f"- **最终状态**：`{report.get('final_status')}`",
        f"- **当前阶段**：`Stage {current_stage}`",
        f"- **权限档位**：`{perm_mode}`（{_enforcement_summary(perm_mode)}）",
        f"- **任务模式 / 超时**：`{room.get('task_mode')}` / `{room.get('turn_timeout_sec')}s`",
        f"- **正式回合进度（SSOT，不含主人/系统/失败回合）**：`{report.get('turn_count')} / {report.get('max_turns')}`",
        f"- **发起人 / 首发**：`{room.get('starter')}`",
        f"- **停止条件**：{room.get('stop_criteria') or '（未填写）'}",
        f"- **创建 / 更新**：`{room.get('created_at')}` / `{room.get('updated_at')}`",
        "",
        "## 2. 双签与交付",
        "",
        f"- **当前阶段 ready_to_finish msg_id**：`{report.get('ready_msg_id')}`",
        f"- **当前阶段 approved_done msg_id**：`{report.get('approved_msg_id')}`",
    ]
    stages = report.get("stages") or []
    if stages:
        lines.append("- **各阶段双签不可变归档**：")
        for st in stages:
            lines.append(
                f"  - Stage {st.get('stage')}: start_seq={st.get('start_seq')}, "
                f"start_turn={st.get('start_turn')}, "
                f"ready=`{st.get('ready_msg_id')}`, approved=`{st.get('approved_msg_id')}`, "
                f"completed_at=`{st.get('completed_at')}`"
            )
    deliverables = report.get("deliverables") or []
    if deliverables:
        lines.append("- **交付物引用**：")
        lines.extend(f"  - `{d}`" for d in deliverables)
    else:
        lines.append("- **交付物引用**：无（或未在 ready_to_finish.refs 中声明）")
    risks = report.get("open_risks") or []
    lines.append("- **未决风险**：" + ("无" if not risks else ""))
    lines.extend(f"  - {r}" for r in risks)
    lines.append(f"- **Markdown 归档路径**：`{report.get('summary_md_path')}`")
    lines.extend(["", "## 3. 群聊记录（SQLite 真相源导出）", ""])
    for m in messages:
        st_tag = f" · stage {m.get('stage', 1)}" if current_stage > 1 or int(m.get("stage", 1) or 1) > 1 else ""
        lines.append(
            f"### [{m.get('seq')}] {m.get('sender')} · `{m.get('kind')}` · turn {m.get('turn_no')}{st_tag} · {m.get('created_at')}"
        )
        if m.get("reply_to"):
            lines.append("")
            lines.append(f"> reply_to: `{m.get('reply_to')}`")
        if m.get("refs"):
            lines.append("")
            lines.append("> refs: " + ", ".join(f"`{r}`" for r in m.get("refs", [])))
        lines.extend(["", str(m.get("content", "")), ""])
    lines.append("---")
    lines.append("")
    lines.append("_本文件由 Coral Chat Hub 后端在房间进入完结/暂停状态时单向导出；SQLite（`hub/data/coral_hub.db`）是唯一真相源。_")
    lines.append("")
    return "\n".join(lines)
