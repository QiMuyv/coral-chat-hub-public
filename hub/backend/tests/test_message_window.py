from __future__ import annotations

from conftest import create_room, get_messages, get_room

PAGE_KEYS = {
    "messages",
    "mode",
    "has_more",
    "oldest_seq",
    "latest_seq",
    "room_latest_seq",
    "signals",
}
SIGNAL_KEYS = {"latest_ready_to_finish", "latest_ready_to_parallel"}
MESSAGE_KEYS = {
    "room_id",
    "seq",
    "msg_id",
    "sender",
    "mentions",
    "kind",
    "reply_to",
    "turn_no",
    "stage",
    "content",
    "refs",
    "created_at",
}


def _seed_messages(
    client,
    room_id: str,
    start_seq: int,
    count: int,
    *,
    stage: int = 1,
    kind: str = "chat",
    sender: str = "xiaoyu",
) -> None:
    now = "2026-12-27T22:00:00+08:00"
    with client.app.state.db.transaction() as conn:
        for offset in range(count):
            seq = start_seq + offset
            conn.execute(
                "INSERT INTO messages(room_id,seq,msg_id,sender,mentions_json,kind,reply_to,turn_no,stage,content,refs_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    room_id,
                    seq,
                    f"m-{room_id}-{seq}",
                    sender,
                    "[]",
                    kind,
                    None,
                    0,
                    stage,
                    f"消息 {seq}",
                    "[]",
                    now,
                ),
            )


def _set_current_stage(client, room_id: str, stage: int) -> None:
    with client.app.state.db.transaction() as conn:
        conn.execute("UPDATE rooms SET current_stage=? WHERE id=?", (stage, room_id))


def _get(client, headers, room_id: str, query: str = ""):
    url = f"/api/rooms/{room_id}/messages"
    if query:
        url += f"?{query}"
    resp = client.get(url, headers=headers["owner"])
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_messages_tail_window_and_legacy_after_seq(hub_factory):
    with hub_factory(name="window") as (client, tokens, headers, settings):
        room = create_room(client, headers, title="窗口兼容")["room"]
        rid = room["id"]
        _seed_messages(client, rid, 2, 60)  # seq 1..61 total

        # Legacy explicit after_seq (used by existing tests/fixtures): 100% unchanged.
        legacy = _get(client, headers, rid, "after_seq=0&limit=200")
        assert set(legacy) == PAGE_KEYS
        assert legacy["mode"] == "after" and legacy["has_more"] is False
        assert [m["seq"] for m in legacy["messages"]] == list(range(1, 62))
        assert legacy["oldest_seq"] == 1 and legacy["latest_seq"] == 61
        assert legacy["room_latest_seq"] == 61
        assert all(set(m) == MESSAGE_KEYS for m in legacy["messages"][:3])
        # Bottom-level conftest helper still sees the classic {"messages": [...]} contract.
        assert [m["seq"] for m in get_messages(client, headers, rid)] == list(range(1, 62))

        # Bare GET defaults to tail window of 30 newest messages (never loads full history).
        tail = _get(client, headers, rid)
        assert tail["mode"] == "tail" and tail["has_more"] is True
        assert [m["seq"] for m in tail["messages"]] == list(range(32, 62))
        assert tail["oldest_seq"] == 32 and tail["latest_seq"] == 61
        assert tail["room_latest_seq"] == 61

        # limit alone also stays in tail mode with the new window default.
        page50 = _get(client, headers, rid, "limit=50")
        assert page50["mode"] == "tail" and page50["has_more"] is True
        assert [m["seq"] for m in page50["messages"]] == list(range(12, 62))

        explicit_tail = _get(client, headers, rid, "tail=true&limit=10")
        assert explicit_tail["mode"] == "tail" and explicit_tail["has_more"] is True
        assert [m["seq"] for m in explicit_tail["messages"]] == list(range(52, 62))
        assert explicit_tail["oldest_seq"] == 52 and explicit_tail["latest_seq"] == 61

        # Explicit tail=false preserves the old forward-first-page behavior.
        legacy_default = _get(client, headers, rid, "tail=false")
        assert legacy_default["mode"] == "after" and legacy_default["has_more"] is False
        assert [m["seq"] for m in legacy_default["messages"]] == list(range(1, 62))

        forward = _get(client, headers, rid, "after_seq=0&limit=10")
        assert forward["mode"] == "after" and forward["has_more"] is True
        assert [m["seq"] for m in forward["messages"]] == list(range(1, 11))
        assert forward["oldest_seq"] == 1 and forward["latest_seq"] == 10
        assert forward["room_latest_seq"] == 61

        tail_after = _get(client, headers, rid, "after_seq=55&limit=100")
        assert tail_after["has_more"] is False
        assert [m["seq"] for m in tail_after["messages"]] == list(range(56, 62))

        # Legacy HubService.list_messages keeps returning a plain list.
        service = client.app.state.service
        assert [m["seq"] for m in service.list_messages("owner", rid, 0, 5)] == [1, 2, 3, 4, 5]

        # Room keys are untouched (existing test_acceptance strict key-set invariant).
        rest_room = get_room(client, headers, rid)["room"]
        assert "signals" not in rest_room and "room_latest_seq" not in rest_room


