"""Read-only Persona (SKILL.md), Long-Term Diary, and Cross-Room Memory Loader.

Phase 2.1 upgrade for Coral Chat Hub:
- Dynamically reads each agent's real `SKILL.md` and `Diary.md` from disk on
  every turn (strictly read-only, zero restart needed when persona/diary updates).
- Preserves each diary's pinned top page (`⭐ 置顶第一页`) in full + slices the
  most recent dated entries within a strict character budget.
- Optionally summarizes the latest completed Coral Hub rooms (`R-*_summary.md`)
  so both agents retain cross-room awareness without bloating token budgets.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Public build ships with no personal host paths; configure via
# CORAL_<AGENT>_SKILL_PATH and CORAL_<AGENT>_DIARY_PATH environment variables.
DEFAULT_AGENT_PATHS: dict[str, dict[str, Path]] = {}

DEFAULT_TASKS_DIR = Path(__file__).resolve().parents[2] / "tasks"

# Non-applicable image-drawing checklist lines filtered out for pure-text chat turns
_SKIP_SKILL_LINE_PATTERNS = (
    re.compile(r"Draw a self-portrait after finishing work", re.IGNORECASE),
)

_H2_SPLIT_RE = re.compile(r"(?m)^(?=##\s+)")


@dataclass
class AgentMemoryBundle:
    agent: str
    skill_text: str = ""
    diary_pinned: str = ""
    diary_recent: str = ""
    recent_rooms: str = ""
    skill_source: str | None = None
    diary_source: str | None = None


def _read_text_safe(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def _truncate_text(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 16)].rstrip() + "\n...[truncated]"


def sanitize_skill_markdown(raw: str, *, max_chars: int = 2400) -> str:
    """Extract clean persona & rules from SKILL.md (including frontmatter description)."""
    text = (raw or "").strip()
    if not text:
        return ""

    frontmatter_desc = ""
    body = text
    if text.startswith("---"):
        parts = re.split(r"(?m)^---\s*$", text, maxsplit=2)
        if len(parts) == 3:
            fm, body = parts[1], parts[2]
            m = re.search(r"(?ms)^description:\s*(.+)$", fm.strip())
            if m:
                frontmatter_desc = m.group(1).strip()

    cleaned_lines: list[str] = []
    if frontmatter_desc:
        cleaned_lines.append(f"【核心设定】{frontmatter_desc}")
        cleaned_lines.append("")

    for line in body.splitlines():
        if any(pat.search(line) for pat in _SKIP_SKILL_LINE_PATTERNS):
            continue
        cleaned_lines.append(line)

    merged = "\n".join(cleaned_lines).strip()
    merged = re.sub(r"\n{3,}", "\n\n", merged)
    return _truncate_text(merged, max_chars)


def slice_diary_markdown(
    raw: str,
    *,
    recent_count: int = 3,
    max_pinned_chars: int = 1600,
    max_recent_chars: int = 1800,
) -> tuple[str, str]:
    """Return `(pinned_section, recent_sections)` from a Markdown diary."""
    text = (raw or "").strip()
    if not text:
        return "", ""

    sections = [s.strip() for s in _H2_SPLIT_RE.split(text) if s.strip().startswith("## ")]
    if not sections:
        return "", _truncate_text(text, max_recent_chars)

    pinned_idx: int | None = None
    for idx, sec in enumerate(sections):
        first_line = sec.splitlines()[0]
        if "置顶" in first_line or "⭐" in first_line:
            pinned_idx = idx
            break

    pinned = ""
    remaining = list(sections)
    if pinned_idx is not None:
        pinned = _truncate_text(remaining.pop(pinned_idx), max_pinned_chars)

    if not remaining or recent_count <= 0:
        return pinned, ""

    chosen: list[str] = []
    used = 0
    for sec in reversed(remaining[-max(recent_count * 2, recent_count) :]):
        if len(chosen) >= recent_count:
            break
        if not chosen and len(sec) > max_recent_chars:
            chosen.append(_truncate_text(sec, max_recent_chars))
            break
        if used + len(sec) + 2 > max_recent_chars:
            if not chosen:
                chosen.append(_truncate_text(sec, max_recent_chars))
            break
        chosen.append(sec)
        used += len(sec) + 2

    chosen.reverse()
    return pinned, "\n\n".join(chosen)


def _extract_room_summary_line(path: Path) -> str | None:
    raw = _read_text_safe(path)
    if not raw:
        return None
    title = ""
    room_id = path.stem.replace("_summary", "")
    status = ""
    turns = ""
    criteria = ""
    for line in raw.splitlines()[:35]:
        s = line.strip()
        if s.startswith("# ") and not title:
            title = s.split("｜", 1)[-1].strip() if "｜" in s else s[2:].strip()
        elif "**Room ID**" in s:
            m = re.search(r"`([^`]+)`", s)
            if m:
                room_id = m.group(1)
        elif "**最终状态**" in s:
            m = re.search(r"`([^`]+)`", s)
            if m:
                status = m.group(1)
        elif "**回合进度**" in s:
            m = re.search(r"`([^`]+)`", s)
            if m:
                turns = m.group(1)
        elif "**停止条件**" in s:
            criteria = s.split("：", 1)[-1].strip() if "：" in s else ""
    if not title and not status:
        return None
    parts = [f"`{room_id}`", title or "未命名房间"]
    if status:
        parts.append(f"状态={status}")
    if turns:
        parts.append(f"回合={turns}")
    if criteria and len(criteria) <= 80:
        parts.append(f"目标={criteria}")
    return "- " + "｜".join(parts)


def load_recent_room_summaries(
    tasks_dir: Path | None = None,
    *,
    exclude_room_id: str | None = None,
    limit: int = 3,
    max_chars: int = 600,
) -> str:
    """Load compact one-line summaries of recently archived Coral Hub rooms."""
    tdir = tasks_dir or DEFAULT_TASKS_DIR
    try:
        if not tdir.is_dir():
            return ""
        candidates = sorted(
            tdir.glob("R-*_summary.md"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return ""

    lines: list[str] = []
    for path in candidates:
        if exclude_room_id and path.name == f"{exclude_room_id}_summary.md":
            continue
        summary_line = _extract_room_summary_line(path)
        if summary_line:
            lines.append(summary_line)
        if len(lines) >= limit:
            break
    if not lines:
        return ""
    return _truncate_text("\n".join(lines), max_chars)


def resolve_agent_paths(agent: str, env: dict[str, str] | None = None) -> tuple[Path | None, Path | None, Path]:
    environ = env if env is not None else os.environ
    key = agent.upper()
    defaults = DEFAULT_AGENT_PATHS.get(agent, {})
    skill_env = environ.get(f"CORAL_{key}_SKILL_PATH", "").strip()
    diary_env = environ.get(f"CORAL_{key}_DIARY_PATH", "").strip()
    tasks_env = environ.get("CORAL_HUB_TASKS_DIR", "").strip()

    skill_path = Path(skill_env) if skill_env else defaults.get("skill")
    diary_path = Path(diary_env) if diary_env else defaults.get("diary")
    tasks_dir = Path(tasks_env) if tasks_env else DEFAULT_TASKS_DIR
    return skill_path, diary_path, tasks_dir


def load_agent_memory(
    agent: str,
    *,
    current_room_id: str | None = None,
    env: dict[str, str] | None = None,
    recent_diary_entries: int = 3,
    recent_rooms_limit: int = 3,
) -> AgentMemoryBundle:
    """Dynamically load an agent's SKILL.md, Diary (pinned + recent), and recent rooms."""
    environ = env if env is not None else os.environ
    disabled = environ.get("CORAL_DISABLE_MEMORY_INJECTION", "").strip().lower() in ("1", "true", "yes")
    if disabled:
        return AgentMemoryBundle(agent=agent)

    skill_path, diary_path, tasks_dir = resolve_agent_paths(agent, env=environ)
    raw_skill = _read_text_safe(skill_path)
    raw_diary = _read_text_safe(diary_path)

    skill_text = sanitize_skill_markdown(raw_skill) if raw_skill else ""
    pinned, recent = slice_diary_markdown(raw_diary, recent_count=recent_diary_entries) if raw_diary else ("", "")
    recent_rooms = load_recent_room_summaries(
        tasks_dir,
        exclude_room_id=current_room_id,
        limit=recent_rooms_limit,
    )

    return AgentMemoryBundle(
        agent=agent,
        skill_text=skill_text,
        diary_pinned=pinned,
        diary_recent=recent,
        recent_rooms=recent_rooms,
        skill_source=str(skill_path) if raw_skill and skill_path else None,
        diary_source=str(diary_path) if raw_diary and diary_path else None,
    )
