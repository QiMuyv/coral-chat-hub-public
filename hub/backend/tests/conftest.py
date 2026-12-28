from __future__ import annotations

import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Make `backend` importable whether pytest is launched from hub/ or backend/.
HUB_DIR = Path(__file__).resolve().parents[2]
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from backend.adapters import BaseAdapter, DispatchContext, DispatchResult  # noqa: E402
from backend.config import Settings  # noqa: E402
from backend.main import create_app  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_antigravity_env(monkeypatch):
    """Keep tests fully offline even inside an Antigravity terminal.

    The host Antigravity shell injects real bridge credentials; without
    scrubbing them, unconfigured-Q1 tests could read real values and even call
    the real local Antigravity service. Every test in this suite gets a clean
    environment (individual tests may still set their own values explicitly).
    """
    for key in (
        "ANTIGRAVITY_LS_ADDRESS",
        "ANTIGRAVITY_CSRF_TOKEN",
        "ANTIGRAVITY_PROJECT_ID",
        "CORAL_XIAOQI_MODEL",
        "CORAL_ANTIGRAVITY_BRAIN_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    yield


@contextmanager
def open_hub(root: Path, *, api_key: str = "test-deepseek-key-super-secret-123456", overrides=None, **kwargs):
    settings = Settings.for_test(root, api_key=api_key, **kwargs)
    app = create_app(settings, adapter_overrides=overrides)
    with TestClient(app) as client:
        tokens = json.loads(settings.tokens_file.read_text(encoding="utf-8"))
        headers = {role: {"Authorization": f"Bearer {tok}"} for role, tok in tokens.items()}
        yield client, tokens, headers, settings


@pytest.fixture
def hub_factory(tmp_path):
    """Factory fixture: with hub_factory(name='x', ...) as (client, tokens, headers, settings)."""
    counter = {"n": 0}

    @contextmanager
    def _factory(name: str | None = None, **kwargs):
        counter["n"] += 1
        root = tmp_path / (name or f"hub_{counter['n']}")
        with open_hub(root, **kwargs) as env:
            yield env

    return _factory


def create_room(client, headers, **overrides):
    payload = {
        "title": "测试房间",
        "initial_prompt": "请开始协作并给出结论",
        "stop_criteria": "完成双签",
        "max_turns": 6,
        "task_mode": "discuss",
        "starter": "xiaoyu",
        "adapter_xiaoqi": "mock",
        "adapter_xiaoyu": "mock",
        "write_scope": [],
        "auto_start": False,
    }
    payload.update(overrides)
    resp = client.post("/api/rooms", json=payload, headers=headers["owner"])
    assert resp.status_code == 200, resp.text
    return resp.json()


def start_room(client, headers, room_id, **body):
    resp = client.post(f"/api/rooms/{room_id}/start", json=body, headers=headers["owner"])
    assert resp.status_code == 200, resp.text
    return resp.json()


def get_room(client, headers, room_id):
    resp = client.get(f"/api/rooms/{room_id}", headers=headers["owner"])
    assert resp.status_code == 200, resp.text
    return resp.json()


def get_messages(client, headers, room_id):
    resp = client.get(f"/api/rooms/{room_id}/messages?after_seq=0&limit=500", headers=headers["owner"])
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def wait_for(predicate, timeout=8.0, interval=0.03, message="condition not met"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"{message}; last={last!r}")


def wait_room(client, headers, room_id, status=None, predicate=None, timeout=8.0):
    def _check():
        data = get_room(client, headers, room_id)
        room = data["room"]
        if status is not None and room["status"] != status:
            return None
        if predicate is not None and not predicate(room, data):
            return None
        return data

    return wait_for(_check, timeout=timeout, message=f"room {room_id} did not reach expected state")


class BlockingAdapter(BaseAdapter):
    """Test adapter that blocks until cancelled, then records cancellation."""

    name = "mock"

    def __init__(self, delay: float = 30.0):
        self.delay = delay
        self.started = 0
        self.cancelled = 0
        self._cancelled_ids = set()

    async def dispatch(self, ctx: DispatchContext) -> DispatchResult:
        self.started += 1
        import asyncio

        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return DispatchResult(kind="chat", content="too late", runtime_backend="blocking-test")

    async def cancel(self, dispatch_id: str) -> None:
        self.cancelled += 1
        self._cancelled_ids.add(dispatch_id)
