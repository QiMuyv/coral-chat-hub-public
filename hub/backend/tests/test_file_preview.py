"""Tests for read-only room file preview endpoint (B-001, xiaoyu WP)."""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from conftest import create_room, hub_factory  # noqa: F401

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"png-payload"
GIF_BYTES = b"GIF89a" + b"gif-payload"
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"jpeg-payload"
TEXT_LIMIT = 512 * 1024
RAW_LIMIT = 8 * 1024 * 1024

TEXT_KEYS = {
    "path",
    "display_name",
    "root_kind",
    "size_bytes",
    "line_count",
    "language",
    "truncated",
    "content",
    "sha256",
}


def _workspace(settings, room_id: str):
    ws = settings.rooms_dir / room_id / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def _write(root, relative: str, data: str | bytes = "x") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_bytes(data.encode("utf-8"))
    return path


def _file_url(path) -> str:
    return "file:///" + str(path).replace("\\", "/")


def _get(client, headers, room_id: str, path: str, mode: str | None = None, role: str = "owner"):
    params = {"path": path}
    if mode is not None:
        params["mode"] = mode
    return client.get(f"/api/rooms/{room_id}/file", params=params, headers=headers[role])


def _make_dir_link(target, link) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0 and link.exists():
                return True
        except (OSError, subprocess.SubprocessError):
            pass
    return False


