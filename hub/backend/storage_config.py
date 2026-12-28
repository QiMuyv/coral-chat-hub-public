"""Owner-only storage location settings helpers (v0.3 / W-3).

Invariants:
- Read/write ONLY the six whitelisted storage keys in local env files.
- Never return or log secrets / full config content.
- Never hot-switch the running Settings / SQLite connection; a restart is required.
- Atomic, line-preserving config updates keep comments, BOM, line endings,
  ``KEY：`` newline format and untouched lines byte-identical.
"""
from __future__ import annotations

import codecs
import os
import re
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any

from .config import (
    STORAGE_ENV_KEY,
    Settings,
    _load_env_values,
    env_file_candidates,
    parse_env_text,
)

FIELD_ORDER: tuple[str, ...] = tuple(STORAGE_ENV_KEY.keys())
_WRITE_LOCK = threading.Lock()
_WIN_FORBIDDEN_CHARS = set('<>"|?*')
_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")


class StorageConfigError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _safe_resolve(value: str | Path) -> Path:
    try:
        return Path(value).resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        try:
            return Path(os.path.abspath(str(value)))
        except Exception:
            return Path(str(value))


def _norm_path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junc = getattr(path, "is_junction", None)
    if callable(is_junc):
        try:
            if is_junc():
                return True
        except OSError:
            return True
    return False


