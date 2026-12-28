from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path

import backend.config as config_module
from backend.config import Settings, _load_env_values


@contextmanager
def _preserve_env(keys):
    """Keep tests that exercise _load_local_env's os.environ.setdefault isolated."""
    before = {key: os.environ.get(key) for key in keys}
    try:
        yield
    finally:
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


_ENV_KEYS = (
    "CORAL_HUB_DIR",
    "CORAL_HUB_DATA_DIR",
    "CORAL_HUB_TASKS_DIR",
    "CORAL_DISCUSS_TIMEOUT",
    "DEEPSEEK_API_KEY",
    "CORAL_DSH_COMMAND",
)


def test_load_env_values_supports_owner_config_formats(tmp_path):
    config = tmp_path / "config.txt"
    config.write_text(
        "# comment\n"
        "DEEPSEEK_API_KEY：\n"
        "sk-unit-test-value-not-real\n"
        "CORAL_DSH_COMMAND=[\"C:\\\\fake\\\\DeepSeek Harness.exe\",\"C:\\\\fake\\\\lib\\\\bin.js\"]\n"
        "QUOTED = 'hello world'\n"
        "ASCII_COLON:\n"
        "next-line-value\n",
        encoding="utf-8",
    )
    vals = _load_env_values(config)
    assert vals["DEEPSEEK_API_KEY"] == "sk-unit-test-value-not-real"
    assert json.loads(vals["CORAL_DSH_COMMAND"]) == ["C:\\fake\\DeepSeek Harness.exe", "C:\\fake\\lib\\bin.js"]
    assert vals["QUOTED"] == "hello world"
    assert vals["ASCII_COLON"] == "next-line-value"


def test_settings_from_env_loads_env_directory_config(tmp_path, monkeypatch):
    hub = tmp_path / "hub"
    env_dir = hub / ".env"
    env_dir.mkdir(parents=True)
    (env_dir / "config.txt").write_text(
        "DEEPSEEK_API_KEY：\n"
        "sk-from-config-file\n"
        "CORAL_DSH_COMMAND=[\"C:\\\\a\\\\DeepSeek Harness.exe\",\"C:\\\\a\\\\bin.js\"]\n",
        encoding="utf-8",
    )
    with _preserve_env(_ENV_KEYS):
        monkeypatch.setenv("CORAL_HUB_DIR", str(hub))
        for key in ("DEEPSEEK_API_KEY", "CORAL_DSH_COMMAND", "CORAL_HUB_DATA_DIR"):
            os.environ.pop(key, None)
        s = Settings.from_env()
        assert s.api_key == "sk-from-config-file"
        assert s.dsh_cli_command == ["C:\\a\\DeepSeek Harness.exe", "C:\\a\\bin.js"]
        assert s.data_dir == (hub / "data").resolve() or s.data_dir == hub / "data"
        assert s.db_path == s.data_dir / "coral_hub.db"


def test_env_file_priority_and_external_env_wins(tmp_path, monkeypatch):
    hub = tmp_path / "hub"
    (hub / ".env").mkdir(parents=True)
    (hub / "backend").mkdir(parents=True)
    (hub / ".env" / "config.txt").write_text(
        "CORAL_HUB_DATA_DIR=" + str(tmp_path / "data_from_config_txt") + "\n"
        "CORAL_DISCUSS_TIMEOUT=610\n",
        encoding="utf-8",
    )
    (hub / "backend" / ".env").write_text(
        "CORAL_HUB_DATA_DIR=" + str(tmp_path / "data_from_backend_env") + "\n"
        "CORAL_DISCUSS_TIMEOUT=620\n"
        "CORAL_CODE_TIMEOUT=1300\n",
        encoding="utf-8",
    )
    with _preserve_env(_ENV_KEYS + ("CORAL_CODE_TIMEOUT",)):
        monkeypatch.setattr(config_module, "DEFAULT_HUB_DIR", hub)
        for key in _ENV_KEYS + ("CORAL_CODE_TIMEOUT",):
            os.environ.pop(key, None)
        s = Settings.from_env()
        # .env/config.txt is loaded before backend/.env (setdefault keeps the first value)
        assert s.data_dir.resolve() == (tmp_path / "data_from_config_txt").resolve()
        assert s.default_discuss_timeout == 610
        # backend/.env still fills keys that were not set by earlier files
        assert s.default_code_timeout == 1300

        # Exported process env overrides every config file.
        override_data = tmp_path / "data_from_process_env"
        monkeypatch.setenv("CORAL_HUB_DATA_DIR", str(override_data))
        monkeypatch.setenv("CORAL_HUB_TASKS_DIR", str(tmp_path / "tasks_from_process_env"))
        s2 = Settings.from_env()
        assert s2.data_dir.resolve() == override_data.resolve()
        assert s2.tasks_dir == tmp_path / "tasks_from_process_env"