def test_messages_before_pagination_walks_back_without_gap_or_duplicate(hub_factory):
    with hub_factory(name="before") as (client, tokens, headers, settings):
        rid = create_room(client, headers, title="向前分页")["room"]["id"]
        _seed_messages(client, rid, 2, 69)  # seq 1..70

        p1 = _get(client, headers, rid, "tail=true&limit=30")
        assert [m["seq"] for m in p1["messages"]] == list(range(41, 71))
        assert p1["has_more"] is True and p1["oldest_seq"] == 41

        p2 = _get(client, headers, rid, f"before_seq={p1['oldest_seq']}&limit=30")
        assert p2["mode"] == "before" and p2["has_more"] is True
        assert [m["seq"] for m in p2["messages"]] == list(range(11, 41))
        assert p2["oldest_seq"] == 11 and p2["latest_seq"] == 40
        assert p2["room_latest_seq"] == 70

        p3 = _get(client, headers, rid, f"before_seq={p2['oldest_seq']}&limit=30")
        assert p3["mode"] == "before" and p3["has_more"] is False
        assert [m["seq"] for m in p3["messages"]] == list(range(1, 11))
        assert p3["oldest_seq"] == 1 and p3["latest_seq"] == 10

        collected = [m["seq"] for page in (p3, p2, p1) for m in page["messages"]]
        assert collected == list(range(1, 71))
        assert len(set(collected)) == 70

        # before_seq=1 yields a valid empty page while room_latest_seq stays authoritative.
        empty = _get(client, headers, rid, "before_seq=1&limit=10")
        assert empty["messages"] == [] and empty["has_more"] is False
        assert empty["oldest_seq"] is None and empty["latest_seq"] is None
        assert empty["room_latest_seq"] == 70
        assert set(empty["signals"]) == SIGNAL_KEYS

        # before_seq far past the tail returns the newest page in ascending order.
        over_tail = _get(client, headers, rid, "before_seq=1000&limit=5")
        assert [m["seq"] for m in over_tail["messages"]] == [66, 67, 68, 69, 70]
        assert over_tail["has_more"] is True


def test_messages_window_param_validation_and_errors(hub_factory):
    with hub_factory(name="validate") as (client, tokens, headers, settings):
        rid = create_room(client, headers, title="参数校验")["room"]["id"]
        _seed_messages(client, rid, 2, 5)

        for query in (
            "after_seq=0&before_seq=5",
            "tail=true&after_seq=0",
            "tail=true&before_seq=5&limit=10",
            "after_seq=-1",
            "before_seq=0",
            "limit=0",
            "limit=501",
        ):
            resp = client.get(f"/api/rooms/{rid}/messages?{query}", headers=headers["owner"])
            assert resp.status_code == 422, (query, resp.status_code, resp.text)

        assert client.get(f"/api/rooms/{rid}/messages").status_code == 401
        missing = client.get("/api/rooms/R-20990101-99/messages", headers=headers["owner"])
        assert missing.status_code == 404