def _blocked_system_roots() -> list[Path]:
    roots: list[Path] = []
    if os.name == "nt":
        for env_key in ("WINDIR", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            raw = os.environ.get(env_key)
            if raw:
                roots.append(_safe_resolve(raw))
        for drive in {os.environ.get("SystemDrive", "C:"), "C:"}:
            d = drive.rstrip("\\/")
            for name in ("Windows", "Program Files", "Program Files (x86)", "ProgramData"):
                roots.append(_safe_resolve(f"{d}\\{name}"))
    else:
        for raw in ("/etc", "/usr", "/bin", "/sbin", "/var", "/sys", "/proc", "/dev", "/boot"):
            roots.append(_safe_resolve(raw))
    return roots


def validate_storage_path(field: str, raw: str, hub_dir: Path) -> str:
    """Validate a storage directory path; return resolved absolute path string."""
    if field not in STORAGE_ENV_KEY:
        raise StorageConfigError(422, f"unsupported storage field: {field}")
    if not isinstance(raw, str):
        raise StorageConfigError(422, f"{field}: path must be a string")
    value = raw.strip()
    if not value:
        raise StorageConfigError(422, f"{field}: path must not be empty")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise StorageConfigError(422, f"{field}: path contains control characters")
    if os.name == "nt":
        if value.startswith(("\\\\", "//")):
            raise StorageConfigError(422, f"{field}: UNC/device paths are not allowed")
        if not _WINDOWS_ABS_RE.match(value):
            raise StorageConfigError(422, f"{field}: must be an absolute Windows drive path")
        if any(ch in _WIN_FORBIDDEN_CHARS for ch in value):
            raise StorageConfigError(422, f"{field}: path contains invalid Windows characters")
        if ":" in value[2:]:
            raise StorageConfigError(422, f"{field}: path contains an invalid colon")
        if not Path(value[:2] + "\\").exists():
            raise StorageConfigError(422, f"{field}: drive does not exist")
    else:
        if not value.startswith("/") or value.startswith("//"):
            raise StorageConfigError(422, f"{field}: must be an absolute path")
    candidate = Path(value)
    if not candidate.is_absolute():
        raise StorageConfigError(422, f"{field}: must be an absolute path")
    resolved = _safe_resolve(candidate)
    if candidate.anchor:
        anchor_resolved = _safe_resolve(Path(candidate.anchor))
        if _norm_path_key(resolved) == _norm_path_key(anchor_resolved):
            raise StorageConfigError(422, f"{field}: drive/filesystem root is not allowed")
    resolved_norm = _norm_path_key(resolved)
    for blocked in _blocked_system_roots():
        blocked_norm = _norm_path_key(blocked)
        if resolved_norm == blocked_norm or resolved_norm.startswith(blocked_norm + os.sep):
            raise StorageConfigError(422, f"{field}: system directories are not allowed")
    if candidate.exists() or candidate.is_symlink():
        if _is_link_or_junction(candidate):
            raise StorageConfigError(422, f"{field}: symlink/junction paths are not allowed")
        if not candidate.is_dir():
            raise StorageConfigError(422, f"{field}: path exists and is not a directory")
    ancestor = candidate
    while not ancestor.exists() and ancestor != ancestor.parent:
        if _is_link_or_junction(ancestor):
            raise StorageConfigError(422, f"{field}: symlink/junction paths are not allowed")
        ancestor = ancestor.parent
    if _is_link_or_junction(ancestor):
        raise StorageConfigError(422, f"{field}: symlink/junction paths are not allowed")
    if not ancestor.is_dir():
        raise StorageConfigError(422, f"{field}: parent path is not a directory")
    hub_resolved = _safe_resolve(hub_dir)
    forbidden_exact = {
        _norm_path_key(hub_resolved),
        _norm_path_key(hub_resolved.parent),
        _norm_path_key(hub_resolved / "backend"),
        _norm_path_key(hub_resolved / "frontend"),
        _norm_path_key(hub_resolved / "xiaoqi_adapter"),
        _norm_path_key(hub_resolved / ".git"),
    }
    if resolved_norm in forbidden_exact:
        raise StorageConfigError(422, f"{field}: path must not point at the Hub source tree")
    try:
        if not os.access(ancestor, os.W_OK):
            raise StorageConfigError(422, f"{field}: directory is not writable")
    except OSError:
        pass
    return str(resolved)


def _preview_config(settings: Settings) -> tuple[dict[str, str], dict[str, str]]:
    """Return effective raw storage values + provenance after config replay.

    Never mutates os.environ; external env keys are read only when their startup
    provenance was ``env`` (so locked_by_env stays authoritative).
    """
    values: dict[str, str] = {}
    sources: dict[str, str] = {}
    storage_keys = set(STORAGE_ENV_KEY.values())
    for key in STORAGE_ENV_KEY.values():
        if settings.env_sources.get(key) == "env" and key in os.environ:
            values[key] = os.environ[key]
            sources[key] = "env"
    for path in env_file_candidates(settings.hub_dir):
        if not path.is_file():
            continue
        for key, val in _load_env_values(path).items():
            upper = key.upper()
            if upper in storage_keys and upper not in values:
                values[upper] = val
                sources[upper] = str(path)
    return values, sources


def _storage_items(settings: Settings) -> list[dict[str, Any]]:
    values, sources = _preview_config(settings)
    hub_dir = _safe_resolve(settings.hub_dir)
    root = hub_dir.parent
    data_raw = values.get("CORAL_HUB_DATA_DIR")
    data_effective = _safe_resolve(data_raw) if data_raw else _safe_resolve(hub_dir / "data")
    defaults = {
        "data_dir": hub_dir / "data",
        "tasks_dir": root / "tasks",
        "rooms_dir": root / "rooms",
        "archive_dir": root / "archive",
        "dsh_home": data_effective / "dsh_home",
        "context_cache_dir": data_effective / "context_cache",
    }
    items: list[dict[str, Any]] = []
    for field in FIELD_ORDER:
        key = STORAGE_ENV_KEY[field]
        default_path = _safe_resolve(defaults[field])
        src = sources.get(key)
        if src == "env":
            source = "env"
            detail = "process environment"
            locked = True
            value_path = _safe_resolve(values.get(key, ""))
        elif src:
            source = "config_file"
            detail = src
            locked = False
            value_path = _safe_resolve(values.get(key, str(default_path)))
        else:
            source = "default"
            detail = ""
            locked = False
            value_path = default_path
        runtime_path = _safe_resolve(getattr(settings, field))
        pending = _norm_path_key(value_path) != _norm_path_key(runtime_path)
        items.append(
            {
                "field": field,
                "env_key": key,
                "value": str(value_path),
                "default_value": str(default_path),
                "source": source,
                "source_detail": detail,
                "locked_by_env": locked,
                "pending_restart": pending,
                "exists": value_path.exists(),
            }
        )
    return items


def _target_config_file(hub_dir: Path) -> Path:
    hub_dir = _safe_resolve(hub_dir)
    for path in env_file_candidates(hub_dir):
        if path.is_file():
            return path
    return hub_dir / ".env" / "config.txt"


def get_storage_config(settings: Settings, *, running_rooms: int = 0) -> dict[str, Any]:
    hub_dir = _safe_resolve(settings.hub_dir)
    items = _storage_items(settings)
    existing = [str(p) for p in env_file_candidates(hub_dir) if p.is_file()]
    restart_required = any(bool(item["pending_restart"]) for item in items)
    warnings: list[str] = []
    if restart_required:
        warnings.append("存在已保存但尚未生效的存储位置更改，请重启 start_hub.ps1 生效。")
    if int(running_rooms) > 0:
        warnings.append(
            f"当前有 {int(running_rooms)} 个运行中/等待中的房间；更改存储位置不会热切换，重启前旧房间数据仍保留在原路径。"
        )
    return {
        "items": items,
        "config_file": str(_target_config_file(hub_dir)),
        "config_files": existing,
        "restart_required": restart_required,
        "running_rooms": int(running_rooms),
        "warnings": warnings,
    }


def _split_line_ending(line: str) -> tuple[str, str]:
    for end in ("\r\n", "\n", "\r"):
        if line.endswith(end):
            return line[: -len(end)], end
    return line, ""


def _detect_newline(text: str) -> str:
    if "\r\n" in text:
        return "\r\n"
    if "\n" in text:
        return "\n"
    if "\r" in text:
        return "\r"
    return "\r\n" if os.name == "nt" else "\n"


def _apply_env_text_edit(text: str, key: str, value: str | None) -> str:
    """Line-preserving single-key update/removal; value=None removes all matches."""
    lines = text.splitlines(keepends=True)
    target = key.upper()
    out: list[str] = []
    found = False
    i = 0
    n = len(lines)
    while i < n:
        raw_line = lines[i]
        body, ending = _split_line_ending(raw_line)
        stripped = body.strip()
        if not stripped or stripped.startswith("#"):
            out.append(raw_line)
            i += 1
            continue
        candidate = stripped[len("export "):].strip() if stripped.startswith("export ") else stripped
        if "=" in candidate:
            key_part, _ = candidate.split("=", 1)
            if key_part.strip().upper() == target:
                found = True
                if value is not None:
                    eq_idx = body.find("=")
                    if eq_idx >= 0:
                        out.append(body[: eq_idx + 1] + value + ending)
                    else:
                        out.append(f"{key}={value}{ending}")
            else:
                out.append(raw_line)
            i += 1
            continue
        if candidate.endswith("：") or candidate.endswith(":"):
            key_part = candidate[:-1].strip()
            if key_part.upper() == target:
                found = True
                j = i + 1
                while j < n and not lines[j].strip():
                    j += 1
                if value is not None:
                    out.append(raw_line)
                    for k in range(i + 1, j):
                        out.append(lines[k])
                    if j < n:
                        val_body, val_ending = _split_line_ending(lines[j])
                        indent = val_body[: len(val_body) - len(val_body.lstrip())]
                        out.append(indent + value + val_ending)
                        i = j + 1
                    else:
                        indent = body[: len(body) - len(body.lstrip())]
                        out.append(indent + value + _detect_newline(text))
                        i = n
                else:
                    i = j + 1 if j < n else n
                continue
        out.append(raw_line)
        i += 1
    if value is not None and not found:
        newline = _detect_newline(text)
        if out:
            last_body, last_ending = _split_line_ending(out[-1])
            if not last_ending:
                out[-1] = last_body + newline
        out.append(f"{key}={value}{newline}")
    return "".join(out)


def _expected_after(original: dict[str, str], edits: dict[str, str | None]) -> dict[str, str]:
    edit_upper = {k.upper(): (k, v) for k, v in edits.items()}
    expected: dict[str, str] = {}
    for key, val in original.items():
        if key.upper() in edit_upper:
            continue
        expected[key] = val
    for upper, (_, val) in edit_upper.items():
        if val is None:
            continue
        existing_key = next((ok for ok in original if ok.upper() == upper), None)
        expected[existing_key or upper] = val
    return expected


def _write_config_file_atomic(
    path: Path,
    text: str,
    had_bom: bool,
    expected: dict[str, str],
) -> None:
    if parse_env_text(text) != expected:
        raise StorageConfigError(500, "failed to verify rewritten configuration")
    payload = (codecs.BOM_UTF8 if had_bom else b"") + text.encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StorageConfigError(500, "failed to prepare configuration directory") from exc
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".coral_env_", suffix=".tmp")
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        try:
            recheck = parse_env_text(tmp_path.read_bytes().decode("utf-8-sig"))
        except Exception as exc:
            raise StorageConfigError(500, "failed to verify rewritten configuration") from exc
        if recheck != expected:
            raise StorageConfigError(500, "failed to verify rewritten configuration")
        if path.exists():
            try:
                os.chmod(tmp_path, stat.S_IMODE(path.stat().st_mode))
            except OSError:
                pass
        os.replace(tmp_path, path)
        tmp_path = None
    except StorageConfigError:
        raise
    except Exception as exc:
        raise StorageConfigError(500, "failed to update local configuration file") from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _read_config_file(path: Path) -> tuple[str, bool, dict[str, str]]:
    raw = path.read_bytes()
    had_bom = raw.startswith(codecs.BOM_UTF8)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise StorageConfigError(500, "local config file is not valid UTF-8") from exc
    return text, had_bom, parse_env_text(text)


