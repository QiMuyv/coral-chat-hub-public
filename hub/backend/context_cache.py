"""Read-only derived room context cache (SQLite remains the sole source of truth).

Layout for a room cache directory:
  meta.json                    schema/room/chunk metadata + index_sha256 + per-chunk sha256/line_count
  index.md                     compact one-line-per-message index with exact chunk line ranges
  chunks/seq_0001_0050.md      full public message text (LF normalized), deterministic block format

Every operation is fail-open at the Hub boundary: callers receive a CacheSyncResult
with ok=False instead of having chat blocked by a filesystem error.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .util import now_iso

SCHEMA_VERSION = 1
DEFAULT_CHUNK_SIZE = 50
ROOM_ID_RE = re.compile(r"^R-\d{8}-\d+$")
CHUNK_FILE_RE = re.compile(r"^seq_(\d{4,})_(\d{4,})\.md$")
_HEADER_RE = re.compile(
    r"^### \[seq=(\d+) \| id=([^\]]*?) \| stage=(\d+) \| sender=([^|]+?) \| kind=([^|]+?) \| created_at=([^\]]*?)\]$"
)


class ContextCacheError(Exception):
    """Internal cache error; message is safe to log (never contains secrets)."""


@dataclass
class CacheSyncResult:
    ok: bool
    room_id: str
    cache_dir: Path | None = None
    index_path: Path | None = None
    latest_seq: int = 0
    message_count: int = 0
    rebuilt: bool = False
    error: str = ""
    mirror_index_path: Path | None = None
    mirror_ok: bool = False


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    if _is_link_or_junction(path):
        raise ContextCacheError("refusing to write through symlink/junction cache file")
    parent = path.parent
    if not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except (OSError, SystemExit):
            pass
        raise


def _write_if_changed(path: Path, data: bytes) -> None:
    if not _is_link_or_junction(path) and path.is_file():
        try:
            if path.read_bytes() == data:
                return
        except OSError:
            pass
    _atomic_write_bytes(path, data)


def _normalize_content(value: Any) -> str:
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n")


def _one_line(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _index_cell(value: Any) -> str:
    return _one_line(value).replace("|", "\\|")


def _preview(content: str, limit: int = 80) -> str:
    text = _one_line(content)
    if len(text) > limit:
        text = text[: max(0, limit - 1)] + "…"
    return text.replace("|", "\\|")


def _chunk_filename(start_seq: int, end_seq: int) -> str:
    return f"seq_{start_seq:04d}_{end_seq:04d}.md"


def _message_refs(msg: Mapping[str, Any]) -> list[str]:
    refs = msg.get("refs") or []
    if isinstance(refs, list):
        return [_one_line(r) for r in refs if isinstance(r, str) and _one_line(r)]
    return []


def _render_message_block(msg: Mapping[str, Any]) -> list[str]:
    seq = int(msg["seq"])
    msg_id = _one_line(msg.get("msg_id") if msg.get("msg_id") is not None else "")
    stage = int(msg.get("stage") or 1)
    sender = _one_line(msg.get("sender") or "")
    kind = _one_line(msg.get("kind") or "")
    created_at = _one_line(msg.get("created_at") or "")
    content = _normalize_content(msg.get("content"))
    header = f"### [seq={seq} | id={msg_id} | stage={stage} | sender={sender} | kind={kind} | created_at={created_at}]"
    lines = [header]
    refs = _message_refs(msg)
    if refs:
        lines.append("refs: " + ", ".join(refs))
    lines.append("")
    lines.extend(content.split("\n"))
    # Blank line + separator (separator and preceding blank are not part of the range).
    lines.extend(["", "---"])
    return lines


def _build_chunk_lines(messages: Sequence[Mapping[str, Any]]) -> list[str]:
    all_lines: list[str] = []
    for i, msg in enumerate(messages):
        if i:
            all_lines.append("")
        all_lines.extend(_render_message_block(msg))
    return all_lines


def _chunk_text_from_lines(lines: Sequence[str]) -> str:
    return "\n".join(lines) + ("\n" if lines else "")


def _parse_chunk_ranges(filename: str, text: str, expected_plan: Sequence[tuple[int, int]]) -> list[tuple[int, int, int]]:
    """Parse deterministic blocks into (seq, Lstart, Lend), 1-based inclusive.

    Lstart = header line; Lend = last content line of that message (separator excluded).
    """
    lines = text.splitlines()
    ranges: list[tuple[int, int, int]] = []
    i = 0
    total = len(expected_plan)
    for plan_idx, (expected_seq, _expected_stage) in enumerate(expected_plan):
        while i < len(lines) and not lines[i]:
            i += 1
        if i >= len(lines):
            raise ContextCacheError(f"missing block for seq {expected_seq} in {filename}")
        m = _HEADER_RE.match(lines[i])
        if not m:
            raise ContextCacheError(f"corrupt chunk header in {filename} at line {i + 1}")
        seq = int(m.group(1))
        if seq != expected_seq:
            raise ContextCacheError(f"chunk seq mismatch in {filename}: got {seq}, expected {expected_seq}")
        header_idx = i
        is_last = plan_idx == total - 1
        if is_last:
            j = len(lines) - 1
            if j <= header_idx or lines[j] != "---":
                raise ContextCacheError(f"missing final block separator in {filename}")
        else:
            next_seq = expected_plan[plan_idx + 1][0]
            j = -1
            for k in range(header_idx + 4, len(lines) - 2):
                if lines[k] != "---" or lines[k + 1] != "":
                    continue
                nm = _HEADER_RE.match(lines[k + 2])
                if nm and int(nm.group(1)) == next_seq:
                    j = k
                    break
            if j < 0:
                raise ContextCacheError(f"missing block separator in {filename}")
        if lines[j - 1] != "":
            raise ContextCacheError(f"corrupt block separator in {filename}")
        end_line = j - 1  # 1-based line number of last content line (0-based index j-2)
        if end_line <= header_idx + 1:
            raise ContextCacheError(f"corrupt block range in {filename}")
        ranges.append((seq, header_idx + 1, end_line))
        i = j + 1
    if i < len(lines) and any(line for line in lines[i:]):
        raise ContextCacheError(f"trailing content after last block in {filename}")
    if len(ranges) != len(expected_plan) or any(r[0] != p[0] for r, p in zip(ranges, expected_plan)):
        raise ContextCacheError(f"chunk seq coverage mismatch in {filename}")
    return ranges


def _expected_plan(messages: Sequence[Mapping[str, Any]]) -> list[tuple[int, int]]:
    return [(int(m["seq"]), int(m.get("stage") or 1)) for m in messages]


def _sealed_for_chunk(idx: int, latest_seq: int, chunk_size: int) -> bool:
    planned_end = (idx + 1) * chunk_size
    return latest_seq > planned_end


def _group_messages(messages: Sequence[Mapping[str, Any]], chunk_size: int) -> dict[int, list[dict[str, Any]]]:
    groups: dict[int, list[dict[str, Any]]] = {}
    for msg in messages:
        seq = int(msg["seq"])
        idx = (seq - 1) // chunk_size
        groups.setdefault(idx, []).append(dict(msg))
    return groups


class ContextCache:
    """Owner of derived per-room cache files under one root directory."""

    def __init__(self, root: Path | str, *, chunk_size: int = DEFAULT_CHUNK_SIZE):
        if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or not (1 <= chunk_size <= 200):
            raise ValueError("chunk_size must be an integer between 1 and 200")
        self.root = Path(root)
        self.chunk_size = int(chunk_size)

    def index_path(self, room_id: str) -> Path:
        return self.root / room_id / "index.md"

    @staticmethod
    def _validate_room_id(room_id: str) -> str:
        if not isinstance(room_id, str) or not ROOM_ID_RE.fullmatch(room_id):
            raise ContextCacheError("invalid room_id for context cache")
        return room_id

    @staticmethod
    def _normalize_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = []
        seen: set[int] = set()
        for raw in messages:
            if not isinstance(raw, Mapping):
                raise ContextCacheError("message is not an object")
            try:
                seq = int(raw["seq"])
            except Exception as exc:
                raise ContextCacheError("message seq is invalid") from exc
            if seq < 1 or seq in seen:
                raise ContextCacheError("message seq is invalid or duplicated")
            seen.add(seq)
            item = dict(raw)
            item["seq"] = seq
            msgs.append(item)
        msgs.sort(key=lambda m: int(m["seq"]))
        return msgs

    # ------------------------------------------------------------------
    # Path safety
    # ------------------------------------------------------------------
    def _safe_root(self) -> Path:
        root = self.root
        if root.exists():
            if _is_link_or_junction(root) or not root.is_dir():
                raise ContextCacheError("context cache root is not a safe directory")
        else:
            root.mkdir(parents=True, exist_ok=True)
        if _is_link_or_junction(root) or not root.is_dir():
            raise ContextCacheError("context cache root is not a safe directory")
        return root.resolve()

    @staticmethod
    def _safe_room_dir(root_resolved: Path, room_id: str) -> Path:
        room_dir = root_resolved / room_id
        if _is_link_or_junction(room_dir):
            raise ContextCacheError("context cache room directory is a symlink/junction")
        if room_dir.exists():
            if not room_dir.is_dir():
                raise ContextCacheError("context cache room path is not a directory")
            resolved = room_dir.resolve()
            if resolved.parent != root_resolved or resolved.name != room_id:
                raise ContextCacheError("context cache room directory escapes cache root")
            return resolved
        room_dir.mkdir()
        if _is_link_or_junction(room_dir) or not room_dir.is_dir():
            raise ContextCacheError("context cache room directory is not safe")
        resolved = room_dir.resolve()
        if resolved.parent != root_resolved or resolved.name != room_id:
            raise ContextCacheError("context cache room directory escapes cache root")
        return resolved

    @staticmethod
    def _safe_mirror_dir(path: Path) -> Path:
        if not path.is_absolute() or path.parent == path:
            raise ContextCacheError("mirror cache directory must be an absolute non-root path")
        if _is_link_or_junction(path) or (path.parent.exists() and _is_link_or_junction(path.parent)):
            raise ContextCacheError("mirror cache directory or its parent is a symlink/junction")
        path.mkdir(parents=True, exist_ok=True)
        if _is_link_or_junction(path) or not path.is_dir():
            raise ContextCacheError("mirror cache directory is not safe")
        return path.resolve()

    @staticmethod
    def _safe_chunks_dir(room_dir: Path) -> Path:
        chunks_dir = room_dir / "chunks"
        if _is_link_or_junction(chunks_dir):
            raise ContextCacheError("context cache chunks directory is a symlink/junction")
        if chunks_dir.exists():
            if not chunks_dir.is_dir():
                raise ContextCacheError("context cache chunks path is not a directory")
            resolved = chunks_dir.resolve()
            if resolved.parent != room_dir:
                raise ContextCacheError("context cache chunks directory escapes room cache")
            return resolved
        chunks_dir.mkdir()
        if _is_link_or_junction(chunks_dir) or not chunks_dir.is_dir():
            raise ContextCacheError("context cache chunks directory is not safe")
        return chunks_dir.resolve()

    @staticmethod
    def _safe_file(path: Path) -> None:
        if _is_link_or_junction(path):
            raise ContextCacheError("cache file is a symlink/junction")

    @staticmethod
    def _read_chunk_file(chunks_dir: Path, filename: str) -> tuple[bytes, str]:
        if not CHUNK_FILE_RE.fullmatch(filename):
            raise ContextCacheError("invalid chunk filename")
        p = chunks_dir / filename
        if _is_link_or_junction(p) or not p.is_file():
            raise ContextCacheError("missing or unsafe chunk file")
        data = p.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ContextCacheError("chunk file is not valid UTF-8") from exc
        return data, text

    # ------------------------------------------------------------------
    # Index/meta helpers
    # ------------------------------------------------------------------
    def _build_index_bytes(
        self,
        cache_dir: Path,
        room_id: str,
        messages: Sequence[Mapping[str, Any]],
        ranges_by_seq: Mapping[int, tuple[str, int, int]],
    ) -> bytes:
        latest = int(messages[-1]["seq"]) if messages else 0
        lines = [
            "# Coral Hub Room Context Index",
            f"Cache Dir: {cache_dir.resolve()}",
            f"Room: {room_id}",
            f"Latest Seq: {latest}",
            f"Message Count: {len(messages)}",
            f"Chunk Size: {self.chunk_size}",
            "",
            "| seq | msg_id | stage | sender | kind | chars | refs | preview | location |",
            "|---:|---|---:|---|---|---:|---|---|---|",
        ]
        for msg in messages:
            seq = int(msg["seq"])
            if seq not in ranges_by_seq:
                raise ContextCacheError("message missing from chunk ranges")
            filename, start_line, end_line = ranges_by_seq[seq]
            content = _normalize_content(msg.get("content"))
            refs = ", ".join(_message_refs(msg))
            lines.append(
                "| {seq} | {msg_id} | {stage} | {sender} | {kind} | {chars} | {refs} | {preview} | chunks/{filename}#L{start}-L{end} |".format(
                    seq=seq,
                    msg_id=_index_cell(msg.get("msg_id")),
                    stage=int(msg.get("stage") or 1),
                    sender=_index_cell(msg.get("sender")),
                    kind=_index_cell(msg.get("kind")),
                    chars=len(content),
                    refs=_index_cell(refs),
                    preview=_preview(content),
                    filename=filename,
                    start=start_line,
                    end=end_line,
                )
            )
        return ("\n".join(lines) + "\n").encode("utf-8")

    def _build_meta(
        self,
        room_id: str,
        messages: Sequence[Mapping[str, Any]],
        index_bytes: bytes,
        chunks_info: Mapping[str, dict[str, Any]],
    ) -> bytes:
        latest = int(messages[-1]["seq"]) if messages else 0
        meta = {
            "schema_version": SCHEMA_VERSION,
            "room_id": room_id,
            "chunk_size": self.chunk_size,
            "latest_seq": latest,
            "message_count": len(messages),
            "updated_at": now_iso(),
            "index_sha256": _sha256_hex(index_bytes),
            "chunks": dict(sorted(chunks_info.items())),
        }
        return (json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=False) + "\n").encode("utf-8")

    @staticmethod
    def _load_meta(room_dir: Path, room_id: str) -> dict[str, Any] | None:
        meta_path = room_dir / "meta.json"
        if _is_link_or_junction(meta_path) or not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(meta, dict):
            return None
        if meta.get("schema_version") != SCHEMA_VERSION or meta.get("room_id") != room_id:
            return None
        if not isinstance(meta.get("chunk_size"), int) or meta.get("chunk_size") <= 0:
            return None
        latest = meta.get("latest_seq")
        count = meta.get("message_count")
        if isinstance(latest, bool) or not isinstance(latest, int) or latest < 0:
            return None
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            return None
        chunks = meta.get("chunks")
        index_sha = meta.get("index_sha256")
        if not isinstance(chunks, dict) or not isinstance(index_sha, str) or len(index_sha) != 64:
            return None
        return meta

    @staticmethod
    def _validate_cached_files(room_dir: Path, chunks_dir: Path, meta: dict[str, Any]) -> dict[str, tuple[str, str]]:
        index_path = room_dir / "index.md"
        if _is_link_or_junction(index_path) or not index_path.is_file():
            raise ContextCacheError("index.md missing or unsafe")
        index_bytes = index_path.read_bytes()
        if _sha256_hex(index_bytes) != meta.get("index_sha256"):
            raise ContextCacheError("index.md checksum mismatch")
        texts: dict[str, tuple[str, str]] = {}
        for filename, info in meta["chunks"].items():
            if not isinstance(filename, str) or not CHUNK_FILE_RE.fullmatch(filename) or not isinstance(info, dict):
                raise ContextCacheError("corrupt chunk metadata")
            data, text = ContextCache._read_chunk_file(chunks_dir, filename)
            sha = _sha256_hex(data)
            if sha != info.get("sha256"):
                raise ContextCacheError("chunk checksum mismatch")
            if len(text.splitlines()) != info.get("line_count"):
                raise ContextCacheError("chunk line count mismatch")
            for key in ("start_seq", "end_seq"):
                if isinstance(info.get(key), bool) or not isinstance(info.get(key), int):
                    raise ContextCacheError("corrupt chunk seq metadata")
            if not isinstance(info.get("sealed"), bool):
                raise ContextCacheError("corrupt chunk sealed flag")
            texts[filename] = (text, sha)
        return texts

    # ------------------------------------------------------------------
    # Main sync
    # ------------------------------------------------------------------
    def sync(
        self,
        room_id: str,
        messages: Sequence[Mapping[str, Any]],
        *,
        mirror_dir: Path | str | None = None,
    ) -> CacheSyncResult:
        try:
            room_id = self._validate_room_id(room_id)
            msgs = self._normalize_messages(messages)
            root = self._safe_root()
            room_dir = self._safe_room_dir(root, room_id)
            result = self._sync_room_dir(room_dir, room_id, msgs)
            if mirror_dir is not None:
                try:
                    mirror_path = Path(mirror_dir)
                    mirror_resolved = self._safe_mirror_dir(mirror_path)
                    mirror_res = self._sync_room_dir(mirror_resolved, room_id, msgs)
                    result.mirror_ok = bool(mirror_res.ok)
                    result.mirror_index_path = mirror_res.index_path if mirror_res.ok else None
                except Exception as exc:
                    result.mirror_ok = False
                    result.mirror_index_path = None
                    self._mirror_error = self._safe_error(exc)
            return result
        except Exception as exc:
            return CacheSyncResult(ok=False, room_id=str(room_id), error=self._safe_error(exc))

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        msg = _one_line(str(exc))[:180]
        return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__

    def _sync_room_dir(self, room_dir: Path, room_id: str, messages: list[dict[str, Any]]) -> CacheSyncResult:
        chunks_dir = self._safe_chunks_dir(room_dir)
        latest = int(messages[-1]["seq"]) if messages else 0
        count = len(messages)
        meta = self._load_meta(room_dir, room_id)
        if meta is not None and meta.get("chunk_size") != self.chunk_size:
            meta = None
        if meta is not None and meta["latest_seq"] == latest and meta["message_count"] == count:
            try:
                self._sync_full(room_dir, chunks_dir, room_id, messages, force_validate_no_write=True)
                return CacheSyncResult(
                    ok=True, room_id=room_id, cache_dir=room_dir, index_path=room_dir / "index.md",
                    latest_seq=latest, message_count=count, rebuilt=False,
                )
            except ContextCacheError:
                meta = None
        if meta is not None and meta["latest_seq"] < latest and meta["message_count"] < count:
            try:
                rebuilt = self._sync_incremental(room_dir, chunks_dir, room_id, messages, meta)
                return CacheSyncResult(
                    ok=True, room_id=room_id, cache_dir=room_dir, index_path=room_dir / "index.md",
                    latest_seq=latest, message_count=count, rebuilt=rebuilt,
                )
            except ContextCacheError:
                pass
        self._sync_full(room_dir, chunks_dir, room_id, messages)
        return CacheSyncResult(
            ok=True, room_id=room_id, cache_dir=room_dir, index_path=room_dir / "index.md",
            latest_seq=latest, message_count=count, rebuilt=True,
        )

    def _sync_full(
        self,
        room_dir: Path,
        chunks_dir: Path,
        room_id: str,
        messages: list[dict[str, Any]],
        *,
        force_validate_no_write: bool = False,
    ) -> bool:
        latest = int(messages[-1]["seq"]) if messages else 0
        count = len(messages)
        groups = _group_messages(messages, self.chunk_size)
        chunks_info: dict[str, dict[str, Any]] = {}
        chunk_bytes: dict[str, bytes] = {}
        ranges_by_seq: dict[int, tuple[str, int, int]] = {}
        for idx in sorted(groups):
            group = groups[idx]
            start_seq = idx * self.chunk_size + 1
            end_seq = int(group[-1]["seq"])
            filename = _chunk_filename(start_seq, end_seq)
            lines = _build_chunk_lines(group)
            text = _chunk_text_from_lines(lines)
            triples = _parse_chunk_ranges(filename, text, _expected_plan(group))
            data = text.encode("utf-8")
            chunks_info[filename] = {
                "start_seq": start_seq,
                "end_seq": end_seq,
                "line_count": len(lines),
                "sha256": _sha256_hex(data),
                "sealed": _sealed_for_chunk(idx, latest, self.chunk_size),
            }
            chunk_bytes[filename] = data
            for seq, a, b in triples:
                ranges_by_seq[seq] = (filename, a, b)
        if len(ranges_by_seq) != count:
            raise ContextCacheError("chunk ranges do not cover all messages")
        index_bytes = self._build_index_bytes(room_dir, room_id, messages, ranges_by_seq)
        meta_bytes = self._build_meta(room_id, messages, index_bytes, chunks_info)
        if force_validate_no_write:
            existing_meta = self._load_meta(room_dir, room_id)
            if existing_meta is None:
                raise ContextCacheError("meta missing")
            if existing_meta.get("index_sha256") != _sha256_hex(index_bytes):
                raise ContextCacheError("index content mismatch")
            if existing_meta.get("chunks") != chunks_info:
                raise ContextCacheError("chunk metadata mismatch")
            validate_texts = self._validate_cached_files(room_dir, chunks_dir, existing_meta)
            # Existing index must exactly match freshly derived index bytes.
            if (room_dir / "index.md").read_bytes() != index_bytes:
                raise ContextCacheError("index content differs")
            # Verify block syntax of every existing chunk.
            groups_for_check = groups
            for idx in sorted(groups_for_check):
                group = groups_for_check[idx]
                start_seq = idx * self.chunk_size + 1
                end_seq = int(group[-1]["seq"])
                filename = _chunk_filename(start_seq, end_seq)
                text = validate_texts.get(filename, ("", ""))[0]
                _parse_chunk_ranges(filename, text, _expected_plan(group))
            return False
        # Write changed chunks first, then index, then meta (meta is the commit marker).
        for filename in sorted(chunk_bytes):
            _write_if_changed(chunks_dir / filename, chunk_bytes[filename])
        _write_if_changed(room_dir / "index.md", index_bytes)
        _write_if_changed(room_dir / "meta.json", meta_bytes)
        # Remove stale chunk files after the new meta/index are in place.
        desired = set(chunk_bytes)
        for p in chunks_dir.iterdir():
            if CHUNK_FILE_RE.fullmatch(p.name) and p.name not in desired and not _is_link_or_junction(p) and p.is_file():
                try:
                    p.unlink()
                except (OSError, SystemExit):
                    pass
        return True

    def _sync_incremental(
        self,
        room_dir: Path,
        chunks_dir: Path,
        room_id: str,
        messages: list[dict[str, Any]],
        meta: dict[str, Any],
    ) -> bool:
        """Append-only sync: preserve validated sealed/full chunks; rebuild tail/new chunks."""
        old_chunks = meta.get("chunks")
        if not isinstance(old_chunks, dict) or not old_chunks:
            raise ContextCacheError("no reusable chunks")
        # Validate old index/chunks; any corruption falls back to full rebuild.
        old_texts = self._validate_cached_files(room_dir, chunks_dir, meta)
        latest = int(messages[-1]["seq"]) if messages else 0
        groups = _group_messages(messages, self.chunk_size)
        desired_names: set[str] = set()
        chunks_info: dict[str, dict[str, Any]] = {}
        new_chunk_bytes: dict[str, bytes] = {}
        texts_for_index: dict[str, str] = {}
        ranges_by_seq: dict[int, tuple[str, int, int]] = {}
        for idx in sorted(groups):
            group = groups[idx]
            start_seq = idx * self.chunk_size + 1
            end_seq = int(group[-1]["seq"])
            filename = _chunk_filename(start_seq, end_seq)
            desired_names.add(filename)
            sealed = _sealed_for_chunk(idx, latest, self.chunk_size)
            old_info = old_chunks.get(filename)
            # Reuse only when the filename/range is unchanged and the old file validated.
            reuse = (
                isinstance(old_info, dict)
                and filename in old_texts
                and old_info.get("end_seq") == end_seq
                and old_info.get("start_seq") == start_seq
                and (not sealed or old_info.get("sealed") is True or len(group) == self.chunk_size)
            )
            if reuse:
                text = old_texts[filename][0]
                # Verify old chunk actually matches the DB messages for this range (guards tampered meta).
                expected_text = _chunk_text_from_lines(_build_chunk_lines(group))
                if text != expected_text:
                    reuse = False
            if reuse:
                chunks_info[filename] = {
                    "start_seq": start_seq,
                    "end_seq": end_seq,
                    "line_count": old_info["line_count"],
                    "sha256": old_info["sha256"],
                    "sealed": sealed,
                }
                texts_for_index[filename] = text
            else:
                lines = _build_chunk_lines(group)
                text = _chunk_text_from_lines(lines)
                data = text.encode("utf-8")
                new_chunk_bytes[filename] = data
                chunks_info[filename] = {
                    "start_seq": start_seq,
                    "end_seq": end_seq,
                    "line_count": len(lines),
                    "sha256": _sha256_hex(data),
                    "sealed": sealed,
                }
                texts_for_index[filename] = text
            triples = _parse_chunk_ranges(filename, texts_for_index[filename], _expected_plan(group))
            for seq, a, b in triples:
                ranges_by_seq[seq] = (filename, a, b)
        if len(ranges_by_seq) != len(messages):
            raise ContextCacheError("incremental ranges incomplete")
        index_bytes = self._build_index_bytes(room_dir, room_id, messages, ranges_by_seq)
        meta_bytes = self._build_meta(room_id, messages, index_bytes, chunks_info)
        # Write new/active chunks only; sealed reused files are never rewritten.
        for filename in sorted(new_chunk_bytes):
            _write_if_changed(chunks_dir / filename, new_chunk_bytes[filename])
        _write_if_changed(room_dir / "index.md", index_bytes)
        _write_if_changed(room_dir / "meta.json", meta_bytes)
        for p in chunks_dir.iterdir():
            if CHUNK_FILE_RE.fullmatch(p.name) and p.name not in desired_names and not _is_link_or_junction(p) and p.is_file():
                try:
                    p.unlink()
                except (OSError, SystemExit):
                    # Host sandbox delete-guard shims may raise SystemExit;
                    # derived-cache cleanup must stay fail-open.
                    pass
        return False

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------
    def delete(self, room_id: str, *, mirror_dir: Path | str | None = None) -> bool:
        """Safe cleanup of a room's derived cache (source + optional mirror).

        Returns True when all existing targets were cleaned; missing targets are a success.
        Never follows symlink/junction targets and never raises.
        """
        ok = True
        try:
            room_id = self._validate_room_id(room_id)
        except ContextCacheError:
            return False
        try:
            root = self.root
            if root.exists() and root.is_dir() and not _is_link_or_junction(root):
                root_resolved = root.resolve()
                target = root_resolved / room_id
                if target.exists() or _is_link_or_junction(target):
                    if _is_link_or_junction(target) or not target.is_dir():
                        ok = False
                    else:
                        resolved = target.resolve()
                        if resolved.parent != root_resolved or resolved.name != room_id:
                            ok = False
                        else:
                            shutil.rmtree(target)
            elif root.exists():
                ok = False
        except (Exception, SystemExit):
            ok = False
        if mirror_dir is not None:
            try:
                mp = Path(mirror_dir)
                if mp.exists() or _is_link_or_junction(mp):
                    if not mp.is_absolute() or mp.parent == mp or _is_link_or_junction(mp) or (mp.parent.exists() and _is_link_or_junction(mp.parent)):
                        ok = False
                    elif not mp.is_dir():
                        ok = False
                    else:
                        shutil.rmtree(mp)
            except (Exception, SystemExit):
                ok = False
        return ok


def sync_room_cache(
    cache_root: Path | str,
    room_id: str,
    messages: Sequence[Mapping[str, Any]],
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    mirror_dir: Path | str | None = None,
) -> CacheSyncResult:
    """Convenience wrapper around ContextCache.sync (fail-open result object)."""
    return ContextCache(cache_root, chunk_size=chunk_size).sync(room_id, messages, mirror_dir=mirror_dir)
