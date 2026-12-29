"""T-20261226-10 Stage B: derived room context cache engine tests."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

from backend import context_cache as context_cache_mod
from backend.context_cache import ContextCache, DEFAULT_CHUNK_SIZE, SCHEMA_VERSION, sync_room_cache


def make_messages(n: int, *, room_id: str = "R-20261226-10") -> list[dict]:
    msgs = []
    for seq in range(1, n + 1):
        sender = "owner" if seq in (1, 4) else ("xiaoyu" if seq % 2 else "xiaoqi")
        kind = "owner_cmd" if seq == 1 else ("report" if seq == 60 else "chat")
        content = f"消息正文-{seq}"
        if seq == 3:
            content = "第一行多行内容\n第二行包含 | 竖线\n第三行【多行暗号】"
        if seq == 52:
            content = "CRLF 第一行\r\nCRLF 第二行\r\n"
        msgs.append({
            "seq": seq,
            "msg_id": f"mid{seq:04d}",
            "sender": sender,
            "kind": kind,
            "stage": 1 if seq <= 50 else 2,
            "content": content,
            "refs": ["path/a.py", "docs/b.md"] if seq == 3 else (["only/ref.txt"] if seq == 52 else []),
            "created_at": "2026-12-26T20:00:00+08:00",
        })
    return msgs


def _index_pointer(index_text: str, seq: int) -> tuple[str, int, int]:
    for line in index_text.splitlines():
        m = re.match(r"^\|\s*(\d+)\s*\|", line)
        if m and int(m.group(1)) == seq:
            r = re.search(r"(chunks/seq_\d+_\d+\.md)#L(\d+)-L(\d+)", line)
            assert r, line
            return r.group(1), int(r.group(2)), int(r.group(3))
    raise AssertionError(f"seq {seq} missing from index")


def test_cache_chunks_index_meta_and_exact_line_pointers(tmp_path: Path) -> None:
    root = tmp_path / "context_cache"
    msgs = make_messages(68)
    res = sync_room_cache(root, "R-20261226-10", msgs)
    assert res.ok and res.rebuilt
    room_dir = root / "R-20261226-10"
    assert room_dir == res.cache_dir and res.index_path == room_dir / "index.md"
    chunks_dir = room_dir / "chunks"
    assert sorted(p.name for p in chunks_dir.iterdir()) == ["seq_0001_0050.md", "seq_0051_0068.md"]
    meta = json.loads((room_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["schema_version"] == SCHEMA_VERSION
    assert meta["room_id"] == "R-20261226-10"
    assert meta["chunk_size"] == DEFAULT_CHUNK_SIZE
    assert meta["latest_seq"] == 68 and meta["message_count"] == 68
    assert meta["index_sha256"] == __import__("hashlib").sha256((room_dir / "index.md").read_bytes()).hexdigest()
    assert set(meta["chunks"]) == {"seq_0001_0050.md", "seq_0051_0068.md"}
    c1, c2 = meta["chunks"]["seq_0001_0050.md"], meta["chunks"]["seq_0051_0068.md"]
    assert c1["start_seq"] == 1 and c1["end_seq"] == 50 and c1["sealed"] is True
    assert c2["start_seq"] == 51 and c2["end_seq"] == 68 and c2["sealed"] is False
    for filename, info in meta["chunks"].items():
        data = (chunks_dir / filename).read_bytes()
        assert info["sha256"] == __import__("hashlib").sha256(data).hexdigest()
        assert info["line_count"] == len(data.decode("utf-8").splitlines())
    index_text = (room_dir / "index.md").read_text(encoding="utf-8")
    assert f"Cache Dir: {room_dir.resolve()}" in index_text
    assert "| 68 |" in index_text and "| 1 |" in index_text
    assert "chunks/seq_0001_0050.md#L" in index_text and "chunks/seq_0051_0068.md#L" in index_text
    assert "【多行暗号】" in index_text and re.search(r"第一行多行内容 第二行包含", index_text)
    # Every index pointer resolves to the exact header/content lines (1-based inclusive, LF).
    for seq in (1, 3, 4, 49, 50, 51, 52, 60, 68):
        rel, start, end = _index_pointer(index_text, seq)
        lines = (room_dir / rel).read_text(encoding="utf-8").splitlines()
        assert lines[start - 1].startswith(f"### [seq={seq} |")
        block = "\n".join(lines[start - 1:end])
        expected_content = msgs[seq - 1]["content"].replace("\r\n", "\n").replace("\r", "\n")
        assert expected_content in block
        assert "---" not in lines[start - 1:end]  # separator excluded
    # Stage A oversized-pointer resolver can parse our index.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from xiaoqi_adapter.antigravity_q1 import _lookup_index_pointers_for_seqs
    pointers = _lookup_index_pointers_for_seqs(room_dir / "index.md", {3, 52})
    assert set(pointers) == {3, 52}
    assert pointers[3].endswith("#L" + str(_index_pointer(index_text, 3)[1]) + "-L" + str(_index_pointer(index_text, 3)[2]))


def test_cache_sealed_boundary_and_incremental_append(tmp_path: Path) -> None:
    root = tmp_path / "context_cache"
    cache = ContextCache(root)
    msgs = make_messages(50)
    r50 = cache.sync("R-20261226-10", msgs)
    assert r50.ok
    room_dir = root / "R-20261226-10"
    meta50 = json.loads((room_dir / "meta.json").read_text(encoding="utf-8"))
    assert list(meta50["chunks"]) == ["seq_0001_0050.md"]
    assert meta50["chunks"]["seq_0001_0050.md"]["sealed"] is False
    chunk1 = room_dir / "chunks" / "seq_0001_0050.md"
    bytes50 = chunk1.read_bytes()
    mtime50 = chunk1.stat().st_mtime_ns
    index50 = (room_dir / "index.md").read_bytes()
    time.sleep(0.02)
    msgs.append(make_messages(51)[-1])
    r51 = cache.sync("R-20261226-10", msgs)
    assert r51.ok and not r51.rebuilt
    meta51 = json.loads((room_dir / "meta.json").read_text(encoding="utf-8"))
    assert sorted(meta51["chunks"]) == ["seq_0001_0050.md", "seq_0051_0051.md"]
    assert meta51["chunks"]["seq_0001_0050.md"]["sealed"] is True
    assert meta51["chunks"]["seq_0051_0051.md"]["sealed"] is False
    assert chunk1.read_bytes() == bytes50 and chunk1.stat().st_mtime_ns == mtime50  # sealed content untouched
    assert (room_dir / "index.md").read_bytes() != index50

    # Add 69..72: only active tail chunk is rewritten; sealed chunk1 still untouched.
    msgs.extend(make_messages(72)[51:])
    time.sleep(0.02)
    r72 = cache.sync("R-20261226-10", msgs)
    assert r72.ok and not r72.rebuilt
    assert sorted(p.name for p in (room_dir / "chunks").iterdir()) == ["seq_0001_0050.md", "seq_0051_0072.md"]
    assert chunk1.read_bytes() == bytes50 and chunk1.stat().st_mtime_ns == mtime50
    meta72 = json.loads((room_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta72["latest_seq"] == 72 and meta72["message_count"] == 72
    assert meta72["chunks"]["seq_0051_0072.md"]["sealed"] is False
    index72 = (room_dir / "index.md").read_text(encoding="utf-8")
    rel, start, end = _index_pointer(index72, 72)
    lines = (room_dir / rel).read_text(encoding="utf-8").splitlines()
    assert lines[start - 1].startswith("### [seq=72 |") and "消息正文-72" in "\n".join(lines[start - 1:end])
    # Append through seq=101 seals chunk2 and starts chunk3.
    msgs.extend(make_messages(101)[72:])
    r101 = cache.sync("R-20261226-10", msgs)
    assert r101.ok and not r101.rebuilt
    meta101 = json.loads((room_dir / "meta.json").read_text(encoding="utf-8"))
    assert sorted(meta101["chunks"]) == ["seq_0001_0050.md", "seq_0051_0100.md", "seq_0101_0101.md"]
    assert meta101["chunks"]["seq_0001_0050.md"]["sealed"] is True
    assert meta101["chunks"]["seq_0051_0100.md"]["sealed"] is True
    assert meta101["chunks"]["seq_0101_0101.md"]["sealed"] is False
    assert sorted(p.name for p in (room_dir / "chunks").iterdir()) == ["seq_0001_0050.md", "seq_0051_0100.md", "seq_0101_0101.md"]


def test_cache_noop_does_not_rewrite_files(tmp_path: Path) -> None:
    root = tmp_path / "context_cache"
    cache = ContextCache(root)
    msgs = make_messages(68)
    assert cache.sync("R-20261226-10", msgs).ok
    room_dir = root / "R-20261226-10"
    paths = [room_dir / "meta.json", room_dir / "index.md", room_dir / "chunks" / "seq_0001_0050.md", room_dir / "chunks" / "seq_0051_0068.md"]
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in paths}
    time.sleep(0.03)
    res = cache.sync("R-20261226-10", msgs)
    assert res.ok and not res.rebuilt
    for p in paths:
        assert p.stat().st_mtime_ns == before[p][0] and p.read_bytes() == before[p][1]


@pytest.mark.parametrize("damage", ["delete_meta", "corrupt_meta", "corrupt_index", "truncate_chunk", "delete_chunk", "garble_chunk"])
def test_cache_detects_corruption_and_rebuilds_losslessly(tmp_path: Path, damage: str) -> None:
    root = tmp_path / "context_cache"
    cache = ContextCache(root)
    msgs = make_messages(68)
    assert cache.sync("R-20261226-10", msgs).ok
    room_dir = root / "R-20261226-10"
    meta_path = room_dir / "meta.json"
    index_path = room_dir / "index.md"
    c1 = room_dir / "chunks" / "seq_0001_0050.md"
    c2 = room_dir / "chunks" / "seq_0051_0068.md"
    c1_before = c1.read_bytes()
    if damage == "delete_meta":
        meta_path.unlink()
    elif damage == "corrupt_meta":
        meta_path.write_text("{not json", encoding="utf-8")
    elif damage == "corrupt_index":
        index_path.write_text(index_path.read_text(encoding="utf-8") + "TAMPERED\n", encoding="utf-8")
    elif damage == "truncate_chunk":
        c2.write_bytes(c2.read_bytes()[:40])
    elif damage == "delete_chunk":
        c2.unlink()
    elif damage == "garble_chunk":
        c2.write_bytes(c2.read_bytes().replace("消息正文-68".encode("utf-8"), "篡改内容-68".encode("utf-8")))
    res = cache.sync("R-20261226-10", msgs)
    assert res.ok and res.rebuilt is True
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["latest_seq"] == 68 and meta["message_count"] == 68
    assert c1.read_bytes() == c1_before  # identical bytes skip rewrite even on full rebuild
    text = c2.read_text(encoding="utf-8")
    assert "消息正文-68" in text and "篡改内容-68" not in text
    index_text = index_path.read_text(encoding="utf-8")
    for seq in (1, 3, 52, 68):
        rel, start, end = _index_pointer(index_text, seq)
        lines = (room_dir / rel).read_text(encoding="utf-8").splitlines()
        assert lines[start - 1].startswith(f"### [seq={seq} |")


def test_cache_mirror_and_safe_cleanup(tmp_path: Path) -> None:
    root = tmp_path / "context_cache"
    mirror = tmp_path / "workspace" / ".coral_cache"
    msgs = make_messages(55)
    res = sync_room_cache(root, "R-20261226-10", msgs, mirror_dir=mirror)
    assert res.ok and res.mirror_ok is True
    assert res.mirror_index_path == (mirror / "index.md").resolve()
    assert res.index_path != res.mirror_index_path
    mirror_index = (mirror / "index.md").read_text(encoding="utf-8")
    source_index = (root / "R-20261226-10" / "index.md").read_text(encoding="utf-8")
    assert f"Cache Dir: {mirror.resolve()}" in mirror_index and f"Cache Dir: {(root / 'R-20261226-10').resolve()}" in source_index
    assert sorted(p.name for p in (mirror / "chunks").iterdir()) == ["seq_0001_0050.md", "seq_0051_0055.md"]
    rel, start, end = _index_pointer(mirror_index, 55)
    assert (mirror / rel).is_file()
    cache = ContextCache(root)
    assert cache.delete("R-20261226-10", mirror_dir=mirror) is True
    assert not (root / "R-20261226-10").exists() and not mirror.exists()
    assert cache.delete("R-20261226-10", mirror_dir=mirror) is True  # idempotent missing targets


def test_cache_invalid_room_and_unsafe_targets_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "context_cache"
    msgs = make_messages(3)
    for bad in ("../escape", "R-20261226-10/../../x", "not-a-room", ""):
        res = sync_room_cache(root, bad, msgs)
        assert res.ok is False and not res.index_path
    # A cache room path occupied by a regular file fails closed, not overwritten.
    root.mkdir(parents=True)
    (root / "R-20261226-10").write_text("blocker", encoding="utf-8")
    res = sync_room_cache(root, "R-20261226-10", msgs)
    assert res.ok is False and (root / "R-20261226-10").read_text(encoding="utf-8") == "blocker"
    # Cache root itself is a file -> fail-open result.
    bad_root = tmp_path / "root_file"
    bad_root.write_text("x", encoding="utf-8")
    assert sync_room_cache(bad_root, "R-20261226-10", msgs).ok is False
    # Deleting invalid room ids / outside targets does nothing dangerous.
    safe_root = tmp_path / "safe_root"
    cache = ContextCache(safe_root)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    assert cache.delete("../outside_dir") is False
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
    safe_root.mkdir(parents=True, exist_ok=True)
    link = safe_root / "R-20261226-10"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlink creation not permitted on this Windows host")
    assert link.is_symlink()
    res2 = cache.sync("R-20261226-10", msgs)
    assert res2.ok is False
    assert cache.delete("R-20261226-10") is False
    assert (outside / "keep.txt").exists()


def test_cache_multiline_empty_and_crlf_line_contract(tmp_path: Path) -> None:
    root = tmp_path / "context_cache"
    cache = ContextCache(root, chunk_size=2)
    msgs = make_messages(4)
    msgs[1]["content"] = "line-a\r\nline-b\rline-c"  # seq=2 mixed CRLF/CR normalized to LF
    msgs[2]["content"] = ""  # seq=3 empty content still indexed with a valid range
    msgs[3]["content"] = "末行\n\n尾空行\n"
    res = cache.sync("R-20261226-10", msgs)
    assert res.ok and res.rebuilt
    room_dir = root / "R-20261226-10"
    index_text = (room_dir / "index.md").read_text(encoding="utf-8")
    for seq in (1, 2, 3, 4):
        rel, start, end = _index_pointer(index_text, seq)
        lines = (room_dir / rel).read_text(encoding="utf-8").splitlines()
        assert lines[start - 1].startswith(f"### [seq={seq} |")
        assert "---" not in lines[start - 1:end]
    rel2, s2, e2 = _index_pointer(index_text, 2)
    lines2 = (room_dir / rel2).read_text(encoding="utf-8").splitlines()
    block2 = "\n".join(lines2[s2 - 1:e2])
    assert "line-a\nline-b\nline-c" in block2 and "\r" not in block2
    rel3, s3, e3 = _index_pointer(index_text, 3)
    lines3 = (room_dir / rel3).read_text(encoding="utf-8").splitlines()
    assert lines3[s3 - 1].startswith("### [seq=3 |") and "---" not in lines3[s3 - 1:e3]
    rel4, s4, e4 = _index_pointer(index_text, 4)
    lines4 = (room_dir / rel4).read_text(encoding="utf-8").splitlines()
    block4 = "\n".join(lines4[s4 - 1:e4])
    assert "末行\n\n尾空行" in block4 and "---" not in lines4[s4 - 1:e4]


def test_cache_content_with_markdown_rules_and_fake_headers_keeps_ranges_exact(tmp_path: Path) -> None:
    root = tmp_path / "context_cache"
    cache = ContextCache(root)
    msgs = make_messages(100)  # spans two chunks and exercises non-last-block separator search
    msgs[0]["content"] = "开头\n\n---\n\n分隔符之后的内容仍然属于 seq=1"
    msgs[1]["content"] = "伪头部测试\n### [seq=3 | fake] \n---\n真正结尾"
    msgs[50]["content"] = "第二片开头\n---\n继续"
    msgs[99]["content"] = "末片结尾\n\n---"
    res = cache.sync("R-20261226-10", msgs)
    assert res.ok and res.rebuilt
    room_dir = root / "R-20261226-10"
    index_text = (room_dir / "index.md").read_text(encoding="utf-8")
    for seq in (1, 2, 3, 50, 51, 100):
        rel, start, end = _index_pointer(index_text, seq)
        lines = (room_dir / rel).read_text(encoding="utf-8").splitlines()
        assert lines[start - 1].startswith(f"### [seq={seq} |")
        expected = msgs[seq - 1]["content"].replace("\r\n", "\n").replace("\r", "\n")
        assert expected in "\n".join(lines[start - 1:end])
    # No-op validation must also parse these tricky contents without rebuilding.
    assert cache.sync("R-20261226-10", msgs).rebuilt is False


def test_cache_rejects_junction_room_dir_and_never_deletes_outside(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows junction-specific safety test")
    import _winapi

    root = tmp_path / "context_cache"
    root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    link = root / "R-20261226-10"
    _winapi.CreateJunction(str(outside), str(link))
    try:
        assert link.is_junction()
        res = sync_room_cache(root, "R-20261226-10", make_messages(3))
        assert res.ok is False
        cache = ContextCache(root)
        assert cache.delete("R-20261226-10") is False
        assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
        assert not (outside / "chunks").exists() and not (outside / "index.md").exists()
    finally:
        if link.is_junction():
            os.rmdir(link)


def test_atomic_write_cleanup_preserves_original_error_on_guard_systemexit(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "out.txt"

    def fail_replace(src, dst):
        raise OSError("simulated replace failure")

    def guard_like_unlink(self, *args, **kwargs):
        if self.name.startswith(f".{target.name}."):
            raise SystemExit(1)
        raise AssertionError(f"unexpected unlink: {self}")

    monkeypatch.setattr(context_cache_mod.os, "replace", fail_replace)
    monkeypatch.setattr(Path, "unlink", guard_like_unlink)
    with pytest.raises(OSError, match="simulated replace failure"):
        context_cache_mod._atomic_write_bytes(target, b"payload")
    assert not target.exists()
    assert list(tmp_path.glob(f".{target.name}.*"))


def test_full_sync_stale_chunk_unlink_is_fail_open_on_guard_systemexit(tmp_path: Path, monkeypatch) -> None:
    cache = ContextCache(tmp_path / "cache")
    room_id = "R-20261226-10"
    chunks_dir = tmp_path / "cache" / room_id / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    stale = chunks_dir / "seq_9999_9999.md"
    stale.write_text("stale chunk", encoding="utf-8")

    original_unlink = Path.unlink

    def guard_like_unlink(self, *args, **kwargs):
        if self.name == stale.name:
            raise SystemExit(1)
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", guard_like_unlink)
    res = cache.sync(room_id, make_messages(2))
    assert res.ok and res.rebuilt
    assert (chunks_dir / "seq_0001_0002.md").is_file()
    assert stale.is_file()


def test_incremental_sync_stale_chunk_unlink_is_fail_open_on_guard_systemexit(tmp_path: Path, monkeypatch) -> None:
    cache = ContextCache(tmp_path / "cache")
    room_id = "R-20261226-10"
    first = cache.sync(room_id, make_messages(2))
    assert first.ok
    chunks_dir = tmp_path / "cache" / room_id / "chunks"
    stale = chunks_dir / "seq_0001_0002.md"
    assert stale.is_file()

    original_unlink = Path.unlink

    def guard_like_unlink(self, *args, **kwargs):
        if self.name == stale.name:
            raise SystemExit(1)
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", guard_like_unlink)
    res = cache.sync(room_id, make_messages(3))
    assert res.ok and res.rebuilt is False
    assert (chunks_dir / "seq_0001_0003.md").is_file()
    assert stale.is_file()
    assert "| 3 |" in (tmp_path / "cache" / room_id / "index.md").read_text(encoding="utf-8")


def test_cache_delete_rmtree_is_fail_open_on_guard_systemexit(tmp_path: Path, monkeypatch) -> None:
    cache = ContextCache(tmp_path / "cache")
    room_id = "R-20261226-10"
    assert cache.sync(room_id, make_messages(2)).ok
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    calls: list[str] = []

    def guard_like_rmtree(path, *args, **kwargs):
        calls.append(str(path))
        raise SystemExit(1)

    monkeypatch.setattr(context_cache_mod.shutil, "rmtree", guard_like_rmtree)
    assert cache.delete(room_id, mirror_dir=mirror) is False
    assert len(calls) == 2
