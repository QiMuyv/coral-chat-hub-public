"""Read-only file preview for chat-bubble Markdown file references.

Owned by xiaoyu (parallel window W-1 / barrier B-001).

Contract: ``GET /api/rooms/{room_id}/file?path=...&mode=text|raw``

Security model (fail-closed):
  * Only ``Authorization: Bearer`` auth is handled by the route (never query token).
  * Allowed read roots are:
      1. ``settings.rooms_dir / room_id / "workspace"`` (current room only)
      2. ``settings.hub_dir`` (hub source tree)
      3. ``project_root = hub_dir.parent`` (project tree, ``root_kind="project"``)
      4. any other readable local path on any drive (``root_kind="local"``)
  * Preview is always read-only and root-unrestricted in every permission mode;
    it remains subject to all path-safety and sensitive-file blacklists below.
  * Reject null bytes, control characters, UNC / device paths, ADS streams,
    ``..`` traversal, symlinks / Windows junctions on any path component,
    and everything outside the permitted roots/allowlist.
  * Block sensitive directories/files (secrets, databases, diaries, caches,
    node_modules, venvs, git metadata, hub ``data/`` subtree, etc.).
  * Text mode: UTF-8 only, no NUL bytes, max 512 KiB.
  * Raw mode: raster images only (png/jpg/jpeg/webp/gif), no SVG, magic-byte
    validated, max 8 MiB.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .hub import HubError

MAX_TEXT_BYTES = 512 * 1024
MAX_RAW_BYTES = 8 * 1024 * 1024
MAX_PATH_CHARS = 4096

_RAW_IMAGE_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

# Directory segments that must never be served (case-insensitive).
# Mirrors HubService._WRITE_BLACKLIST_PARTS and adds dependency/cache dirs.
_BLOCKED_DIR_PARTS = frozenset(
    {
        ".env",
        ".venv",
        "node_modules",
        "__pycache__",
        ".git",
        ".pytest_cache",
        ".coral_cache",
        "dsh_home",
    }
)

# File-name globs that must never be served (matched against lowercase basename).
_BLOCKED_FILE_GLOBS = (
    ".env",
    ".env.*",
    "*.local.json",
    "tokens.*",
    "q1_bridge.*",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.sqlite*",
    "*.key",
    "*.pem",
    "*.pfx",
    "*.secret*",
    "*diary*.md",
)

# First path segment under hub_dir that must never be exposed (data/logs/other
# rooms/archives/tasks). Only checked for files classified as hub-source reads,
# so a room workspace may still contain its own ``data/*.csv`` files.
_HUB_BLOCKED_TOP_SEGMENTS = frozenset({"data", "rooms", "archive", "tasks"})

# Project-root runtime/private directories that remain blocked even for the
# project-root documentation allowlist (and for full_rw local previews).
_PROJECT_BLOCKED_TOP_SEGMENTS = frozenset({"inbox", "backups"})

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_LINE_FRAGMENT_RE = re.compile(r"#L(\d+)(?:-L?(\d+))?$", re.IGNORECASE)
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

_LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "jsx",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".json": "json",
    ".jsonl": "json",
    ".md": "markdown",
    ".markdown": "markdown",
    ".css": "css",
    ".scss": "scss",
    ".html": "html",
    ".htm": "html",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "ini",
    ".ps1": "powershell",
    ".psm1": "powershell",
    ".sh": "bash",
    ".bat": "batch",
    ".cmd": "batch",
    ".sql": "sql",
    ".txt": "text",
    ".csv": "csv",
    ".tsv": "tsv",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".php": "php",
    ".rb": "ruby",
    ".tex": "latex",
    ".log": "log",
}


@dataclass(frozen=True)
class RawFilePreview:
    """Binary payload for ``mode=raw`` (raster images only)."""

    content: bytes
    media_type: str
    filename: str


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


def _norm(path: Path) -> str:
    return os.path.normcase(str(path))


def _is_same_or_under(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([_norm(path), _norm(root)]) == _norm(root)
    except ValueError:
        return False


def _safe_resolve(path: Path) -> Path:
    try:
        return path.resolve(strict=False)
    except (OSError, ValueError) as exc:
        raise HubError(403, "path cannot be resolved safely") from exc


def _strip_line_fragment(value: str) -> str:
    """Strip a trailing ``#L10`` / ``#L10-L20`` line anchor (keeps other ``#``)."""
    return _LINE_FRAGMENT_RE.sub("", value, count=1)