def test_ws_room_snapshot_is_latest_window_with_additive_fields(hub_factory):
    with hub_factory(name="ws_window") as (client, tokens, headers, settings):
        rid = create_room(client, headers, title="WS 窗口")["room"]["id"]
        _seed_messages(client, rid, 2, 45)  # seq 1..46

        ws_url = f"/ws/rooms/{rid}?token={tokens['owner']}"
        with client.websocket_connect(ws_url, headers={"origin": "http://127.0.0.1:5173"}) as ws:
            snap = ws.receive_json()
            assert snap["event"] == "room_snapshot"
            assert snap["mode"] == "tail" and snap["has_more"] is True
            assert [m["seq"] for m in snap["messages"]] == list(range(17, 47))
            assert snap["oldest_seq"] == 17 and snap["latest_seq"] == 46
            assert snap["room_latest_seq"] == 46
            assert snap["latest_report"] is None
            assert set(snap["signals"]) == SIGNAL_KEYS
            assert all(set(m) == MESSAGE_KEYS for m in snap["messages"][:3])
            # Room object key set is identical to REST (strict ROOM_KEYS invariant preserved).
            rest_room = get_room(client, headers, rid)["room"]
            assert set(snap["room"]) == set(rest_room)

        # Small room (< window): all messages still included exactly like before.
        rid2 = create_room(client, headers, title="WS 小房")["room"]["id"]
        with client.websocket_connect(
            f"/ws/rooms/{rid2}?token={tokens['owner']}",
            headers={"origin": "http://127.0.0.1:5173"},
        ) as ws:
            snap = ws.receive_json()
            assert snap["event"] == "room_snapshot"
            assert len(snap["messages"]) == 1 and snap["messages"][0]["seq"] == 1
            assert snap["has_more"] is False
            assert snap["oldest_seq"] == 1 and snap["latest_seq"] == 1 and snap["room_latest_seq"] == 1


def test_signals_are_scoped_to_current_stage_even_outside_window(hub_factory):
    with hub_factory(name="signals") as (client, tokens, headers, settings):
        rid = create_room(client, headers, title="待签信号")["room"]["id"]
        # Stage 1: old ready_to_finish / ready_to_parallel, then many filler messages.
        _seed_messages(client, rid, 2, 1, kind="ready_to_finish", sender="xiaoyu")
        _seed_messages(client, rid, 3, 1, kind="ready_to_parallel", sender="xiaoyu")
        _seed_messages(client, rid, 4, 40)
        _set_current_stage(client, rid, 2)
        # Stage 2: current pending signals seq 44/45, followed by 35 filler messages seq 46..80.
        _seed_messages(client, rid, 44, 1, stage=2, kind="ready_to_finish", sender="xiaoqi")
        _seed_messages(client, rid, 45, 1, stage=2, kind="ready_to_parallel", sender="xiaoqi")
        _seed_messages(client, rid, 46, 35, stage=2)

        page = _get(client, headers, rid)  # tail 30 => seq 51..80; signals are outside window
        assert [m["seq"] for m in page["messages"]] == list(range(51, 81))
        assert page["signals"] == {
            "latest_ready_to_finish": {
                "msg_id": f"m-{rid}-44",
                "seq": 44,
                "sender": "xiaoqi",
                "stage": 2,
            },
            "latest_ready_to_parallel": {
                "msg_id": f"m-{rid}-45",
                "seq": 45,
                "sender": "xiaoqi",
                "stage": 2,
            },
        }
        # Signals remain stable and stage-scoped regardless of requested window mode.
        older = _get(client, headers, rid, "before_seq=46&limit=10")
        assert older["signals"] == page["signals"]
        legacy = _get(client, headers, rid, "after_seq=0&limit=500")
        assert legacy["signals"] == page["signals"]

        # Stage 2 with no current-stage ready messages must not leak stage-1 signals.
        rid2 = create_room(client, headers, title="跨阶段信号")["room"]["id"]
        _seed_messages(client, rid2, 2, 1, kind="ready_to_finish", sender="xiaoyu")
        _seed_messages(client, rid2, 3, 1, kind="ready_to_parallel", sender="xiaoyu")
        _set_current_stage(client, rid2, 2)
        _seed_messages(client, rid2, 4, 5, stage=2)
        page2 = _get(client, headers, rid2)
        assert [m["seq"] for m in page2["messages"]] == list(range(1, 9))
        assert page2["signals"] == {
            "latest_ready_to_finish": None,
            "latest_ready_to_parallel": None,
        }
