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


def _run_ps_json(shell: str, script: str) -> dict:
    proc = subprocess.run(
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, f"PowerShell failed: {proc.stderr}\n{proc.stdout}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_start_hub_clears_sandbox_runtime_env(powershell):
    cmd = (
        f". {_ps_quote(str(START_SCRIPT))}; "
        "$sep = [System.IO.Path]::PathSeparator; "
        "$envMap = @{ "
        "PATH = 'C:\\Windows\\System32'; "
        "DEEPSEEK_API_KEY = 'keep-me'; "
        "PYTHONPATH = ('D:\\wb\\cli\\vendor\\sandbox-center-runtime-kit\\shim' + $sep + 'D:\\custom\\py'); "
        "CODEBUDDY_SAFE_DELETE_BULK_GUARD = '1'; "
        "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR = 'D:\\tmp\\state'; "
        "CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD = '50'; "
        "CODEBUDDY_TOOL_CALL_ID = 'call_1'; "
        "CODEBUDDY_CONVERSATION_MESSAGE_ID = 'msg_1'; "
        "CODEBUDDY_CONVERSATION_REQUEST_ID = 'req_1'; "
        "CODEBUDDY_ROOT_REQUEST_ID = 'root_1'; "
        "GENIE_TRASH_DIR = 'D:\\trash' "
        "}; "
        "$removed = @(Clear-CoralSandboxRuntimeEnv -TargetEnv $envMap); "
        "$removed2 = @(Clear-CoralSandboxRuntimeEnv -TargetEnv $envMap); "
        "$onlyShim = @{ PYTHONPATH = 'D:\\wb\\sandbox-center-runtime-kit\\shim' }; "
        "$null = @(Clear-CoralSandboxRuntimeEnv -TargetEnv $onlyShim); "
        "@{ Removed = $removed; Second = $removed2; Keys = @($envMap.Keys); PyPath = [string]$envMap['PYTHONPATH']; KeyKeep = [string]$envMap['DEEPSEEK_API_KEY']; OnlyShimLeft = ($onlyShim.ContainsKey('PYTHONPATH')) } | ConvertTo-Json -Compress"
    )
    data = _run_ps_json(powershell, cmd)
    removed = set(data["Removed"])
    assert "CODEBUDDY_SAFE_DELETE_BULK_GUARD" in removed
    assert "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR" in removed
    assert "CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD" in removed
    assert "CODEBUDDY_TOOL_CALL_ID" in removed
    assert "CODEBUDDY_CONVERSATION_MESSAGE_ID" in removed
    assert "CODEBUDDY_CONVERSATION_REQUEST_ID" in removed
    assert "CODEBUDDY_ROOT_REQUEST_ID" in removed
    assert "GENIE_TRASH_DIR" in removed
    assert "PYTHONPATH" in removed
    assert data["Second"] == []
    assert data["PyPath"] == r"D:\custom\py"
    assert data["KeyKeep"] == "keep-me"
    assert data["OnlyShimLeft"] is False


def test_start_hub_deduplicates_case_colliding_env_keys(powershell):
    cmd = (
        f". {_ps_quote(str(START_SCRIPT))}; "
        "$d = [System.Collections.Generic.Dictionary[string,string]]::new([System.StringComparer]::Ordinal); "
        "$d.Add('HTTPS_PROXY', 'http://127.0.0.1:7890'); "
        "$d.Add('https_proxy', 'http://127.0.0.1:7891'); "
        "$d.Add('http_proxy', 'http://127.0.0.1:7892'); "
        "$d.Add('HTTP_PROXY', 'http://127.0.0.1:7893'); "
        "$d.Add('PATH', 'C:\\Windows'); "
        "$deduped = @(Resolve-CoralDuplicateEnvKeys -TargetEnv $d); "
        "@{ Deduped = $deduped; Count = $d.Count; Keys = @($d.Keys | Sort-Object); Https = $d['HTTPS_PROXY']; Http = $d['HTTP_PROXY']; Path = $d['PATH'] } | ConvertTo-Json -Compress"
    )
    data = _run_ps_json(powershell, cmd)
    assert set(data["Deduped"]) == {"HTTPS_PROXY", "HTTP_PROXY"}
    assert data["Count"] == 3
    assert data["Keys"] == ["HTTP_PROXY", "HTTPS_PROXY", "PATH"]
    assert data["Https"] == "http://127.0.0.1:7890"
    assert data["Http"] == "http://127.0.0.1:7893"
    assert data["Path"] == r"C:\Windows"


def test_start_hub_env_diagnostics_redacts_values(powershell, tmp_path):
    hub = tmp_path / "hub"
    (hub / ".env").mkdir(parents=True)
    secret = "sk-secret-must-never-appear-12345"
    cfg = hub / ".env" / "config.txt"
    cfg.write_text(f"DEEPSEEK_API_KEY={secret}\n", encoding="utf-8")
    cmd = (
        f". {_ps_quote(str(START_SCRIPT))}; "
        f"$boot = Get-CoralBootConfig -HubDir {_ps_quote(str(hub))} -ProcessEnv @{{}}; "
        "$procEnv = @{ CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD = '50'; PYTHONPATH = 'D:\\wb\\sandbox-center-runtime-kit\\shim' }; "
        "$diag = Get-CoralEnvDiagnostics -Boot $boot -ProcessEnv $procEnv; "
        "$diag | ConvertTo-Json -Depth 4 -Compress"
    )
    proc = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, f"PowerShell failed: {proc.stderr}"
    raw_out = proc.stdout.strip().splitlines()[-1]
    assert secret not in raw_out
    data = json.loads(raw_out)
    entries = {e["Name"]: e for e in data["Entries"]}
    assert entries["DEEPSEEK_API_KEY"]["Present"] is True
    assert entries["DEEPSEEK_API_KEY"]["Length"] == len(secret)
    assert Path(entries["DEEPSEEK_API_KEY"]["Source"]).resolve() == cfg.resolve()
    assert data["SandboxKeys"] == ["CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD"]
    assert data["HasSandboxShim"] is True