def test_dot_env_file_layout_is_supported_and_wins_over_backend_env(tmp_path):
    hub = tmp_path / "hub"
    (hub / "backend").mkdir(parents=True)
    (hub / ".env").write_text(
        "export CORAL_HUB_DATA_DIR='" + str(tmp_path / "data_from_dot_env_file") + "'\n",
        encoding="utf-8",
    )
    (hub / "backend" / ".env").write_text(
        "CORAL_HUB_DATA_DIR=" + str(tmp_path / "data_from_backend_env") + "\n",
        encoding="utf-8",
    )
    with _preserve_env(_ENV_KEYS):
        import os as _os

        old_default = config_module.DEFAULT_HUB_DIR
        config_module.DEFAULT_HUB_DIR = hub
        try:
            for key in _ENV_KEYS:
                _os.environ.pop(key, None)
            s = Settings.from_env()
        finally:
            config_module.DEFAULT_HUB_DIR = old_default
        assert s.data_dir.resolve() == (tmp_path / "data_from_dot_env_file").resolve()


def test_coral_hub_dir_can_be_redirected_from_local_config_file(tmp_path):
    default_hub = tmp_path / "default_hub"
    (default_hub / ".env").mkdir(parents=True)
    target_hub = tmp_path / "target_hub"
    (target_hub / ".env").mkdir(parents=True)
    (default_hub / ".env" / "config.txt").write_text(
        "CORAL_HUB_DIR=" + str(target_hub) + "\n",
        encoding="utf-8",
    )
    (target_hub / ".env" / "config.txt").write_text(
        "CORAL_HUB_DATA_DIR=" + str(tmp_path / "data_from_target_hub") + "\n"
        "DEEPSEEK_API_KEY=sk-target-hub-not-real\n",
        encoding="utf-8",
    )
    with _preserve_env(_ENV_KEYS):
        old_default = config_module.DEFAULT_HUB_DIR
        config_module.DEFAULT_HUB_DIR = default_hub
        try:
            for key in _ENV_KEYS:
                os.environ.pop(key, None)
            s = Settings.from_env()
        finally:
            config_module.DEFAULT_HUB_DIR = old_default
        assert s.hub_dir == target_hub.resolve()
        assert s.data_dir.resolve() == (tmp_path / "data_from_target_hub").resolve()
        assert s.api_key == "sk-target-hub-not-real"


def test_env_sources_track_external_and_config_file_origins(tmp_path, monkeypatch):
    hub = tmp_path / "hub"
    (hub / ".env").mkdir(parents=True)
    config_path = hub / ".env" / "config.txt"
    config_path.write_text(
        "CORAL_HUB_DATA_DIR=" + str(tmp_path / "data_from_file") + "\n"
        "DEEPSEEK_API_KEY=sk-source-test-not-real\n",
        encoding="utf-8",
    )
    with _preserve_env(_ENV_KEYS):
        monkeypatch.setattr(config_module, "DEFAULT_HUB_DIR", hub)
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        monkeypatch.setenv("CORAL_HUB_TASKS_DIR", str(tmp_path / "tasks_from_env"))
        s = Settings.from_env()
        assert Path(s.env_sources["CORAL_HUB_DATA_DIR"]) == config_path.resolve()
        assert Path(s.env_sources["DEEPSEEK_API_KEY"]) == config_path.resolve()
        assert s.env_sources["CORAL_HUB_TASKS_DIR"] == "env"
        assert "CORAL_HUB_ROOMS_DIR" not in s.env_sources
