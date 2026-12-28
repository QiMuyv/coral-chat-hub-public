"""Owner-only storage location settings API tests (v0.3 / W-3)."""
from __future__ import annotations

import codecs
import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings, parse_env_text
from backend.main import create_app
from backend.storage_config import (
    FIELD_ORDER,
    StorageConfigError,
    get_storage_config,
    update_storage_config,
    validate_storage_path,
)
from conftest import create_room


def _prod_settings(root: Path, api_key: str = "test-storage-key-secret-123456") -> Settings:
    """Production-shaped Settings: hub_dir=root/hub, defaults relative to hub_dir.parent."""
    hub = root / "hub"
    hub.mkdir(parents=True, exist_ok=True)
    data = hub / "data"
    return Settings(
        hub_dir=hub,
        data_dir=data,
        tasks_dir=root / "tasks",
        rooms_dir=root / "rooms",
        dsh_home=data / "dsh_home",
        archive_dir=root / "archive",
        context_cache_dir=data / "context_cache",
        api_key=api_key,
    )


@contextmanager
def _open_storage_hub(root: Path):
    settings = _prod_settings(root)
    app = create_app(settings)
    with TestClient(app) as client:
        tokens = json.loads(settings.tokens_file.read_text(encoding="utf-8"))
        headers = {role: {"Authorization": f"Bearer {tok}"} for role, tok in tokens.items()}
        yield client, tokens, headers, settings


def _items(payload: dict) -> dict[str, dict]:
    return {item["field"]: item for item in payload["items"]}