def _parse_requested_path(raw: Any) -> str:
    """Validate and normalize the ``path`` query parameter.

    Returns either an absolute Windows path or a relative path (which the
    caller resolves against the current room workspace).
    """
    if not isinstance(raw, str):
        raise HubError(400, "path is required")
    if "\x00" in raw:
        raise HubError(400, "path contains a null byte")
    text = raw.strip()
    if not text:
        raise HubError(400, "path is required")
    if len(text) > MAX_PATH_CHARS:
        raise HubError(400, "path is too long")

    if text[:7].lower() == "file://":
        rest = unquote(text[7:])
        had_empty_authority = text[7:].startswith("/")
        if rest.startswith("/"):
            # file:///E:/path/to/file -> E:/path/to/file
            rest = rest[1:]
        if not rest or not had_empty_authority or rest.startswith(("/", "\\")):
            raise HubError(403, "UNC or network file paths are not allowed")
        if not _WINDOWS_DRIVE_RE.match(rest):
            raise HubError(400, "file URI must point to an absolute Windows drive path")
        path_part = _strip_line_fragment(rest).strip()
    elif text[:5].lower() == "file:":
        raise HubError(400, "unsupported file URI (expected file:///...)")
    else:
        if _SCHEME_RE.match(text) and not _WINDOWS_DRIVE_RE.match(text):
            raise HubError(400, "unsupported path scheme")
        path_part = _strip_line_fragment(text).strip()

    if not path_part:
        raise HubError(400, "path is required")
    if len(path_part) > MAX_PATH_CHARS:
        raise HubError(400, "path is too long")
    if any(ord(ch) < 32 for ch in path_part):
        raise HubError(400, "path contains control characters")
    if path_part.startswith(("\\\\", "//")):
        raise HubError(403, "UNC or device paths are not allowed")
    if path_part[0] in ("\\", "/"):
        raise HubError(403, "root-relative paths are not allowed")
    if any(ch in path_part for ch in '*?"<>|'):
        raise HubError(400, "path contains illegal characters")

    if _WINDOWS_DRIVE_RE.match(path_part):
        remainder = path_part[2:]
    else:
        remainder = path_part
    if ":" in remainder:
        raise HubError(403, "alternate data streams are not allowed")

    try:
        parts = Path(path_part).parts
    except (OSError, ValueError) as exc:
        raise HubError(400, "invalid path") from exc
    if any(part == ".." for part in parts):
        raise HubError(403, "path traversal is not allowed")
    for part in parts:
        if part in ("", ".", ".."):
            continue
        if part.endswith((" ", ".")):
            raise HubError(400, "path component must not end with a dot or space")
        stem = part.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise HubError(400, "reserved Windows device names are not allowed")
    if not path_part.strip("."):
        raise HubError(400, "invalid path")
    return path_part


def _check_blacklist(
    resolved: Path,
    root_kind: str,
    settings,
    hub_root: Path,
) -> None:
    low_parts = [part.lower() for part in resolved.parts]
    if any(part in _BLOCKED_DIR_PARTS for part in low_parts):
        raise HubError(403, "path targets a blocked directory")

    name = resolved.name.lower()
    for pattern in _BLOCKED_FILE_GLOBS:
        if fnmatch.fnmatchcase(name, pattern):
            raise HubError(403, "path targets a blocked file")

    if root_kind == "hub":
        try:
            rel_parts = resolved.relative_to(hub_root).parts
        except ValueError:
            rel_parts = ()
        if rel_parts and rel_parts[0].lower() in _HUB_BLOCKED_TOP_SEGMENTS:
            raise HubError(403, "path targets a blocked hub subtree")

    project_root = hub_root.parent
    if _is_same_or_under(resolved, project_root):
        try:
            project_parts = resolved.relative_to(project_root).parts
        except ValueError:
            project_parts = ()
        if project_parts and project_parts[0].lower() in _PROJECT_BLOCKED_TOP_SEGMENTS:
            raise HubError(403, "path targets a blocked project subtree")

    # Always block the configured data / DSH home trees and the token/DB files,
    # even if they are configured outside hub_dir.
    sensitive_roots: list[Path] = [hub_root / "data"]
    for attr in ("data_dir", "dsh_home", "tasks_dir", "archive_dir"):
        value = getattr(settings, attr, None)
        if value is not None:
            sensitive_roots.append(Path(value))
    for sensitive in sensitive_roots:
        if _is_same_or_under(resolved, _safe_resolve(sensitive)):
            raise HubError(403, "path targets a blocked sensitive directory")

    for attr in ("tokens_file", "db_path"):
        value = getattr(settings, attr, None)
        if value is not None and _is_same_or_under(resolved, _safe_resolve(Path(value))):
            raise HubError(403, "path targets a blocked sensitive file")