def _apply_env_edits(
    hub_dir: Path,
    set_values: dict[str, str],
    reset_keys: list[str],
) -> None:
    hub_dir = _safe_resolve(hub_dir)
    existing = [p for p in env_file_candidates(hub_dir) if p.is_file()]
    target = existing[0] if existing else (hub_dir / ".env" / "config.txt")
    edits: dict[Path, dict[str, str | None]] = {}
    if set_values:
        edits.setdefault(target, {}).update(set_values)
    reset_upper = {k.upper() for k in reset_keys}
    if reset_upper:
        for path in existing:
            try:
                parsed = _load_env_values(path)
            except Exception:
                parsed = {}
            for orig_key in parsed.keys():
                if orig_key.upper() in reset_upper:
                    edits.setdefault(path, {})[orig_key] = None
    for path, file_edits in edits.items():
        if path.is_file():
            text, had_bom, original = _read_config_file(path)
        else:
            text, had_bom, original = "", True, {}
        expected = _expected_after(original, file_edits)
        new_text = text
        for key, val in file_edits.items():
            new_text = _apply_env_text_edit(new_text, key, val)
        _write_config_file_atomic(path, new_text, had_bom, expected)


def _locked_fields(settings: Settings, fields: list[str]) -> list[str]:
    return [
        field
        for field in fields
        if settings.env_sources.get(STORAGE_ENV_KEY[field]) == "env"
    ]


