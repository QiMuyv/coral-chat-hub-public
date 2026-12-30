"""Owner-only room title rename API tests (v1.11)."""
from __future__ import annotations

import json
import sqlite3

from conftest import create_room, get_messages


def _audit_rows(settings, room_id: str) -> list[dict]:
    con = sqlite3.connect(str(settings.db_path))
    try:
        rows = con.execute(
            "SELECT actor, payload_json FROM audit_events "
            "WHERE room_id=? AND event_type='room_title_updated' ORDER BY id",
            (room_id,),
        ).fetchall()
    finally:
        con.close()
    return [{"actor": actor, "payload": json.loads(payload)} for actor, payload in rows]


def test_room_title_update_auth_validation_and_persistence(hub_factory):
    with hub_factory(name="room_title_validation") as (client, tokens, headers, settings):
        created = create_room(client, headers, title="旧房间名", max_turns=6)
        rid = created["room"]["id"]
        url = f"/api/rooms/{rid}/title"
        initial_room = created["room"]

        # Auth: missing/wrong token 401; non-owner 403.
        assert client.put(url, json={"title": "新名"}).status_code == 401
        assert client.put(
            url, json={"title": "新名"}, headers={"Authorization": "Bearer wrong-token"}
        ).status_code == 401
        for role in ("xiaoqi", "xiaoyu"):
            denied = client.put(url, json={"title": "新名"}, headers=headers[role])
            assert denied.status_code == 403, f"{role}: {denied.text}"

        # Request validation: missing/null/non-string/unknown fields/bad JSON shapes 422.
        invalid_bodies = [
            {},
            {"title": None},
            {"title": 123},
            {"title": True},
            {"title": ["新名"]},
            {"title": "新名", "extra": 1},
            {"title": "新名", "room_id": rid},
        ]
        for body in invalid_bodies:
            resp = client.put(url, json=body, headers=headers["owner"])
            assert resp.status_code == 422, f"{body!r}: {resp.status_code} {resp.text}"
        for raw_body in ([], "not-an-object"):
            resp = client.put(url, json=raw_body, headers=headers["owner"])
            assert resp.status_code == 422, f"{raw_body!r}: {resp.status_code} {resp.text}"

        # Unknown room 404; invalid title still 422 before room lookup.
        assert client.put(
            "/api/rooms/R-MISSING-01/title", json={"title": "新名"}, headers=headers["owner"]
        ).status_code == 404
        assert client.put(
            url, json={"title": "   "}, headers=headers["owner"]
        ).status_code == 422

        # Valid rename trims surrounding whitespace and keeps unrelated fields/messages intact.
        renamed = client.put(
            url, json={"title": "  改进版 🐋 Room  "}, headers=headers["owner"]
        )
        assert renamed.status_code == 200, renamed.text
        payload = renamed.json()
        assert set(payload) == {"room"}
        room = payload["room"]
        assert room["title"] == "改进版 🐋 Room"
        assert room["version"] == initial_room["version"] + 1
        for key in (
            "id", "room_type", "status", "task_mode", "permission_mode", "max_turns",
            "stop_criteria", "starter", "adapter_xiaoqi", "adapter_xiaoyu",
            "current_stage", "expected_seq",
        ):
            assert room[key] == initial_room[key], key

        fetched = client.get(f"/api/rooms/{rid}", headers=headers["owner"])
        assert fetched.status_code == 200
        assert fetched.json()["room"]["title"] == "改进版 🐋 Room"
        assert fetched.json()["room"]["version"] == room["version"]
        messages = get_messages(client, headers, rid)
        assert [m["seq"] for m in messages] == [1]
        assert messages[0]["sender"] == "owner"

        audits = _audit_rows(settings, rid)
        assert audits == [
            {"actor": "owner", "payload": {"from": "旧房间名", "to": "改进版 🐋 Room"}}
        ]

        # Trimmed length boundary: 1..200 accepted; empty/201 rejected without side effects.
        long_title = "  " + "甲" * 200 + "  "
        at_limit = client.put(url, json={"title": long_title}, headers=headers["owner"])
        assert at_limit.status_code == 200, at_limit.text
        assert at_limit.json()["room"]["title"] == "甲" * 200
        assert len(at_limit.json()["room"]["title"]) == 200

        too_long = client.put(url, json={"title": "乙" * 201}, headers=headers["owner"])
        assert too_long.status_code == 422
        after_reject = client.get(f"/api/rooms/{rid}", headers=headers["owner"]).json()["room"]
        assert after_reject["title"] == "甲" * 200
        assert after_reject["version"] == room["version"] + 1
        assert len(_audit_rows(settings, rid)) == 2

        assert client.put(
            url, json={"title": "\t\n  "}, headers=headers["owner"]
        ).status_code == 422
        assert client.get(f"/api/rooms/{rid}", headers=headers["owner"]).json()["room"]["title"] == "甲" * 200