def test_text_preview_relative_absolute_file_uri_and_metadata(hub_factory):
    with hub_factory("preview_text") as (client, _tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        ws = _workspace(settings, room_id)
        body = "print('hi')\n# 第二行\n"
        target = _write(ws, "notes/中文 文件.py", body)
        expected_path = str(target.resolve())
        expected_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()

        # 1) relative path (default mode=text omitted)
        resp = _get(client, headers, room_id, "notes/中文 文件.py")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert set(data.keys()) == TEXT_KEYS
        assert data["path"] == expected_path
        assert data["display_name"] == "中文 文件.py"
        assert data["root_kind"] == "workspace"
        assert data["size_bytes"] == len(body.encode("utf-8"))
        assert data["line_count"] == 2
        assert data["language"] == "python"
        assert data["truncated"] is False
        assert data["content"] == body
        assert data["sha256"] == expected_sha

        # 2) absolute Windows path + #L1-L2 fragment
        resp = _get(client, headers, room_id, f"{expected_path}#L1-L2")
        assert resp.status_code == 200, resp.text
        assert resp.json()["path"] == expected_path
        assert resp.json()["content"] == body

        # 3) file:/// URI + single-line anchor, lowercase anchor too
        resp = _get(client, headers, room_id, _file_url(target).replace("\\", "/") + "#L2")
        assert resp.status_code == 200, resp.text
        assert resp.json()["path"] == expected_path
        resp = _get(client, headers, room_id, _file_url(target) + "#l1-l2")
        assert resp.status_code == 200, resp.text
        assert resp.json()["path"] == expected_path

        # 4) UTF-8 BOM is accepted and stripped; sha256 still covers raw bytes
        bom = _write(ws, "bom.txt", b"\xef\xbb\xbfhello\n")
        resp = _get(client, headers, room_id, "bom.txt")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["content"] == "hello\n"
        assert data["sha256"] == hashlib.sha256(bom.read_bytes()).hexdigest()


def test_hub_source_whitelist_and_blocked_subtrees(hub_factory):
    with hub_factory("preview_hub") as (client, _tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        ws = _workspace(settings, room_id)
        hub = settings.hub_dir

        app_src = _write(hub, "frontend/src/App.jsx", "export default 1;\n")
        resp = _get(client, headers, room_id, str(app_src.resolve()))
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["root_kind"] == "hub"
        assert data["language"] == "jsx"
        assert data["content"] == "export default 1;\n"

        # glass-tokens.css must NOT be hit by the tokens.* blacklist.
        css = _write(hub, "frontend/src/glass-tokens.css", ":root{}\n")
        resp = _get(client, headers, room_id, str(css.resolve()))
        assert resp.status_code == 200, resp.text

        blocked = [
            _write(hub, "data/notes.txt", "secret\n"),
            _write(hub, "data/logs/app.log", "log\n"),
            _write(hub, ".env/config.txt", "KEY=x\n"),
            _write(hub, ".venv/Lib/site.py", "x=1\n"),
            _write(hub, "frontend/node_modules/pkg/index.js", "export {};\n"),
            _write(hub, "__pycache__/x.txt", "cache\n"),
            _write(hub, ".pytest_cache/README.md", "cache\n"),
            _write(hub, "tokens.local.json", "{}"),
        ]
        for path in blocked:
            resp = _get(client, headers, room_id, str(path.resolve()))
            assert resp.status_code == 403, f"{path}: {resp.status_code} {resp.text}"

        # Directory request is 400 (absolute hub path; relative paths stay in workspace).
        resp = _get(client, headers, room_id, str((hub / "frontend" / "src").resolve()))
        assert resp.status_code == 400, resp.text
        # Relative hub path resolves inside the room workspace -> 404.
        resp = _get(client, headers, room_id, "frontend/src")
        assert resp.status_code == 404, resp.text
        _ = ws


def test_workspace_sensitive_files_blocked_but_data_dir_allowed(hub_factory):
    with hub_factory("preview_blacklist") as (client, _tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        ws = _workspace(settings, room_id)

        sensitive = [
            ".env",
            ".env.local",
            "tokens.local.json",
            "tokens.json",
            "q1_bridge.local.json",
            "agent_diary.md",
            "sample_diary.md",
            "app.db",
            "app.db-wal",
            "app.db-shm",
            "app.sqlite3",
            "private.key",
            "cert.pem",
            "tls.pfx",
            "my.secret.txt",
            ".git/config",
            "node_modules/a.js",
            "__pycache__/a.pyc",
            ".pytest_cache/x",
            ".coral_cache/x.md",
        ]
        for rel in sensitive:
            _write(ws, rel, "dummy")
            resp = _get(client, headers, room_id, rel)
            assert resp.status_code == 403, f"{rel}: {resp.status_code} {resp.text}"

        # A workspace may legitimately contain its own data/*.csv — must be allowed.
        csv = _write(ws, "data/table.csv", "a,b\n1,2\n")
        resp = _get(client, headers, room_id, "data/table.csv")
        assert resp.status_code == 200, resp.text
        assert resp.json()["content"] == "a,b\n1,2\n"
        assert resp.json()["language"] == "csv"
        _ = csv


def test_path_safety_traversal_unc_ads_and_outside(hub_factory):
    with hub_factory("preview_safety") as (client, _tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        ws = _workspace(settings, room_id)
        _write(ws, "ok.txt", "ok\n")
        (ws / "subdir").mkdir(parents=True, exist_ok=True)
        project_note = _write(settings.hub_dir.parent, "root-note.txt", "project root\n")
        # Root-unrestricted read-only preview (all permission modes).
        resp = _get(client, headers, room_id, str(project_note.resolve()))
        assert resp.status_code == 200, resp.text
        assert resp.json()["root_kind"] == "project"
        # Traversal relative and inside absolute path
        resp = _get(client, headers, room_id, "../outside-secret.txt")
        assert resp.status_code == 403, resp.text
        resp = _get(client, headers, room_id, str(ws / "notes" / ".." / ".." / "x.txt"))
        assert resp.status_code == 403, resp.text
        # file:/// traversal
        resp = _get(client, headers, room_id, _file_url(ws / ".." / "outside.txt"))
        assert resp.status_code == 403, resp.text
        # Another room's workspace must not be readable.
        other_id = create_room(client, headers, title="另一个房间")["room"]["id"]
        other_ws = _workspace(settings, other_id)
        other_file = _write(other_ws, "secret.txt", "other room\n")
        resp = _get(client, headers, room_id, str(other_file.resolve()))
        assert resp.status_code == 403, resp.text

        bad_requests = [
            ("a\x00b", 400),
            (r"\\server\share\file.txt", 403),
            (r"\\?\C:\Windows\win.ini", 403),
            (r"\Windows\win.ini", 403),
            ("http://example.com/x.txt", 400),
            ("javascript:alert(1)", 400),
            ("file:relative/path.txt", 400),
            ("file://server/share/file.txt", 403),
            (str((ws / "ok.txt").resolve()) + ":stream", 403),
            ("../" * 6 + "Windows/win.ini", 403),
            ("bad?name.txt", 400),
            ("ok.txt.", 400),
            ("CON", 400),
            ("nul.txt", 400),
            ("", 400),
            ("notes/nope.txt", 404),
            ("subdir", 400),
        ]
        for raw_path, expected in bad_requests:
            resp = _get(client, headers, room_id, raw_path)
            assert resp.status_code == expected, f"{raw_path!r}: {resp.status_code} {resp.text}"

        resp = _get(client, headers, room_id, "ok.txt", mode="xml")
        assert resp.status_code == 400, resp.text


def test_project_root_files_preview_and_blocklists(hub_factory):
    with hub_factory("preview_project_docs") as (client, _tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        project_root = settings.hub_dir.parent

        allowed = [
            _write(project_root, "README.md", "# Root readme\n"),
            _write(project_root, "CHANGELOG.en.md", "# Changes\n"),
            _write(project_root, "LICENSE", "MIT License\n"),
            _write(project_root, "docs/NOTES.md", "# Notes\n"),
            _write(project_root, "docs/nested/deep.md", "# Nested\n"),
            _write(project_root, "outside-secret.txt", "not a real secret\n"),
        ]
        for path in allowed:
            resp = _get(client, headers, room_id, str(path.resolve()))
            assert resp.status_code == 200, f"{path}: {resp.status_code} {resp.text}"
            assert resp.json()["root_kind"] == "project"

        blocked = [
            _write(project_root, "inbox/letter.md", "nope\n"),
            _write(project_root, "backups/copy.md", "nope\n"),
            _write(project_root, ".env", "SECRET=1\n"),
            _write(project_root, "tokens.local.json", "{}"),
            _write(project_root, "agent_diary.md", "private\n"),
            _write(project_root, ".git/config", "[core]\n"),
        ]
        for path in blocked:
            resp = _get(client, headers, room_id, str(path.resolve()))
            assert resp.status_code == 403, f"{path}: {resp.status_code} {resp.text}"


def test_all_permission_modes_preview_any_local_file_but_keep_blacklist(hub_factory):
    with hub_factory("preview_all_modes") as (client, _tokens, headers, settings):
        modes = [
            ("read_only", {}),
            ("workspace_rw", {"permission_mode": "workspace_rw"}),
            ("full_rw", {"permission_mode": "full_rw", "confirm_full_rw": True}),
        ]
        created_ids = []
        for index, (mode, overrides) in enumerate(modes):
            room_id = create_room(
                client,
                headers,
                title=f"预览模式-{mode}",
                **overrides,
            )["room"]["id"]
            created_ids.append(room_id)

            root_txt = _write(settings.hub_dir.parent, f"external-note-{index}.txt", "project root\n")
            resp = _get(client, headers, room_id, str(root_txt.resolve()))
            assert resp.status_code == 200, f"{mode}: {resp.text}"
            assert resp.json()["root_kind"] == "project"

            with tempfile.TemporaryDirectory() as td:
                external = Path(td)
                note = _write(external, "sub/notes.md", "# notes\n")
                image = _write(external, "pic.png", PNG_BYTES)
                resp = _get(client, headers, room_id, str(note.resolve()))
                assert resp.status_code == 200, f"{mode}: {resp.text}"
                assert resp.json()["root_kind"] == "local"
                assert resp.json()["content"] == "# notes\n"
                resp = _get(client, headers, room_id, _file_url(note.resolve()))
                assert resp.status_code == 200, f"{mode}: {resp.text}"
                assert resp.json()["root_kind"] == "local"
                resp = _get(client, headers, room_id, str(image.resolve()), mode="raw")
                assert resp.status_code == 200, f"{mode}: {resp.text}"
                assert resp.headers["content-type"].startswith("image/png")
                for rel in (".env", "tokens.local.json", "agent_diary.md", ".git/config"):
                    blocked = _write(external, rel, "secret\n")
                    resp = _get(client, headers, room_id, str(blocked.resolve()))
                    assert resp.status_code == 403, f"{mode}/{rel}: {resp.status_code} {resp.text}"

            other_id = create_room(client, headers, title=f"另一个房间-{index}")["room"]["id"]
            other_ws = _workspace(settings, other_id)
            other_file = _write(other_ws, "secret.txt", "other room\n")
            resp = _get(client, headers, room_id, str(other_file.resolve()))
            assert resp.status_code == 403, f"{mode}: {resp.text}"

            task_summary = _write(settings.tasks_dir, f"{room_id}_summary.md", "summary\n")
            resp = _get(client, headers, room_id, str(task_summary.resolve()))
            assert resp.status_code == 403, f"{mode}: {resp.text}"


def test_auth_and_room_not_found(hub_factory):
    with hub_factory("preview_auth") as (client, tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        _workspace(settings, room_id)
        _write(settings.rooms_dir / room_id / "workspace", "ok.txt", "ok\n")

        # Missing / invalid bearer token
        resp = client.get(f"/api/rooms/{room_id}/file", params={"path": "ok.txt"})
        assert resp.status_code == 401, resp.text
        resp = client.get(
            f"/api/rooms/{room_id}/file",
            params={"path": "ok.txt"},
            headers={"Authorization": "Bearer not-a-token"},
        )
        assert resp.status_code == 401, resp.text
        # Query token is never accepted.
        resp = client.get(
            f"/api/rooms/{room_id}/file",
            params={"path": "ok.txt", "token": tokens["owner"]},
        )
        assert resp.status_code == 401, resp.text

        # Any valid role token works; missing room is 404.
        for role in ("owner", "xiaoqi", "xiaoyu"):
            resp = _get(client, headers, room_id, "ok.txt", role=role)
            assert resp.status_code == 200, f"{role}: {resp.text}"
        resp = _get(client, headers, "R-19700101-99", "ok.txt")
        assert resp.status_code == 404, resp.text


def test_text_size_binary_and_utf8_guards(hub_factory):
    with hub_factory("preview_text_guards") as (client, _tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        ws = _workspace(settings, room_id)

        _write(ws, "exact.txt", b"a" * TEXT_LIMIT)
        resp = _get(client, headers, room_id, "exact.txt")
        assert resp.status_code == 200, resp.text
        assert resp.json()["size_bytes"] == TEXT_LIMIT

        _write(ws, "too_big.txt", b"a" * (TEXT_LIMIT + 1))
        resp = _get(client, headers, room_id, "too_big.txt")
        assert resp.status_code == 413, resp.text

        _write(ws, "binary.dat", b"abc\x00def")
        resp = _get(client, headers, room_id, "binary.dat")
        assert resp.status_code == 415, resp.text

        _write(ws, "invalid.txt", b"\xff\xfe")
        resp = _get(client, headers, room_id, "invalid.txt")
        assert resp.status_code == 415, resp.text

        _write(ws, "empty.txt", b"")
        resp = _get(client, headers, room_id, "empty.txt")
        assert resp.status_code == 200, resp.text
        assert resp.json()["content"] == ""
        assert resp.json()["line_count"] == 0


def test_raw_image_mode_and_guards(hub_factory):
    with hub_factory("preview_raw") as (client, _tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        ws = _workspace(settings, room_id)

        png = _write(ws, "assets/pic.png", PNG_BYTES)
        resp = _get(client, headers, room_id, "assets/pic.png", mode="raw")
        assert resp.status_code == 200, resp.text
        assert resp.content == PNG_BYTES
        assert resp.headers["content-type"].startswith("image/png")
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["cache-control"] == "no-store"

        _write(ws, "assets/photo.jpg", JPEG_BYTES)
        resp = _get(client, headers, room_id, "assets/photo.jpg", mode="raw")
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("image/jpeg")

        _write(ws, "assets/anim.gif", GIF_BYTES)
        resp = _get(client, headers, room_id, "assets/anim.gif", mode="raw")
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("image/gif")

        # Fake content / non-raster / SVG are rejected in raw mode.
        _write(ws, "assets/fake.png", b"not really a png")
        resp = _get(client, headers, room_id, "assets/fake.png", mode="raw")
        assert resp.status_code == 415, resp.text

        _write(ws, "assets/vector.svg", "<svg onload=alert(1)></svg>")
        resp = _get(client, headers, room_id, "assets/vector.svg", mode="raw")
        assert resp.status_code == 415, resp.text
        # Text mode still returns SVG source as safe JSON text.
        resp = _get(client, headers, room_id, "assets/vector.svg", mode="text")
        assert resp.status_code == 200, resp.text
        assert "<svg" in resp.json()["content"]

        _write(ws, "assets/note.txt", "hello")
        resp = _get(client, headers, room_id, "assets/note.txt", mode="raw")
        assert resp.status_code == 415, resp.text

        _write(ws, "assets/big.png", PNG_BYTES + b"\x00" * RAW_LIMIT)
        resp = _get(client, headers, room_id, "assets/big.png", mode="raw")
        assert resp.status_code == 413, resp.text

        # raw mode must not bypass path safety.
        resp = _get(client, headers, room_id, "../outside.png", mode="raw")
        assert resp.status_code == 403, resp.text
        _ = png


def test_symlink_or_junction_escape_blocked(hub_factory):
    with hub_factory("preview_links") as (client, _tokens, headers, settings):
        room_id = create_room(client, headers)["room"]["id"]
        ws = _workspace(settings, room_id)
        outside_dir = settings.hub_dir.parent / "outside-link-target"
        outside_dir.mkdir(parents=True, exist_ok=True)
        (outside_dir / "leak.txt").write_text("leak\n", encoding="utf-8")

        link = ws / "linked"
        if not _make_dir_link(outside_dir, link):
            pytest.skip("symlink/junction creation not permitted in this environment")

        resp = _get(client, headers, room_id, "linked/leak.txt")
        assert resp.status_code == 403, resp.text
        resp = _get(client, headers, room_id, str(link / "leak.txt"))
        assert resp.status_code == 403, resp.text
        # The real target path is an ordinary project file under the relaxed
        # read-only policy; only the symlink/junction path itself is rejected.
        resp = _get(client, headers, room_id, str((outside_dir / "leak.txt").resolve()))
        assert resp.status_code == 200, resp.text
        assert resp.json()["root_kind"] == "project"
