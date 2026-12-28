"""In-process WebSocket room hub (single uvicorn worker)."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import WebSocket


class EventBus:
    def __init__(self) -> None:
        self._rooms: dict[str, set[WebSocket]] = {}

    def register(self, room_id: str, websocket: WebSocket) -> None:
        self._rooms.setdefault(room_id, set()).add(websocket)

    def unregister(self, room_id: str, websocket: WebSocket) -> None:
        bucket = self._rooms.get(room_id)
        if bucket is not None:
            bucket.discard(websocket)
            if not bucket:
                self._rooms.pop(room_id, None)

    async def broadcast(self, room_id: str, event: dict[str, Any]) -> None:
        bucket = list(self._rooms.get(room_id, ()))
        if not bucket:
            return
        for websocket in bucket:
            try:
                await websocket.send_json(event)
            except Exception:
                self.unregister(room_id, websocket)

    async def close_room(self, room_id: str, code: int = 4004) -> None:
        """Drop and close all sockets after a terminal room event (e.g. room_deleted)."""
        bucket = list(self._rooms.pop(room_id, set()))
        for websocket in bucket:
            try:
                await websocket.close(code=code)
            except Exception:
                pass

    def connection_count(self, room_id: str) -> int:
        return len(self._rooms.get(room_id, ()))