def _write_config(path: Path, text: str, *, bom: bool = False, crlf: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if crlf:
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    data = text.encode("utf-8")
    if bom:
        data = codecs.BOM_UTF8 + data
    path.write_bytes(data)


def test_storage_get_defaults_and_shape(tmp_path):
    root = tmp_path
    settings = _prod_settings(root)
    payload = get_storage_config(settings)
    assert set(payload) == {
        "items",
        "config_file",
        "config_files",
        "restart_required",
        "running_rooms",
        "warnings",
    }
    assert [item["field"] for item in payload["items"]] == list(FIELD_ORDER)
    by = _items(payload)
    for item in payload["items"]:
        assert set(item) == {
            "field",
            "env_key",
            "value",
            "default_value",
            "source",
            "source_detail",
            "locked_by_env",
            "pending_restart",
            "exists",
        }
        assert item["source"] == "default"
        assert item["locked_by_env"] is False
        assert item["pending_restart"] is False
    assert Path(by["data_dir"]["value"]) == (root / "hub" / "data").resolve()
    assert Path(by["tasks_dir"]["value"]) == (root / "tasks").resolve()
    assert Path(by["rooms_dir"]["value"]) == (root / "rooms").resolve()
    assert Path(by["archive_dir"]["value"]) == (root / "archive").resolve()
    assert Path(by["dsh_home"]["value"]) == (root / "hub" / "data" / "dsh_home").resolve()
    assert Path(by["context_cache_dir"]["value"]) == (root / "hub" / "data" / "context_cache").resolve()
    assert Path(payload["config_file"]) == (root / "hub" / ".env" / "config.txt").resolve()
    assert payload["config_files"] == []
    assert payload["restart_required"] is False


def test_storage_get_source_config_file_and_pending_restart_without_env_mutation(tmp_path, monkeypatch):
    root = tmp_path
    settings = _prod_settings(root)
    custom_data = root / "custom_data"
    config = root / "hub" / ".env" / "config.txt"
    _write_config(config, f"CORAL_HUB_DATA_DIR={custom_data}\n")
    monkeypatch.delenv("CORAL_HUB_DATA_DIR", raising=False)
    payload = get_storage_config(settings)
    by = _items(payload)
    assert by["data_dir"]["source"] == "config_file"
    assert Path(by["data_dir"]["source_detail"]) == config.resolve()
    assert Path(by["data_dir"]["value"]) == custom_data.resolve()
    assert by["data_dir"]["pending_restart"] is True
    # Defaults for dsh_home/context_cache_dir follow the configured data_dir.
    assert Path(by["dsh_home"]["default_value"]) == (custom_data / "dsh_home").resolve()
    assert Path(by["dsh_home"]["value"]) == (custom_data / "dsh_home").resolve()
    assert by["dsh_home"]["pending_restart"] is True
    assert by["tasks_dir"]["pending_restart"] is False
    assert payload["restart_required"] is True
    assert payload["warnings"] and "重启" in payload["warnings"][0]
    # Pure preview must never mutate os.environ or load config values into it.
    assert "CORAL_HUB_DATA_DIR" not in os.environ


def test_put_owner_layout_preserves_comments_secrets_dsh_and_line_endings(tmp_path):
    root = tmp_path
    settings = _prod_settings(root)
    config = root / "hub" / ".env" / "config.txt"
    old_data = root / "old_data"
    new_data = root / "new_data"
    new_tasks = root / "new_tasks"
    dsh_line = (
        'CORAL_DSH_COMMAND=["C:\\\\fake\\\\DeepSeek Harness.exe",'
        '"C:\\\\fake\\\\lib\\\\bin.js"]'
    )
    _write_config(
        config,
        "# owner config - keep me\n"
        "DEEPSEEK_API_KEY：\n"
        "sk-fake-unit-test-only\n"
        f"{dsh_line}\n"
        f'CORAL_HUB_DATA_DIR = "{old_data}"\n'
        "# trailing comment\n",
        bom=True,
        crlf=True,
    )
    result = update_storage_config(
        settings,
        {"data_dir": str(new_data), "tasks_dir": str(new_tasks)},
        confirm=True,
    )
    assert result["ok"] is True
    assert result["saved_fields"] == ["data_dir", "tasks_dir"]
    assert result["reset_fields"] == []
    assert result["migrated"] is False
    assert result["restart_required"] is True
    assert any("重启" in w for w in result["warnings"])
    raw = config.read_bytes()
    assert raw.startswith(codecs.BOM_UTF8)
    assert raw.count(b"\r\n") >= 6 and raw.count(b"\n") == raw.count(b"\r\n")
    text = raw.decode("utf-8-sig")
    assert "# owner config - keep me" in text
    assert "# trailing comment" in text
    assert "DEEPSEEK_API_KEY：" in text and "sk-fake-unit-test-only" in text
    assert dsh_line in text
    parsed = parse_env_text(text)
    assert Path(parsed["CORAL_HUB_DATA_DIR"]) == new_data.resolve()
    assert Path(parsed["CORAL_HUB_TASKS_DIR"]) == new_tasks.resolve()
    assert parsed["DEEPSEEK_API_KEY"] == "sk-fake-unit-test-only"
    assert json.loads(parsed["CORAL_DSH_COMMAND"]) == [
        "C:\\fake\\DeepSeek Harness.exe",
        "C:\\fake\\lib\\bin.js",
    ]
    # Runtime Settings is never hot-switched.
    assert settings.data_dir == root / "hub" / "data"
    assert list(config.parent.glob(".coral_env_*")) == []
    after = _items(get_storage_config(settings))
    assert after["data_dir"]["pending_restart"] is True
    assert Path(after["data_dir"]["value"]) == new_data.resolve()
    assert Path(after["dsh_home"]["default_value"]) == (new_data / "dsh_home").resolve()


def test_fullwidth_colon_update_and_reset_across_candidate_files(tmp_path):
    root = tmp_path
    settings = _prod_settings(root)
    txt = root / "hub" / ".env" / "config.txt"
    backend_env = root / "hub" / "backend" / ".env"
    old_data = root / "old_data"
    backend_old = root / "backend_old"
    old_rooms = root / "old_rooms"
    old_tasks = root / "old_tasks"
    new_tasks = root / "new_tasks"
    _write_config(
        txt,
        "# keep comment\n"
        "CORAL_HUB_DATA_DIR：\n"
        f"{old_data}\n"
        f"CORAL_HUB_TASKS_DIR='{old_tasks}'\n"
        "# tail\n",
    )
    _write_config(
        backend_env,
        f"CORAL_HUB_DATA_DIR={backend_old}\n"
        f"CORAL_HUB_ROOMS_DIR={old_rooms}\n",
    )
    result = update_storage_config(
        settings,
        {"tasks_dir": str(new_tasks)},
        reset_fields=["data_dir"],
        confirm=True,
    )
    assert result["saved_fields"] == ["tasks_dir"]
    assert result["reset_fields"] == ["data_dir"]
    assert Path(result["config_file"]) == txt.resolve()
    parsed_txt = parse_env_text(txt.read_text(encoding="utf-8-sig"))
    parsed_backend = parse_env_text(backend_env.read_text(encoding="utf-8-sig"))
    assert "CORAL_HUB_DATA_DIR" not in parsed_txt
    assert "CORAL_HUB_DATA_DIR" not in parsed_backend
    assert Path(parsed_txt["CORAL_HUB_TASKS_DIR"]) == new_tasks.resolve()
    assert Path(parsed_backend["CORAL_HUB_ROOMS_DIR"]) == old_rooms.resolve()
    assert "# keep comment" in txt.read_text(encoding="utf-8-sig")
    assert "# tail" in txt.read_text(encoding="utf-8-sig")

    # Colon-style update keeps the key line format intact.
    colon_root = tmp_path / "colon_root"
    colon_settings = _prod_settings(colon_root)
    colon_cfg = colon_root / "hub" / ".env" / "config.txt"
    colon_old = colon_root / "colon_old"
    colon_new = colon_root / "colon_new"
    _write_config(colon_cfg, f"CORAL_HUB_DATA_DIR：\n{colon_old}\n# keep\n")
    result2 = update_storage_config(colon_settings, {"data_dir": str(colon_new)}, confirm=True)
    assert result2["saved_fields"] == ["data_dir"]
    text2 = colon_cfg.read_text(encoding="utf-8-sig")
    assert "CORAL_HUB_DATA_DIR：" in text2
    assert str(colon_new.resolve()) in text2
    assert "# keep" in text2
    assert Path(parse_env_text(text2)["CORAL_HUB_DATA_DIR"]) == colon_new.resolve()


def test_put_creates_default_config_file_and_noop_semantics(tmp_path):
    root = tmp_path
    settings = _prod_settings(root)
    config = root / "hub" / ".env" / "config.txt"
    default_data = str((root / "hub" / "data").resolve())
    noop = update_storage_config(settings, {"data_dir": default_data}, confirm=False)
    assert noop["saved_fields"] == [] and noop["reset_fields"] == []
    assert noop["restart_required"] is False
    reset_noop = update_storage_config(settings, reset_fields=["data_dir"], confirm=False)
    assert reset_noop["saved_fields"] == [] and reset_noop["reset_fields"] == []
    assert not config.exists()

    new_data = root / "fresh_data"
    with pytest.raises(StorageConfigError) as exc:
        update_storage_config(settings, {"data_dir": str(new_data)}, confirm=False)
    assert exc.value.status_code == 409 and "CONFIRM_REQUIRED" in exc.value.detail
    assert not config.exists()

    created = update_storage_config(settings, {"data_dir": str(new_data)}, confirm=True)
    assert created["saved_fields"] == ["data_dir"]
    assert config.is_file() and config.read_bytes().startswith(codecs.BOM_UTF8)
    assert Path(parse_env_text(config.read_text(encoding="utf-8-sig"))["CORAL_HUB_DATA_DIR"]) == new_data.resolve()
    assert settings.data_dir == root / "hub" / "data"


def test_locked_by_env_rejects_changes(tmp_path, monkeypatch):
    root = tmp_path
    settings = _prod_settings(root)
    env_data = root / "env_data"
    monkeypatch.setenv("CORAL_HUB_DATA_DIR", str(env_data))
    settings.env_sources = {"CORAL_HUB_DATA_DIR": "env"}
    item = _items(get_storage_config(settings))["data_dir"]
    assert item["source"] == "env"
    assert item["locked_by_env"] is True
    assert Path(item["value"]) == env_data.resolve()
    with pytest.raises(StorageConfigError) as exc:
        update_storage_config(settings, {"data_dir": str(root / "new_data")}, confirm=True)
    assert exc.value.status_code == 409 and "locked" in exc.value.detail
    with pytest.raises(StorageConfigError) as exc2:
        update_storage_config(settings, reset_fields=["data_dir"], confirm=True)
    assert exc2.value.status_code == 409
    assert not (root / "hub" / ".env" / "config.txt").exists()


def test_path_validation_rejects_unsafe_paths(tmp_path):
    root = tmp_path / "work"
    hub = root / "hub"
    hub.mkdir(parents=True)
    existing_file = root / "existing.txt"
    existing_file.write_text("x", encoding="utf-8")
    existing_dir = root / "existing_dir"
    existing_dir.mkdir()
    good = validate_storage_path("data_dir", str(existing_dir), hub)
    assert Path(good) == existing_dir.resolve()
    good_new = validate_storage_path("data_dir", str(root / "new_storage"), hub)
    assert Path(good_new) == (root / "new_storage").resolve()
    bad_values = [
        "",
        "   ",
        str(existing_file),
        str(hub),
        str(hub.parent),
        str(hub / "backend"),
        str(root / "bad\x00name"),
        str(root / "bad\x01name"),
        "relative\\path",
    ]
    if os.name == "nt":
        bad_values += [
            "C:\\",
            "C:relative",
            "\\\\server\\share\\dir",
            "\\\\?\\C:\\temp",
            "C:\\Windows\\System32\\coral",
            "C:\\Program Files\\coral",
            str(root / "bad|name"),
        ]
    else:
        bad_values += ["/", "//server/share/dir", "/etc/coral"]
    for bad in bad_values:
        with pytest.raises(StorageConfigError) as exc:
            validate_storage_path("data_dir", bad, hub)
        assert exc.value.status_code == 422, bad
    with pytest.raises(StorageConfigError) as exc:
        validate_storage_path("not_a_field", str(existing_dir), hub)
    assert exc.value.status_code == 422


def test_storage_api_auth_contract_and_no_hot_switch(tmp_path):
    root = tmp_path
    with _open_storage_hub(root) as (client, _tokens, headers, settings):
        assert client.get("/api/config/paths").status_code == 401
        assert client.get("/api/config/paths", headers=headers["xiaoqi"]).status_code == 403
        assert client.get("/api/config/paths", headers=headers["xiaoyu"]).status_code == 403
        got = client.get("/api/config/paths", headers=headers["owner"])
        assert got.status_code == 200
        body = got.json()
        assert set(body) == {
            "items",
            "config_file",
            "config_files",
            "restart_required",
            "running_rooms",
            "warnings",
        }
        raw = json.dumps(body, ensure_ascii=False)
        assert settings.api_key not in raw
        assert "DEEPSEEK_API_KEY" not in raw
        assert "csrf" not in raw.lower()
        assert body["running_rooms"] == 0
        health_before = client.get("/api/health").json()["paths"]

        new_data = root / "new_api_data"
        payload = {"set": {"data_dir": str(new_data)}, "confirm": True}
        assert client.put("/api/config/paths", json=payload).status_code == 401
        assert client.put("/api/config/paths", json=payload, headers=headers["xiaoqi"]).status_code == 403
        assert (
            client.put("/api/config/paths", json={"set": {"data_dir": str(new_data)}}, headers=headers["owner"]).status_code
            == 409
        )
        bad = client.put(
            "/api/config/paths",
            json={"set": {"unknown_field": str(new_data)}, "confirm": True},
            headers=headers["owner"],
        )
        assert bad.status_code == 422
        bad_path = client.put(
            "/api/config/paths",
            json={"set": {"data_dir": "relative/path"}, "confirm": True},
            headers=headers["owner"],
        )
        assert bad_path.status_code == 422
        extra = client.put(
            "/api/config/paths",
            json={"set": {}, "reset": [], "confirm": True, "extra": 1},
            headers=headers["owner"],
        )
        assert extra.status_code == 422
        overlap = client.put(
            "/api/config/paths",
            json={"set": {"data_dir": str(new_data)}, "reset": ["data_dir"], "confirm": True},
            headers=headers["owner"],
        )
        assert overlap.status_code == 422

        # Fresh no-op requires no confirm and does not create the config file.
        noop = client.put(
            "/api/config/paths",
            json={"set": {"data_dir": str((settings.hub_dir / "data").resolve())}},
            headers=headers["owner"],
        )
        assert noop.status_code == 200 and noop.json()["restart_required"] is False
        assert not (settings.hub_dir / ".env" / "config.txt").exists()

        saved = client.put("/api/config/paths", json=payload, headers=headers["owner"])
        assert saved.status_code == 200
        saved_body = saved.json()
        assert saved_body["ok"] is True
        assert saved_body["saved_fields"] == ["data_dir"]
        assert saved_body["reset_fields"] == []
        assert saved_body["migrated"] is False
        assert saved_body["restart_required"] is True
        assert Path(saved_body["config_file"]) == (settings.hub_dir / ".env" / "config.txt").resolve()
        assert (settings.hub_dir / ".env" / "config.txt").is_file()
        assert any("不会自动迁移" in w for w in saved_body["warnings"])
        assert any("手动复制" in w for w in saved_body["warnings"])
        raw_saved = json.dumps(saved_body, ensure_ascii=False)
        assert settings.api_key not in raw_saved
        # No hot switch: health.paths stays the same, items show pending restart.
        assert client.get("/api/health").json()["paths"] == health_before
        after = _items(client.get("/api/config/paths", headers=headers["owner"]).json())
        assert after["data_dir"]["pending_restart"] is True
        assert Path(after["data_dir"]["value"]) == new_data.resolve()

        cleared = client.put(
            "/api/config/paths",
            json={"reset": ["data_dir"], "confirm": True},
            headers=headers["owner"],
        )
        assert cleared.status_code == 200
        assert cleared.json()["reset_fields"] == ["data_dir"]
        assert "CORAL_HUB_DATA_DIR" not in parse_env_text(
            (settings.hub_dir / ".env" / "config.txt").read_text(encoding="utf-8-sig")
        )


def test_running_rooms_warning_and_owner_only_running_count(tmp_path):
    with _open_storage_hub(tmp_path) as (client, _tokens, headers, settings):
        create_room(client, headers, title="运行中提示房", auto_start=False)
        body = client.get("/api/config/paths", headers=headers["owner"]).json()
        assert body["running_rooms"] == 0  # DRAFT is not RUNNING
        new_tasks = tmp_path / "warn_tasks"
        res = client.put(
            "/api/config/paths",
            json={"set": {"tasks_dir": str(new_tasks)}, "confirm": True},
            headers=headers["owner"],
        )
        assert res.status_code == 200
        assert res.json()["restart_required"] is True


def test_running_rooms_warning_in_snapshot_and_update(tmp_path):
    settings = _prod_settings(tmp_path)
    snap = get_storage_config(settings, running_rooms=2)
    assert snap["running_rooms"] == 2
    assert any("2 个" in w for w in snap["warnings"])
    result = update_storage_config(
        settings,
        {"tasks_dir": str(tmp_path / "warn_tasks")},
        confirm=True,
        running_rooms=3,
    )
    assert any("3 个" in w for w in result["warnings"])