def _resolve_preview_path(settings, room_id: str, raw: str) -> tuple[Path, str]:
    requested = _parse_requested_path(raw)
    workspace_root = _safe_resolve(settings.rooms_dir / room_id / "workspace")
    hub_root = _safe_resolve(settings.hub_dir)
    project_root = _safe_resolve(hub_root.parent)

    if _WINDOWS_DRIVE_RE.match(requested) and Path(requested).is_absolute():
        candidate = Path(requested)
    else:
        candidate = workspace_root / requested

    # Reject symlink / junction on the candidate or any ancestor before resolve().
    cur = candidate
    while True:
        if _is_link_or_junction(cur):
            raise HubError(403, "symlink or junction paths are not allowed")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent

    resolved = _safe_resolve(candidate)

    if _is_same_or_under(resolved, workspace_root):
        root_kind = "workspace"
    elif _is_same_or_under(resolved, hub_root):
        root_kind = "hub"
    elif _is_same_or_under(resolved, project_root):
        root_kind = "project"
    else:
        root_kind = "local"

    rooms_root = _safe_resolve(Path(settings.rooms_dir))
    if _is_same_or_under(resolved, rooms_root) and not _is_same_or_under(resolved, workspace_root):
        raise HubError(403, "path targets another room workspace")

    _check_blacklist(resolved, root_kind, settings, hub_root)
    return resolved, root_kind


def _image_signature_ok(suffix: str, data: bytes) -> bool:
    if suffix == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if suffix == ".gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if suffix == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _read_capped(path: Path, limit: int) -> bytes:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise HubError(404, "file not found") from exc
    if size > limit:
        raise HubError(413, f"file is too large for this preview mode (limit {limit} bytes)")
    try:
        with path.open("rb") as fh:
            data = fh.read(limit + 1)
    except OSError as exc:
        raise HubError(400, "file cannot be read") from exc
    if len(data) > limit:
        raise HubError(413, f"file is too large for this preview mode (limit {limit} bytes)")
    return data


def preview_room_file(
    settings,
    room_id: str,
    raw_path: str,
    mode: str = "text",
) -> dict | RawFilePreview:
    """Resolve and read one whitelisted file for the room's preview modal.

    Raises ``HubError`` with 400/403/404/413/415 per the locked contract.
    """
    normalized_mode = (mode or "").strip().lower() if isinstance(mode, str) else ""
    if normalized_mode not in ("text", "raw"):
        raise HubError(400, "mode must be 'text' or 'raw'")

    resolved, root_kind = _resolve_preview_path(settings, room_id, raw_path)

    if not resolved.exists():
        raise HubError(404, "file not found")
    if resolved.is_dir():
        raise HubError(400, "path is a directory")
    if not resolved.is_file():
        raise HubError(400, "path is not a regular file")

    if normalized_mode == "raw":
        suffix = resolved.suffix.lower()
        media_type = _RAW_IMAGE_TYPES.get(suffix)
        if media_type is None:
            raise HubError(415, "raw mode only supports raster images (.png/.jpg/.jpeg/.webp/.gif)")
        data = _read_capped(resolved, MAX_RAW_BYTES)
        if not _image_signature_ok(suffix, data):
            raise HubError(415, "file content does not match its image extension")
        return RawFilePreview(content=data, media_type=media_type, filename=resolved.name)

    data = _read_capped(resolved, MAX_TEXT_BYTES)
    if b"\x00" in data:
        raise HubError(415, "binary files are not supported in text mode")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HubError(415, "file is not valid UTF-8 text") from exc

    return {
        "path": str(resolved),
        "display_name": resolved.name,
        "root_kind": root_kind,
        "size_bytes": len(data),
        "line_count": len(content.splitlines()),
        "language": _LANGUAGE_BY_SUFFIX.get(resolved.suffix.lower(), ""),
        "truncated": False,
        "content": content,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
