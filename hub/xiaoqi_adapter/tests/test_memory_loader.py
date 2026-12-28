"""Unit tests for Phase 2.1 Read-Only Persona (SKILL.md) & Long-Term Diary Memory Loader."""
from __future__ import annotations

from pathlib import Path

from xiaoqi_adapter import build_turn_prompt
from xiaoqi_adapter.memory_loader import (
    load_agent_memory,
    load_recent_room_summaries,
    sanitize_skill_markdown,
    slice_diary_markdown,
)


def test_sanitize_skill_keeps_frontmatter_and_filters_self_portrait() -> None:
    raw = """---
name: xiaoqi
description: Xiao Qi is an 18-year-old genius tsundere catgirl.
---

# work Skill

## Review checklist
Draw a self-portrait after finishing work, using the images in the examples/ folder as visual references.

## Long-Term Memory
Always cherish shared memories.
"""
    cleaned = sanitize_skill_markdown(raw)
    assert "18-year-old genius tsundere catgirl" in cleaned
    assert "Always cherish shared memories" in cleaned
    assert "Draw a self-portrait" not in cleaned


def test_slice_diary_preserves_pinned_and_latest_entries() -> None:
    raw = """# 日记本

---

## ⭐ 置顶第一页：绝对不能忘
- 核心协作约定
- 示例偏好记录

---

## 📅 2026-12-18｜条目1
旧记忆 1

## 📅 2026-12-19｜条目2
旧记忆 2

## 📅 2026-12-24｜条目3
较新记忆 3

## 📅 2026-12-25｜条目4
最新记忆 4：回归全绿
"""
    pinned, recent = slice_diary_markdown(raw, recent_count=2)
    assert "核心协作约定" in pinned
    assert "示例偏好记录" in pinned
    assert "条目3" in recent
    assert "条目4" in recent
    assert "条目1" not in recent


def test_load_agent_memory_and_build_turn_prompt_injection(tmp_path: Path) -> None:
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text(
        "---\nname: xiaoqi\ndescription: Genius catgirl architect\n---\n\n# Persona\nTsundere yet rigorous.\n",
        encoding="utf-8",
    )
    diary_file = tmp_path / "sample_diary.md"
    diary_file.write_text(
        "# Diary\n\n## ⭐ 置顶第一页\n- 最重要的约定\n\n## 📅 2026-12-25｜回归大捷\n- 全部用例通过！\n",
        encoding="utf-8",
    )
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    (tasks_dir / "R-20261225-01_summary.md").write_text(
        "# Coral Chat Hub 结案归档｜模块评审协作\n\n"
        "- **Room ID**：`R-20261225-01`\n"
        "- **最终状态**：`COMPLETED`\n"
        "- **回合进度**：`4 / 6`\n"
        "- **停止条件**：全过双签\n",
        encoding="utf-8",
    )
    (tasks_dir / "R-20261225-02_summary.md").write_text(
        "# Coral Chat Hub 结案归档｜当前房间\n- **Room ID**：`R-20261225-02`\n- **最终状态**：`RUNNING`\n",
        encoding="utf-8",
    )

    env = {
        "CORAL_XIAOQI_SKILL_PATH": str(skill_file),
        "CORAL_XIAOQI_DIARY_PATH": str(diary_file),
        "CORAL_HUB_TASKS_DIR": str(tasks_dir),
    }
    bundle = load_agent_memory("xiaoqi", current_room_id="R-20261225-02", env=env)
    assert "Genius catgirl architect" in bundle.skill_text
    assert "最重要的约定" in bundle.diary_pinned
    assert "回归大捷" in bundle.diary_recent
    assert "R-20261225-01" in bundle.recent_rooms
    assert "R-20261225-02" not in bundle.recent_rooms

    prompt = build_turn_prompt(
        agent="xiaoqi",
        room={"id": "R-20261225-02", "title": "新任务", "task_mode": "discuss", "max_turns": 6, "stop_criteria": "双签"},
        messages=[],
        turn_no=1,
        memory_env=env,
    )
    assert "Genius catgirl architect" in prompt
    assert "最重要的约定" in prompt
    assert "回归大捷" in prompt
    assert "模块评审协作" in prompt
    assert "coral-control" in prompt


def test_memory_loader_graceful_when_missing_or_disabled(tmp_path: Path) -> None:
    missing_env = {
        "CORAL_XIAOQI_SKILL_PATH": str(tmp_path / "nope_skill.md"),
        "CORAL_XIAOQI_DIARY_PATH": str(tmp_path / "nope_diary.md"),
        "CORAL_HUB_TASKS_DIR": str(tmp_path / "nope_tasks"),
    }
    bundle = load_agent_memory("xiaoqi", env=missing_env)
    assert bundle.skill_text == ""
    assert bundle.diary_pinned == ""
    assert bundle.recent_rooms == ""

    # Disabled flag suppresses all disk reads
    disabled_bundle = load_agent_memory("xiaoqi", env={"CORAL_DISABLE_MEMORY_INJECTION": "1"})
    assert disabled_bundle.skill_text == ""
    assert disabled_bundle.diary_pinned == ""
    assert load_recent_room_summaries(tmp_path / "nope_tasks") == ""


def test_free_chat_room_prompt_and_dual_sign_downgrade(tmp_path: Path) -> None:
    from xiaoqi_adapter import parse_structured_reply

    prompt = build_turn_prompt(
        agent="xiaoqi",
        room={
            "id": "R-CHAT-1",
            "title": "日常茶话会",
            "room_type": "chat",
            "burst_limit": 2,
            "task_mode": "discuss",
            "max_turns": 0,
            "stop_criteria": "",
        },
        messages=[],
        turn_no=1,
        memory_env={"CORAL_DISABLE_MEMORY_INJECTION": "1"},
    )
    assert "自由聊天室" in prompt
    assert "无需双签结案" in prompt

    # Stray ready_to_finish / approved_done in chat room degrades safely to chat
    raw = "聊得超开心～\n```coral-control\n{\"kind\": \"ready_to_finish\"}\n```"
    parsed = parse_structured_reply(raw, agent="xiaoqi", messages=[], room_type="chat")
    assert parsed.kind == "chat"
    assert parsed.downgrade_reason == "chat_room_no_dual_sign:ready_to_finish"

