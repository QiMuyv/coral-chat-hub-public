"""Tests for start_hub.ps1 config-source alignment (Plan B)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HUB_ROOT = Path(__file__).resolve().parents[2]
START_SCRIPT = HUB_ROOT / "start_hub.ps1"

_SHELLS = []
for _name in ("pwsh", "powershell"):
    _exe = shutil.which(_name)
    if _exe and _exe not in _SHELLS:
        _SHELLS.append(_exe)


@pytest.fixture(params=_SHELLS or [None], ids=lambda p: Path(p).stem if p else "no-powershell")
def powershell(request):
    if not request.param:
        pytest.skip("PowerShell is not installed")
    return request.param


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _boot_config(shell: str, hub_dir: Path, process_env: dict[str, str] | None = None) -> dict:
    entries = "; ".join(f"{k} = {_ps_quote(v)}" for k, v in (process_env or {}).items())
    cmd = (
        f". {_ps_quote(str(START_SCRIPT))}; "
        f"$r = Get-CoralBootConfig -HubDir {_ps_quote(str(hub_dir))} -ProcessEnv @{{ {entries} }}; "
        "@{ HubDir = $r.HubDir; DataDir = $r.DataDir; ConfigFiles = @($r.ConfigFiles) } | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, f"PowerShell failed: {proc.stderr}"
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    files = data.get("ConfigFiles") or []
    if isinstance(files, str):
        files = [files]
    data["ConfigFiles"] = files
    return data


def test_start_hub_script_keeps_utf8_bom():
    # Windows PowerShell 5.1 needs the BOM to parse the script's Chinese strings.
    assert START_SCRIPT.read_bytes().startswith(b"\xef\xbb\xbf")


def test_start_hub_config_priority_and_owner_formats(powershell, tmp_path):
    hub = tmp_path / "hub"
    (hub / ".env").mkdir(parents=True)
    (hub / "backend").mkdir(parents=True)
    data_from_txt = tmp_path / "data_from_config_txt"
    data_from_backend = tmp_path / "data_from_backend_env"
    (hub / ".env" / "config.txt").write_text(
        "# owner layout: fullwidth colon + next line\n"
        f'CORAL_HUB_DATA_DIR = "{data_from_txt}"\n'
        "CORAL_DISCUSS_TIMEOUT：\n"
        "610\n",
        encoding="utf-8",
    )
    (hub / "backend" / ".env").write_text(
        f"CORAL_HUB_DATA_DIR={data_from_backend}\n",
        encoding="utf-8",
    )
    result = _boot_config(powershell, hub)
    assert Path(result["DataDir"]).resolve() == data_from_txt.resolve()
    assert [Path(p).resolve() for p in result["ConfigFiles"]] == [
        (hub / ".env" / "config.txt").resolve(),
        (hub / "backend" / ".env").resolve(),
    ]


def test_start_hub_dotenv_file_relative_data_dir_and_process_env_wins(powershell, tmp_path):
    hub = tmp_path / "hub"
    (hub / "backend").mkdir(parents=True)
    (hub / ".env").write_text(
        "export CORAL_HUB_DATA_DIR='relative_data_dir'\n",
        encoding="utf-8",
    )
    result = _boot_config(powershell, hub)
    assert Path(result["DataDir"]).resolve() == (hub / "relative_data_dir").resolve()
    assert [Path(p).resolve() for p in result["ConfigFiles"]] == [(hub / ".env").resolve()]

    override = tmp_path / "data_from_process_env"
    result2 = _boot_config(powershell, hub, {"CORAL_HUB_DATA_DIR": str(override)})
    assert Path(result2["DataDir"]).resolve() == override.resolve()


def test_start_hub_hub_dir_redirect_from_config(powershell, tmp_path):
    default_hub = tmp_path / "default_hub"
    (default_hub / ".env").mkdir(parents=True)
    target_hub = tmp_path / "target_hub"
    (target_hub / ".env").mkdir(parents=True)
    data_from_target = tmp_path / "data_from_target"
    (default_hub / ".env" / "config.txt").write_text(
        f"CORAL_HUB_DIR={target_hub}\n",
        encoding="utf-8",
    )
    (target_hub / ".env" / "config.txt").write_text(
        f"CORAL_HUB_DATA_DIR={data_from_target}\n",
        encoding="utf-8",
    )
    result = _boot_config(powershell, default_hub)
    assert Path(result["HubDir"]).resolve() == target_hub.resolve()
    assert Path(result["DataDir"]).resolve() == data_from_target.resolve()
    assert (target_hub / ".env" / "config.txt").resolve().as_posix() in [Path(p).resolve().as_posix() for p in result["ConfigFiles"]]


def test_start_hub_defaults_when_no_config(powershell, tmp_path):
    hub = tmp_path / "empty_hub"
    hub.mkdir()
    result = _boot_config(powershell, hub)
    assert Path(result["DataDir"]).resolve() == (hub / "data").resolve()
    assert result["ConfigFiles"] == []
