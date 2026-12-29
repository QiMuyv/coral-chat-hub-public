"""Owner-triggered native file/folder picker for the message composer.

The browser cannot obtain real absolute local paths from ``<input type=file>``.
This module opens the Windows native Explorer dialogs via ``tkinter.filedialog``
in a short-lived child process (never touching Tcl/Tk inside uvicorn threads)
and returns normalized absolute paths.

Design notes:
  * Owner-only endpoint (``POST /api/dialogs/pick-paths``); never invoked by
    pytest with a real GUI — tests monkeypatch the subprocess boundary.
  * Child process is launched with ``CREATE_NO_WINDOW`` on Windows.
  * Parent/child JSON is ASCII-only (``ensure_ascii=True``), so Chinese paths
    and titles never depend on the Windows console code page.
  * One dialog at a time via a non-blocking ``threading.Lock`` (409 busy).
  * Timeout (180 s) force-kills the child process tree and returns 504.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from .hub import HubError
from .process_utils import kill_process_tree

PICKER_TIMEOUT_SEC = 180.0
MAX_INITIAL_DIR_CHARS = 4096
VALID_PICKER_MODES = ("files", "folder")

_PICKER_LOCK = threading.Lock()

_PICKER_TITLES = {
    "files": "选择要引用的文件",
    "folder": "选择要引用的文件夹",
}

# Pure-ASCII child script (Unicode titles/initial_dir travel in stdin JSON).
_CHILD_SCRIPT = r"""
import json
import sys


def main():
    payload = json.loads(sys.stdin.buffer.read().decode("ascii") or "{}")
    mode = payload.get("mode")
    initial_dir = payload.get("initial_dir") or None
    title = payload.get("title") or ("Select file" if mode == "files" else "Select folder")
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    try:
        root.update()
    except Exception:
        pass
    paths = []
    try:
        if mode == "files":
            selected = filedialog.askopenfilenames(
                parent=root,
                title=title,
                initialdir=initial_dir,
            )
            paths = [str(item) for item in (selected or ())]
        elif mode == "folder":
            selected = filedialog.askdirectory(
                parent=root,
                title=title,
                initialdir=initial_dir,
                mustexist=True,
            )
            paths = [str(selected)] if selected else []
        else:
            raise ValueError("invalid picker mode")
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    result = {"cancelled": len(paths) == 0, "paths": paths}
    sys.stdout.write(json.dumps(result, ensure_ascii=True))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
"""


def _encode_child_payload(payload: dict[str, Any]) -> bytes:
    """Serialize parent→child JSON as pure ASCII bytes."""
    return json.dumps(payload, ensure_ascii=True).encode("ascii")


def _parse_child_output(stdout_text: str) -> dict[str, Any]:
    """Parse and shape-check child stdout JSON."""
    try:
        data = json.loads(stdout_text)
    except (TypeError, ValueError) as exc:
        raise HubError(503, "PICKER_UNAVAILABLE: picker returned invalid data") from exc
    if not isinstance(data, dict):
        raise HubError(503, "PICKER_UNAVAILABLE: picker returned invalid data")
    cancelled = data.get("cancelled")
    paths = data.get("paths")
    if not isinstance(cancelled, bool) or not isinstance(paths, list):
        raise HubError(503, "PICKER_UNAVAILABLE: picker returned invalid data")
    if any(not isinstance(item, str) for item in paths):
        raise HubError(503, "PICKER_UNAVAILABLE: picker returned invalid data")
    return {"cancelled": cancelled, "paths": list(paths)}


def _validate_initial_dir(value: Any) -> str | None:
    """Validate optional dialog start directory; return resolved path or None."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise HubError(422, "initial_dir must be a string or null")
    if len(value) > MAX_INITIAL_DIR_CHARS:
        raise HubError(422, "initial_dir is too long")
    if "\x00" in value or any(ord(ch) < 32 for ch in value):
        raise HubError(422, "initial_dir contains invalid characters")
    stripped = value.strip()
    if not stripped:
        return None
    if stripped.startswith(("\\\\", "//")):
        raise HubError(422, "initial_dir must be a local directory path")
    if not os.path.isabs(stripped):
        raise HubError(422, "initial_dir must be an absolute path")
    try:
        resolved = Path(stripped).resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise HubError(422, "initial_dir must be an existing directory") from exc
    if not resolved.is_dir():
        raise HubError(422, "initial_dir must be an existing directory")
    return str(resolved)


