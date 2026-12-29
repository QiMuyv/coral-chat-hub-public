"""Regression tests: stale dispatch results/failures must broadcast `aborted`."""
from __future__ import annotations

import asyncio
import sqlite3
import threading

from backend.adapters import AdapterError, BaseAdapter, DispatchContext, DispatchResult

from conftest import create_room, get_messages, start_room, wait_for


class _GatedAdapter(BaseAdapter):
    name = "mock"

    def __init__(self, *, mode: str):
        self.mode = mode
        self.started = threading.Event()
        self.release = threading.Event()

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.started.set()
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        if self.mode == "failure":
            raise AdapterError("late stale failure")
        return DispatchResult(kind="chat", content="late stale result", runtime_backend="stale-test")

    async def cancel(self, dispatch_id: str) -> None:
        return None


def _dispatch_row(settings, room_id: str) -> dict:
    con = sqlite3.connect(str(settings.db_path))
    con.row_factory = sqlite3.Row
    try:
        row = con.execute("SELECT * FROM dispatches WHERE room_id=?", (room_id,)).fetchone()
        assert row is not None
        return dict(row)
    finally:
        con.close()


def _mark_room_paused_directly(settings, room_id: str) -> None:
    con = sqlite3.connect(str(settings.db_path))
    try:
        con.execute(
            "UPDATE rooms SET status='PAUSED_BY_OWNER', active_speaker=NULL, "
            "collab_state_json=CASE WHEN room_type='task' THEN '{}' ELSE collab_state_json END, "
            "version=version+1 WHERE id=?",
            (room_id,),
        )
        con.commit()
    finally:
        con.close()


def _install_event_recorder(client, monkeypatch, events: list[dict]):
    service = client.app.state.service
    original = service.events.broadcast

    async def record(room_id: str, event: dict):
        events.append(dict(event))
        await original(room_id, event)

    monkeypatch.setattr(service.events, "broadcast", record)


def _aborted_events(events: list[dict], room_id: str) -> list[dict]:
    return [
        e for e in events
        if e.get("event") == "dispatch_status"
        and e.get("room_id") == room_id
        and e.get("agent") == "xiaoyu"
        and e.get("status") == "aborted"
    ]


def test_stale_result_discard_broadcasts_aborted(hub_factory, monkeypatch):
    adapter = _GatedAdapter(mode="result")
    with hub_factory(name="stale_result", overrides={("xiaoyu", "mock"): adapter}) as (
        client, _tokens, headers, settings
    ):
        events: list[dict] = []
        _install_event_recorder(client, monkeypatch, events)
        created = create_room(
            client, headers, title="stale result", starter="xiaoyu", max_turns=6,
            adapter_xiaoqi="manual", adapter_xiaoyu="mock",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        assert adapter.started.wait(3.0), "xiaoyu dispatch never started"

        _mark_room_paused_directly(settings, rid)
        adapter.release.set()

        aborted = wait_for(
            lambda: _aborted_events(events, rid),
            timeout=4.0,
            message="stale result did not broadcast dispatch_status aborted",
        )[0]
        assert aborted["detail"] == "stale_or_aborted"
        assert aborted["turn_no"] == 1
        row = _dispatch_row(settings, rid)
        assert row["status"] == "aborted"
        assert row["error"] == "stale or aborted response discarded"
        assert all(m["sender"] != "xiaoyu" for m in get_messages(client, headers, rid))


def test_stale_failure_discard_broadcasts_aborted(hub_factory, monkeypatch):
    adapter = _GatedAdapter(mode="failure")
    with hub_factory(name="stale_failure", overrides={("xiaoyu", "mock"): adapter}) as (
        client, _tokens, headers, settings
    ):
        events: list[dict] = []
        _install_event_recorder(client, monkeypatch, events)
        created = create_room(
            client, headers, title="stale failure", starter="xiaoyu", max_turns=6,
            adapter_xiaoqi="manual", adapter_xiaoyu="mock",
        )
        rid = created["room"]["id"]
        start_room(client, headers, rid)
        assert adapter.started.wait(3.0), "xiaoyu dispatch never started"

        _mark_room_paused_directly(settings, rid)
        adapter.release.set()

        aborted = wait_for(
            lambda: _aborted_events(events, rid),
            timeout=4.0,
            message="stale failure did not broadcast dispatch_status aborted",
        )[0]
        assert aborted["detail"] == "stale_or_aborted"
        assert aborted["turn_no"] == 1
        row = _dispatch_row(settings, rid)
        assert row["status"] == "aborted"
        assert row["error"] == "stale or aborted failure discarded"
        assert not any(e.get("event") == "report_ready" for e in events)
        assert all(m["sender"] != "xiaoyu" for m in get_messages(client, headers, rid))