def update_storage_config(
    settings: Settings,
    set_values: dict[str, str] | None = None,
    reset_fields: list[str] | None = None,
    *,
    confirm: bool = False,
    running_rooms: int = 0,
) -> dict[str, Any]:
    set_values = {} if set_values is None else set_values
    reset_fields = [] if reset_fields is None else reset_fields
    if not isinstance(set_values, dict):
        raise StorageConfigError(422, "set must be an object of field -> path")
    if not isinstance(reset_fields, list):
        raise StorageConfigError(422, "reset must be an array of field names")
    unknown = [field for field in set_values if not isinstance(field, str) or field not in STORAGE_ENV_KEY]
    if unknown:
        raise StorageConfigError(422, f"unsupported storage field(s): {', '.join(map(str, unknown))}")
    reset_norm: list[str] = []
    for field in reset_fields:
        if not isinstance(field, str) or field not in STORAGE_ENV_KEY:
            raise StorageConfigError(422, f"unsupported storage field: {field}")
        if field not in reset_norm:
            reset_norm.append(field)
    overlap = sorted(set(set_values.keys()) & set(reset_norm))
    if overlap:
        raise StorageConfigError(422, f"field cannot be in both set and reset: {', '.join(overlap)}")

    locked = _locked_fields(settings, list(set_values.keys()) + reset_norm)
    if locked:
        raise StorageConfigError(
            409,
            f"locked by process environment: {', '.join(STORAGE_ENV_KEY[f] for f in locked)}",
        )

    validated_set: dict[str, str] = {}
    for field, raw in set_values.items():
        validated_set[field] = validate_storage_path(field, raw, settings.hub_dir)

    with _WRITE_LOCK:
        current = get_storage_config(settings, running_rooms=running_rooms)
        current_map = {item["field"]: item for item in current["items"]}
        set_changes: dict[str, str] = {}
        for field, new_path in validated_set.items():
            if _norm_path_key(new_path) == _norm_path_key(current_map[field]["value"]):
                continue
            set_changes[field] = new_path

        existing_files = [p for p in env_file_candidates(_safe_resolve(settings.hub_dir)) if p.is_file()]
        file_parsed: list[dict[str, str]] = []
        for path in existing_files:
            try:
                file_parsed.append(_load_env_values(path))
            except Exception:
                file_parsed.append({})
        reset_changes: list[str] = []
        for field in reset_norm:
            key_upper = STORAGE_ENV_KEY[field].upper()
            present = any(any(k.upper() == key_upper for k in parsed.keys()) for parsed in file_parsed)
            if present:
                reset_changes.append(field)

        if not set_changes and not reset_changes:
            return {
                "ok": True,
                "saved_fields": [],
                "reset_fields": [],
                "config_file": current["config_file"],
                "restart_required": current["restart_required"],
                "migrated": False,
                "warnings": current["warnings"],
                "items": current["items"],
            }
        if not confirm:
            raise StorageConfigError(409, "CONFIRM_REQUIRED: storage location changes require confirm=true")

        set_key_values = {STORAGE_ENV_KEY[f]: v for f, v in set_changes.items()}
        reset_keys = [STORAGE_ENV_KEY[f] for f in reset_changes]
        _apply_env_edits(settings.hub_dir, set_key_values, reset_keys)

        after = get_storage_config(settings, running_rooms=running_rooms)
        warnings: list[str] = []
        if after["restart_required"]:
            warnings.append("存储位置更改将在重启 start_hub.ps1 后生效；不会自动迁移旧数据。")
        else:
            warnings.append("配置已保存；生效值与当前运行值一致，无需重启。")
        if int(running_rooms) > 0:
            warnings.append(
                f"当前有 {int(running_rooms)} 个运行中/等待中的房间；重启后它们仍保留在旧存储位置，新路径不会自动带入旧数据。"
            )
        if "data_dir" in set_changes or "data_dir" in reset_changes:
            warnings.append(
                "data_dir 变更不会自动复制旧目录中的 coral_hub.db* / tokens.local.json / q1_bridge.local.json / "
                "context_cache / dsh_home；如需保留历史数据请先手动复制到新目录。"
            )
        return {
            "ok": True,
            "saved_fields": list(set_changes.keys()),
            "reset_fields": list(reset_changes),
            "config_file": after["config_file"],
            "restart_required": after["restart_required"],
            "migrated": False,
            "warnings": warnings,
            "items": after["items"],
        }