def _normalize_picked_paths(mode: str, raw_paths: Any) -> list[str]:
    """Validate and normalize absolute paths returned by the picker child."""
    if not isinstance(raw_paths, list) or any(not isinstance(item, str) for item in raw_paths):
        raise HubError(503, "PICKER_UNAVAILABLE: picker returned invalid paths")
    if mode == "folder" and len(raw_paths) > 1:
        raise HubError(503, "PICKER_UNAVAILABLE: folder picker returned multiple paths")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        if not raw or "\x00" in raw or any(ord(ch) < 32 for ch in raw):
            raise HubError(503, "PICKER_UNAVAILABLE: picker returned an invalid path")
        candidate = Path(raw)
        if not candidate.is_absolute():
            raise HubError(503, "PICKER_UNAVAILABLE: picker returned a relative path")
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, ValueError) as exc:
            raise HubError(503, "PICKER_UNAVAILABLE: picker returned a missing path") from exc
        if mode == "files" and not resolved.is_file():
            raise HubError(503, "PICKER_UNAVAILABLE: file picker returned a non-file path")
        if mode == "folder" and not resolved.is_dir():
            raise HubError(503, "PICKER_UNAVAILABLE: folder picker returned a non-directory path")
        text = str(resolved)
        key = os.path.normcase(text)
        if key not in seen:
            seen.add(key)
            normalized.append(text)
    return normalized


async def _run_picker_process(
    payload: dict[str, Any],
    timeout: float = PICKER_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Spawn the tkinter child process and return its raw JSON result."""
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _CHILD_SCRIPT,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **kwargs,
        )
    except (OSError, ValueError) as exc:
        raise HubError(503, "PICKER_UNAVAILABLE: native picker could not start") from exc

    payload_bytes = _encode_child_payload(payload)
    try:
        stdout_b, _stderr_b = await asyncio.wait_for(proc.communicate(payload_bytes), timeout=timeout)
    except asyncio.TimeoutError as exc:
        try:
            pid = getattr(proc, "pid", None)
            if pid:
                kill_process_tree(int(pid))
        finally:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                pass
        raise HubError(504, "PICKER_TIMEOUT: native picker dialog timed out") from exc
    except Exception as exc:
        if getattr(proc, "returncode", None) is None:
            pid = getattr(proc, "pid", None)
            if pid:
                try:
                    kill_process_tree(int(pid))
                except Exception:
                    pass
        if isinstance(exc, HubError):
            raise
        raise HubError(503, "PICKER_UNAVAILABLE: native picker failed") from exc

    if proc.returncode != 0:
        raise HubError(503, "PICKER_UNAVAILABLE: native picker exited with an error")
    try:
        stdout_text = (stdout_b or b"").decode("utf-8", "replace").strip()
    except Exception as exc:
        raise HubError(503, "PICKER_UNAVAILABLE: picker returned invalid data") from exc
    if not stdout_text:
        raise HubError(503, "PICKER_UNAVAILABLE: picker returned no data")
    return _parse_child_output(stdout_text)


async def pick_paths(mode: str, initial_dir: str | None = None) -> dict[str, Any]:
    """Open the native picker dialog and return ``{ok, cancelled, paths}``."""
    if mode not in VALID_PICKER_MODES:
        raise HubError(422, "mode must be 'files' or 'folder'")
    normalized_initial = _validate_initial_dir(initial_dir)
    payload = {
        "mode": mode,
        "initial_dir": normalized_initial,
        "title": _PICKER_TITLES[mode],
    }
    if not _PICKER_LOCK.acquire(blocking=False):
        raise HubError(409, "PICKER_BUSY: another picker dialog is already open")
    try:
        raw = await _run_picker_process(payload, timeout=PICKER_TIMEOUT_SEC)
        if not isinstance(raw, dict):
            raise HubError(503, "PICKER_UNAVAILABLE: picker returned invalid data")
        cancelled = raw.get("cancelled")
        raw_paths = raw.get("paths")
        if not isinstance(cancelled, bool) or not isinstance(raw_paths, list):
            raise HubError(503, "PICKER_UNAVAILABLE: picker returned invalid data")
        if cancelled:
            return {"ok": True, "cancelled": True, "paths": []}
        paths = _normalize_picked_paths(mode, raw_paths)
        if not paths:
            return {"ok": True, "cancelled": True, "paths": []}
        return {"ok": True, "cancelled": False, "paths": paths}
    finally:
        _PICKER_LOCK.release()