def test_room_title_update_is_idempotent_noop_without_audit_bump_or_broadcast(hub_factory, monkeypatch):
    with hub_factory(name="room_title_noop") as (client, tokens, headers, settings):
        created = create_room(client, headers, title="初始名称")
        rid = created["room"]["id"]
        url = f"/api/rooms/{rid}/title"
        service = client.app.state.service
        events: list[tuple[str, dict]] = []
        original_broadcast = service.events.broadcast

        async def spy_broadcast(room_id, event):
            events.append((room_id, event))
            await original_broadcast(room_id, event)

        monkeypatch.setattr(service.events, "broadcast", spy_broadcast)

        first = client.put(url, json={"title": "改后名称"}, headers=headers["owner"])
        assert first.status_code == 200, first.text
        first_room = first.json()["room"]
        assert first_room["title"] == "改后名称"
        assert first_room["version"] == created["room"]["version"] + 1
        assert len(events) == 1
        assert events[0][0] == rid
        assert events[0][1]["event"] == "room_updated"
        assert events[0][1]["room"]["title"] == "改后名称"
        audits = _audit_rows(settings, rid)
        assert len(audits) == 1

        # Same trimmed title (with surrounding spaces) is a pure no-op.
        same = client.put(url, json={"title": "  改后名称  "}, headers=headers["owner"])
        assert same.status_code == 200, same.text
        same_room = same.json()["room"]
        assert same_room["title"] == "改后名称"
        assert same_room["version"] == first_room["version"]
        assert len(events) == 1  # no extra room_updated broadcast
        assert len(_audit_rows(settings, rid)) == 1
        fetched = client.get(f"/api/rooms/{rid}", headers=headers["owner"]).json()["room"]
        assert fetched["title"] == "改后名称"
        assert fetched["version"] == first_room["version"]


def test_room_title_update_rejects_deleting_room_and_works_for_chat_rooms(hub_factory):
    with hub_factory(name="room_title_deleting") as (client, tokens, headers, settings):
        created = create_room(
            client, headers, title="删除中的房间", room_type="chat", max_turns=0
        )
        rid = created["room"]["id"]
        url = f"/api/rooms/{rid}/title"
        service = client.app.state.service
        service._deleting_rooms.add(rid)
        try:
            blocked = client.put(url, json={"title": "不应生效"}, headers=headers["owner"])
            assert blocked.status_code == 409, blocked.text
            assert client.get(f"/api/rooms/{rid}", headers=headers["owner"]).json()["room"]["title"] == "删除中的房间"
            assert _audit_rows(settings, rid) == []
        finally:
            service._deleting_rooms.discard(rid)

        # Chat rooms are renameable too.
        renamed = client.put(url, json={"title": "聊天新名"}, headers=headers["owner"])
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["room"]["title"] == "聊天新名"
        assert renamed.json()["room"]["room_type"] == "chat"
        assert get_messages(client, headers, rid)[0]["seq"] == 1


def test_room_title_update_broadcasts_room_updated_over_websocket(hub_factory):
    with hub_factory(name="room_title_ws") as (client, tokens, headers, settings):
        created = create_room(client, headers, title="重命名广播测试")
        rid = created["room"]["id"]
        ws_url = f"/ws/rooms/{rid}?token={tokens['owner']}"
        with client.websocket_connect(ws_url, headers={"origin": "http://127.0.0.1:5173"}) as ws:
            snapshot = ws.receive_json()
            assert snapshot["event"] == "room_snapshot"
            assert snapshot["room"]["title"] == "重命名广播测试"

            resp = client.put(
                f"/api/rooms/{rid}/title", json={"title": "广播后的新名"}, headers=headers["owner"]
            )
            assert resp.status_code == 200, resp.text
            event = ws.receive_json()
            assert event["event"] == "room_updated"
            assert event["room"]["id"] == rid
            assert event["room"]["title"] == "广播后的新名"
            assert event["room"]["version"] == created["room"]["version"] + 1
