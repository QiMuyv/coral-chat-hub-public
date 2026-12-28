"""Manual adapter placeholder: the turn waits for its role token to post a message."""
from __future__ import annotations

from .base import AdapterUnavailable, BaseAdapter, DispatchContext, DispatchResult


class ManualAdapter(BaseAdapter):
    name = "manual"

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        raise AdapterUnavailable("Manual adapter does not dispatch automatically; waiting for a manual API message.")
