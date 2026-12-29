"""Tests for the owner-only native file/folder picker endpoint (B-008).

All tests mock either the API-level runner or ``asyncio.create_subprocess_exec``;
no test ever opens a real GUI dialog.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys

import pytest

from backend import native_picker
from backend.hub import HubError
from conftest import hub_factory  # noqa: F401

ENDPOINT = "/api/dialogs/pick-paths"


def _install_runner(monkeypatch, result):
    calls = []

    async def fake_runner(payload, timeout=native_picker.PICKER_TIMEOUT_SEC):
        calls.append({"payload": payload, "timeout": timeout})
        if isinstance(result, BaseException):
            raise result
        return result(payload) if callable(result) else result

    monkeypatch.setattr(native_picker, "_run_picker_process", fake_runner)
    return calls


def test_pick_paths_requires_owner_and_validates_request(hub_factory, tmp_path, monkeypatch):
    calls = _install_runner(monkeypatch, {"cancelled": True, "paths": []})
    with hub_factory("picker_validation") as (client, _tokens, headers, settings):
        note = settings.hub_dir.parent / "note.txt"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text("x", encoding="utf-8")
        missing = settings.hub_dir.parent / "missing-dir"

        assert client.post(ENDPOINT, json={"mode": "files"}).status_code == 401
        for role in ("xiaoqi", "xiaoyu"):
            resp = client.post(ENDPOINT, json={"mode": "files"}, headers=headers[role])
            assert resp.status_code == 403, resp.text

        bad_payloads = [
            {},
            {"mode": "other"},
            {"mode": "files", "extra": 1},
            {"mode": "files", "initial_dir": "relative/path"},
            {"mode": "files", "initial_dir": r"\\server\share"},
            {"mode": "files", "initial_dir": str(missing)},
            {"mode": "files", "initial_dir": str(note)},
            {"mode": "files", "initial_dir": "C:\\bad\x00path"},
            {"mode": "files", "initial_dir": "x" * (native_picker.MAX_INITIAL_DIR_CHARS + 1)},
        ]
        for payload in bad_payloads:
            resp = client.post(ENDPOINT, json=payload, headers=headers["owner"])
            assert resp.status_code == 422, f"{payload}: {resp.status_code} {resp.text}"
        assert calls == []


def test_pick_paths_files_folder_cancel_and_ascii_payload(hub_factory, monkeypatch):
    with hub_factory("picker_success") as (client, _tokens, headers, settings):
        start_dir = settings.hub_dir.parent / "起始 目录"
        start_dir.mkdir(parents=True, exist_ok=True)
        file_one = start_dir / "报告 一.txt"
        file_two = start_dir / "two.md"
        file_one.write_text("one", encoding="utf-8")
        file_two.write_text("two", encoding="utf-8")

        calls = _install_runner(
            monkeypatch,
            {"cancelled": False, "paths": [str(file_one), str(file_two), str(file_one)]},
        )
        resp = client.post(
            ENDPOINT,
            json={"mode": "files", "initial_dir": str(start_dir)},
            headers=headers["owner"],
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "ok": True,
            "cancelled": False,
            "paths": [str(file_one.resolve()), str(file_two.resolve())],
        }
        payload = calls[-1]["payload"]
        assert calls[-1]["timeout"] == native_picker.PICKER_TIMEOUT_SEC
        assert payload["mode"] == "files"
        assert payload["initial_dir"] == str(start_dir.resolve())
        assert payload["title"] == "选择要引用的文件"
        raw = native_picker._encode_child_payload(payload)
        raw.decode("ascii")
        assert json.loads(raw)["title"] == "选择要引用的文件"

        _install_runner(monkeypatch, {"cancelled": False, "paths": [str(start_dir)]})
        resp = client.post(ENDPOINT, json={"mode": "folder"}, headers=headers["owner"])
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"ok": True, "cancelled": False, "paths": [str(start_dir.resolve())]}

        _install_runner(monkeypatch, {"cancelled": True, "paths": []})
        resp = client.post(ENDPOINT, json={"mode": "files"}, headers=headers["owner"])
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"ok": True, "cancelled": True, "paths": []}

        _install_runner(monkeypatch, {"cancelled": False, "paths": []})
        resp = client.post(ENDPOINT, json={"mode": "folder"}, headers=headers["owner"])
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"ok": True, "cancelled": True, "paths": []}


def test_pick_paths_busy_409_and_lock_release(hub_factory, monkeypatch):
    with hub_factory("picker_busy") as (client, _tokens, headers, settings):
        assert native_picker._PICKER_LOCK.acquire(blocking=False)
        try:
            resp = client.post(ENDPOINT, json={"mode": "files"}, headers=headers["owner"])
            assert resp.status_code == 409, resp.text
            assert "PICKER_BUSY" in resp.json()["detail"]
        finally:
            native_picker._PICKER_LOCK.release()

        _install_runner(monkeypatch, HubError(504, "PICKER_TIMEOUT: native picker dialog timed out"))
        resp = client.post(ENDPOINT, json={"mode": "files"}, headers=headers["owner"])
        assert resp.status_code == 504, resp.text
        assert not native_picker._PICKER_LOCK.locked()

        _install_runner(monkeypatch, {"cancelled": True, "paths": []})
        resp = client.post(ENDPOINT, json={"mode": "files"}, headers=headers["owner"])
        assert resp.status_code == 200, resp.text


def test_pick_paths_rejects_invalid_child_results(hub_factory, monkeypatch):
    with hub_factory("picker_invalid") as (client, _tokens, headers, settings):
        tmp = settings.hub_dir.parent / "picker_invalid_tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        file_path = tmp / "a.txt"
        file_path.write_text("a", encoding="utf-8")
        dir_path = tmp / "folder"
        dir_path.mkdir()
        missing = tmp / "missing.txt"

        bad_results = [
            {"cancelled": False, "paths": [str(missing)]},
            {"cancelled": False, "paths": [str(dir_path)]},
            {"cancelled": False, "paths": "not-a-list"},
            {"cancelled": False, "paths": [123]},
            {"cancelled": "yes", "paths": []},
            None,
        ]
        for result in bad_results:
            _install_runner(monkeypatch, result)
            resp = client.post(ENDPOINT, json={"mode": "files"}, headers=headers["owner"])
            assert resp.status_code == 503, f"{result!r}: {resp.status_code} {resp.text}"

        _install_runner(monkeypatch, {"cancelled": False, "paths": [str(dir_path), str(tmp)]})
        resp = client.post(ENDPOINT, json={"mode": "folder"}, headers=headers["owner"])
        assert resp.status_code == 503, resp.text

        _install_runner(monkeypatch, {"cancelled": False, "paths": [str(file_path)]})
        resp = client.post(ENDPOINT, json={"mode": "folder"}, headers=headers["owner"])
        assert resp.status_code == 503, resp.text


def test_validate_initial_dir_and_child_payload_helpers(tmp_path):
    existing = tmp_path / "中文 目录"
    existing.mkdir()
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")

    assert native_picker._validate_initial_dir(None) is None
    assert native_picker._validate_initial_dir("") is None
    assert native_picker._validate_initial_dir("   ") is None
    assert native_picker._validate_initial_dir(str(existing)) == str(existing.resolve())

    for bad in (
        123,
        "relative/path",
        r"\\server\share",
        str(file_path),
        str(tmp_path / "missing"),
        "bad\x00path",
        "bad\npath",
        "x" * (native_picker.MAX_INITIAL_DIR_CHARS + 1),
    ):
        with pytest.raises(HubError) as exc:
            native_picker._validate_initial_dir(bad)
        assert exc.value.status_code == 422

    payload = {
        "mode": "files",
        "initial_dir": str(existing),
        "title": "选择要引用的文件",
    }
    encoded = native_picker._encode_child_payload(payload)
    encoded.decode("ascii")
    assert json.loads(encoded) == payload


def test_parse_child_output_validation():
    assert native_picker._parse_child_output(
        json.dumps({"cancelled": True, "paths": []}, ensure_ascii=True)
    ) == {"cancelled": True, "paths": []}
    parsed = native_picker._parse_child_output(
        json.dumps({"cancelled": False, "paths": ["D:\\中文\\a.txt"]}, ensure_ascii=True)
    )
    assert parsed["paths"] == ["D:\\中文\\a.txt"]
    for bad in ("not json", "[]", '{"cancelled": "yes", "paths": []}', '{"cancelled": true, "paths": [1]}', ""):
        with pytest.raises(HubError) as exc:
            native_picker._parse_child_output(bad)
        assert exc.value.status_code == 503


def test_run_picker_process_spawns_hidden_ascii_child(monkeypatch, tmp_path):
    captured = {}

    class FakeProc:
        pid = 4242
        returncode = 0

        async def communicate(self, input_data=None):
            captured["stdin"] = input_data
            output = json.dumps(
                {"cancelled": False, "paths": [str(tmp_path / "中文.txt")]},
                ensure_ascii=True,
            ).encode("ascii")
            return output, b""

        async def wait(self):
            return 0

    async def fake_create(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)
    payload = {"mode": "files", "initial_dir": str(tmp_path), "title": "选择要引用的文件"}
    result = asyncio.run(native_picker._run_picker_process(payload, timeout=5.0))

    assert result == {"cancelled": False, "paths": [str(tmp_path / "中文.txt")]}
    assert captured["args"][0] == sys.executable
    assert captured["args"][1] == "-c"
    assert isinstance(captured["args"][2], str)
    captured["stdin"].decode("ascii")
    assert json.loads(captured["stdin"]) == payload
    if os.name == "nt":
        assert captured["kwargs"]["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_run_picker_process_timeout_kills_child_and_maps_504(monkeypatch):
    killed = []

    class HangProc:
        pid = 98765
        returncode = None

        async def communicate(self, input_data=None):
            await asyncio.sleep(10)

        async def wait(self):
            self.returncode = -9
            return -9

    async def fake_create(*args, **kwargs):
        return HangProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)
    monkeypatch.setattr(native_picker, "kill_process_tree", lambda pid: killed.append(pid))

    with pytest.raises(HubError) as exc:
        asyncio.run(native_picker._run_picker_process({"mode": "files"}, timeout=0.05))
    assert exc.value.status_code == 504
    assert "PICKER_TIMEOUT" in exc.value.detail
    assert killed == [98765]


def test_run_picker_process_failures_map_503(monkeypatch):
    async def fake_create_ok(*args, **kwargs):
        class Proc:
            pid = 111
            returncode = 7

            async def communicate(self, input_data=None):
                return b"", b"boom"

        return Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_ok)
    with pytest.raises(HubError) as exc:
        asyncio.run(native_picker._run_picker_process({"mode": "files"}, timeout=5.0))
    assert exc.value.status_code == 503

    async def fake_create_bad_json(*args, **kwargs):
        class Proc:
            pid = 222
            returncode = 0

            async def communicate(self, input_data=None):
                return b"not json", b""

        return Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_bad_json)
    with pytest.raises(HubError) as exc:
        asyncio.run(native_picker._run_picker_process({"mode": "files"}, timeout=5.0))
    assert exc.value.status_code == 503

    async def fake_create_oserror(*args, **kwargs):
        raise OSError("no python")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_oserror)
    with pytest.raises(HubError) as exc:
        asyncio.run(native_picker._run_picker_process({"mode": "files"}, timeout=5.0))
    assert exc.value.status_code == 503


def test_pick_paths_rejects_bad_mode_directly(monkeypatch):
    async def fail_runner(*args, **kwargs):  # pragma: no cover - should not be called
        raise AssertionError("runner must not be called for invalid mode")

    monkeypatch.setattr(native_picker, "_run_picker_process", fail_runner)
    with pytest.raises(HubError) as exc:
        asyncio.run(native_picker.pick_paths("bad"))
    assert exc.value.status_code == 422
