"""Deterministic offline mock adapter used for tests/demo without API keys.

Script: first each agent sends a chat acknowledgement; once both agents have
spoken, the next agent emits ready_to_finish; the other approves it with a
reply_to bound to that exact message. With max_turns=2 the room naturally hits
PAUSED_LIMIT, and extend_turns(2) resumes into the ready/approve pair.
"""
from __future__ import annotations

import asyncio

from .base import BaseAdapter, DispatchContext, DispatchResult


class MockAdapter(BaseAdapter):
    name = "mock"

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        await asyncio.sleep(0)  # cooperative yield
        agent = ctx.agent
        other = ctx.other_agent
        messages = ctx.messages or []

        agent_messages = [m for m in messages if m.get("sender") in ("xiaoqi", "xiaoyu")]
        last_agent_msg = agent_messages[-1] if agent_messages else None

        if (
            last_agent_msg is not None
            and last_agent_msg.get("sender") != agent
            and last_agent_msg.get("kind") == "ready_to_finish"
        ):
            return DispatchResult(
                kind="approved_done",
                content=f"【Mock {agent}】已完成独立复核，认可交付并双签通过。",
                mentions=[last_agent_msg["sender"]],
                reply_to=last_agent_msg["msg_id"],
                refs=[],
                runtime_backend="mock",
                backend_note="deterministic offline mock adapter",
            )

        speakers = {m.get("sender") for m in agent_messages if m.get("kind") != "approved_done"}
        if {"xiaoqi", "xiaoyu"}.issubset(speakers):
            return DispatchResult(
                kind="ready_to_finish",
                content=(
                    f"【Mock {agent}】第 {ctx.turn_no} 回合：模拟交付物与证据已准备完毕，"
                    "申请双签结案。"
                ),
                mentions=[other],
                refs=[],
                runtime_backend="mock",
                backend_note="deterministic offline mock adapter",
            )

        return DispatchResult(
            kind="chat",
            content=f"【Mock {agent}】收到第 {ctx.turn_no} 回合任务：模拟确认群聊协作状态正常。",
            mentions=[other],
            refs=[],
            runtime_backend="mock",
            backend_note="deterministic offline mock adapter",
        )
