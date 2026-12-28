"""Production Protocol v0.2 Gate & Single-Writer Ownership Resolver for Coral Chat Hub.

Stdlib-only (zero third-party dependencies). Read-only by design: never creates
directories, never modifies handoff files, and fails closed on malformed JSON,
path traversal, blacklisted segments, or symlink/junction escapes.

Frozen API (T-20261227-11 v1.2 + T-20261227-12):
  - ProtocolGateResult
  - compute_sha256(file_path)
  - validate_room_workspace(workspace_dir, *, require_protocol=False)
  - validate_ownership_manifest(workspace_dir)
  - check_closing_stale_gate(workspace_dir)
  - is_path_owned_by_agent(workspace_dir, rel_path, agent, *, closer=None, integrator=None)
  - resolve_agent_ownership_paths(workspace_dir, agent, *, closer=None, integrator=None)
  - intersect_manifest_with_write_scope(workspace_dir, owner_approved_scope, agent, *, closer=None, integrator=None)
  - check_fixture(fixture_path, registry)  # fixture replay verifier
"""
from __future__ import annotations

import copy
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .util import now_iso

SCHEMAS_DIR = Path(__file__).resolve().parent / "protocol_schemas"
AGENTS = ("xiaoqi", "xiaoyu")
DEFECT_CODES = frozenset({"NOT_READY", "EVIDENCE_MISSING", "FORMAT_INVALID", "STALE_REF"})
DISPUTE_CODES = frozenset({"SCOPE_DIFF", "CONFLICT", "BLOCKED"})
DEFECT_BUDGET = 4
DISPUTE_CONSECUTIVE_BUDGET = 2
HID_PATTERN = re.compile(r"^H-(xiaoyu|xiaoqi)-[0-9]{3}$")
SHA256_VALUE_RE = re.compile(r"^sha256:[0-9a-fA-F]{64}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")

_BLACKLIST_PARTS = frozenset({
    ".env",
    ".git",
    ".coral_cache",
    "dsh_home",
    "tokens.local.json",
    "q1_bridge.local.json",
    "coral_hub.db",
    "coral_hub.db-wal",
    "coral_hub.db-shm",
})


def _is_blacklisted_part(part: str) -> bool:
    low = part.lower()
    return low in _BLACKLIST_PARTS or (low.endswith(".md") and "diary" in low)


@dataclass
class ProtocolGateResult:
    ok: bool
    has_protocol_files: bool
    error_codes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    stale_hids: list[str] = field(default_factory=list)
    checked_files: int = 0
    checked_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": bool(self.ok),
            "has_protocol_files": bool(self.has_protocol_files),
            "error_codes": list(self.error_codes),
            "errors": list(self.errors),
            "stale_hids": list(self.stale_hids),
            "checked_files": int(self.checked_files),
            "checked_at": self.checked_at,
        }


def _other_agent(agent: str) -> str:
    return "xiaoyu" if agent == "xiaoqi" else "xiaoqi"


def _dedup_list(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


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


def _sanitize_error(msg: str, max_len: int = 240) -> str:
    cleaned = re.sub(r"\s+", " ", str(msg or "")).strip()
    return cleaned[:max_len]


def _normalize_rel_posix(raw_path: str) -> str | None:
    """Validate and normalize a relative POSIX path inside workspace; reject escapes."""
    if not isinstance(raw_path, str):
        return None
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned or "\r" in cleaned or "\n" in cleaned:
        return None
    if cleaned.startswith("/") or cleaned.startswith("\\") or cleaned.startswith("//"):
        return None
    if _WIN_DRIVE_RE.match(cleaned):
        return None
    posix = cleaned.replace("\\", "/")
    parts = [p for p in posix.split("/") if p not in ("", ".")]
    if not parts:
        return None
    for part in parts:
        if part == ".." or _is_blacklisted_part(part):
            return None
    return "/".join(parts)


def _safe_resolve_under_workspace(workspace_dir: Path, rel_path: str) -> tuple[Path | None, str | None]:
    """Resolve `rel_path` strictly under `workspace_dir`, rejecting escapes and symlinks/junctions."""
    norm = _normalize_rel_posix(rel_path)
    if norm is None:
        return None, f"unsafe relative path: {rel_path!r}"
    if not workspace_dir.exists() or _is_link_or_junction(workspace_dir) or not workspace_dir.is_dir():
        return None, "workspace root is missing or unsafe"
    ws_resolved = workspace_dir.resolve()
    cur = ws_resolved
    for part in norm.split("/"):
        cur = cur / part
        if _is_link_or_junction(cur):
            return None, f"symlink/junction forbidden in path: {norm}"
    try:
        resolved = cur.resolve()
        resolved.relative_to(ws_resolved)
    except Exception:
        return None, f"path escapes workspace root: {norm}"
    return resolved, None


def compute_sha256(file_path: Path) -> str:
    """Return 'sha256:<64 lowercase hex>' digest of raw file bytes."""
    digest = hashlib.sha256()
    with Path(file_path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def _is_valid_datetime(value: str) -> bool:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt.datetime.fromisoformat(normalized)
        return True
    except ValueError:
        return False


def _matches_json_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return True


def load_schemas(schemas_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load all *.schema.json files keyed by filename."""
    base = Path(schemas_dir) if schemas_dir is not None else SCHEMAS_DIR
    registry: dict[str, dict[str, Any]] = {}
    if not base.is_dir():
        return registry
    for path in sorted(base.glob("*.schema.json")):
        registry[path.name] = json.loads(path.read_text(encoding="utf-8"))
    return registry


def validate_against_schema(
    instance: Any,
    schema: dict[str, Any],
    registry: dict[str, dict[str, Any]],
    path: str = "$",
) -> list[str]:
    """Validate an instance against a stdlib Draft 2020-12 JSON Schema subset."""
    errors: list[str] = []

    if "$ref" in schema:
        ref_name = Path(schema["$ref"]).name
        if ref_name not in registry:
            return [f"{path}: unresolved $ref {schema['$ref']}"]
        errors.extend(validate_against_schema(instance, registry[ref_name], registry, path))

    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {instance!r}")

    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if "type" in schema:
        allowed = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_matches_json_type(instance, t) for t in allowed):
            errors.append(f"{path}: expected type {allowed}, got {type(instance).__name__}")
            return errors

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: string length < {schema['minLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: {instance!r} does not match pattern {schema['pattern']!r}")
        if schema.get("format") == "date-time" and not _is_valid_datetime(instance):
            errors.append(f"{path}: invalid date-time {instance!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: {instance} < minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: {instance} > maximum {schema['maximum']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: array length < minItems {schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: array length > maxItems {schema['maxItems']}")
        if "items" in schema:
            for idx, item in enumerate(instance):
                errors.extend(validate_against_schema(item, schema["items"], registry, f"{path}[{idx}]"))

    if isinstance(instance, dict):
        for req_key in schema.get("required", []):
            if req_key not in instance:
                errors.append(f"{path}: missing required key {req_key!r}")

        props = schema.get("properties", {})
        add_props = schema.get("additionalProperties", True)
        for key, val in instance.items():
            if key in props:
                errors.extend(validate_against_schema(val, props[key], registry, f"{path}.{key}"))
            elif add_props is False:
                errors.append(f"{path}: unexpected additional property {key!r}")
            elif isinstance(add_props, dict):
                errors.extend(validate_against_schema(val, add_props, registry, f"{path}.{key}"))

    for subschema in schema.get("allOf", []):
        errors.extend(validate_against_schema(instance, subschema, registry, path))

    if "if" in schema:
        if not validate_against_schema(instance, schema["if"], registry, path):
            if "then" in schema:
                errors.extend(validate_against_schema(instance, schema["then"], registry, path))
        elif "else" in schema:
            errors.extend(validate_against_schema(instance, schema["else"], registry, path))

    return errors


def _has_protocol_files(workspace_dir: Path) -> bool:
    if not workspace_dir.exists() or _is_link_or_junction(workspace_dir) or not workspace_dir.is_dir():
        return False
    return any(
        (workspace_dir / name).exists()
        for name in ("handoffs", "ownership_manifest.json", "00_plan.md")
    )


def _check_hashed_refs_strict(
    workspace_dir: Path,
    refs: list[Any],
    ref_hashes: dict[str, Any],
    *,
    label: str,
    hid: str,
    require_all_file_refs_hashed: bool,
    error_codes: list[str],
    errors: list[str],
    stale_hids: list[str],
) -> int:
    checked = 0
    if not isinstance(refs, list):
        error_codes.append("SCHEMA_INVALID")
        errors.append(f"{label}: refs must be a list")
        return 0
    if not isinstance(ref_hashes, dict):
        error_codes.append("SCHEMA_INVALID")
        errors.append(f"{label}: ref_hashes must be an object")
        return 0

    normalized_hashes: dict[str, str] = {}
    for raw_path, raw_hash in ref_hashes.items():
        norm = _normalize_rel_posix(raw_path)
        target, err = _safe_resolve_under_workspace(workspace_dir, raw_path)
        if err or target is None or norm is None:
            error_codes.append("PATH_UNSAFE")
            errors.append(f"{label}: {err or 'unsafe ref_hash path'}")
            continue
        if not isinstance(raw_hash, str) or not SHA256_VALUE_RE.fullmatch(raw_hash.strip()):
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"{label}: malformed sha256 digest for {norm}")
            continue
        normalized_hashes[norm] = raw_hash.strip().lower()
        if not target.exists() or not target.is_file():
            error_codes.append("STALE_REF")
            errors.append(f"{label}: missing hashed file {norm}")
            if hid:
                stale_hids.append(hid)
            continue
        checked += 1
        actual = compute_sha256(target).lower()
        if actual != normalized_hashes[norm]:
            error_codes.append("STALE_REF")
            errors.append(f"{label}: STALE_REF on {norm}")
            if hid:
                stale_hids.append(hid)

    for raw_ref in refs:
        norm = _normalize_rel_posix(raw_ref)
        target, err = _safe_resolve_under_workspace(workspace_dir, raw_ref)
        if err or target is None or norm is None:
            error_codes.append("PATH_UNSAFE")
            errors.append(f"{label}: {err or 'unsafe ref path'}")
            continue
        if not target.exists():
            error_codes.append("STALE_REF")
            errors.append(f"{label}: missing ref {norm}")
            if hid:
                stale_hids.append(hid)
            continue
        if require_all_file_refs_hashed and target.is_file() and norm not in normalized_hashes:
            error_codes.append("EVIDENCE_MISSING")
            errors.append(f"{label}: file ref {norm} missing from ref_hashes")
    return checked


def check_closing_stale_gate(workspace_dir: Path) -> ProtocolGateResult:
    """Read-only fail-closed STALE/schema gate executed before accepting `approved_done`.

    - Normal rooms without `handoffs/` return `ok=True, has_protocol_files=False`.
    - Rooms with `handoffs/` validate all `H-*.json`, reject already-STALE unrevised
      closings, reject missing OPEN closing when protocol closing is active, reject
      unsafe paths/symlinks/missing ref_hashes, and verify raw-byte SHA-256 digests.
    """
    ws = Path(workspace_dir)
    checked_at = now_iso()
    if not ws.exists():
        return ProtocolGateResult(ok=True, has_protocol_files=False, checked_at=checked_at)
    if _is_link_or_junction(ws) or not ws.is_dir():
        return ProtocolGateResult(
            ok=False,
            has_protocol_files=True,
            error_codes=["PATH_UNSAFE"],
            errors=["workspace directory is a symlink/junction or not a directory"],
            checked_at=checked_at,
        )

    has_proto = _has_protocol_files(ws)
    handoffs_dir = ws / "handoffs"
    if not handoffs_dir.exists():
        return ProtocolGateResult(ok=True, has_protocol_files=has_proto, checked_at=checked_at)
    if _is_link_or_junction(handoffs_dir) or not handoffs_dir.is_dir():
        return ProtocolGateResult(
            ok=False,
            has_protocol_files=True,
            error_codes=["PATH_UNSAFE"],
            errors=["handoffs directory is a symlink/junction or not a directory"],
            checked_at=checked_at,
        )

    registry = load_schemas()
    handoff_schema = registry.get("handoff.schema.json")
    error_codes: list[str] = []
    errors: list[str] = []
    stale_hids: list[str] = []
    checked_files = 0

    all_handoffs: list[dict[str, Any]] = []
    for h_file in sorted(handoffs_dir.glob("H-*.json")):
        if h_file.name.endswith(".resp.json"):
            continue
        if _is_link_or_junction(h_file) or not h_file.is_file():
            error_codes.append("PATH_UNSAFE")
            errors.append(f"{h_file.name}: symlink/junction forbidden")
            continue
        try:
            h_data = json.loads(h_file.read_text(encoding="utf-8"))
        except Exception as exc:
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"{h_file.name}: malformed JSON ({_sanitize_error(str(exc), 100)})")
            continue
        if not isinstance(h_data, dict):
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"{h_file.name}: handoff JSON must be an object")
            continue
        if handoff_schema is not None:
            s_errs = validate_against_schema(h_data, handoff_schema, registry, h_file.name)
            if s_errs:
                error_codes.append("SCHEMA_INVALID")
                errors.extend(_sanitize_error(e) for e in s_errs[:5])
                continue
        if h_data.get("hid") != h_file.stem:
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"{h_file.name}: hid does not match filename")
            continue
        all_handoffs.append(h_data)

    closings = [h for h in all_handoffs if h.get("type") == "closing"]
    open_closings = [h for h in closings if h.get("status") == "OPEN"]
    stale_closings = [h for h in closings if h.get("status") == "STALE"]

    # Guard against bypass where a closing handoff was already marked STALE with no active OPEN replacement.
    if stale_closings and not open_closings:
        error_codes.append("STALE_REF")
        for sc in stale_closings:
            hid = str(sc.get("hid") or "")
            if hid:
                stale_hids.append(hid)
            errors.append(f"{hid}: closing handoff is STALE and has no active OPEN revision")

    if not open_closings and not error_codes and (closings or (ws / "00_plan.md").is_file() or (ws / "ownership_manifest.json").is_file()):
        error_codes.append("CLOSING_MISSING")
        errors.append("no active OPEN closing handoff found in handoffs/")

    for h in open_closings:
        hid = str(h.get("hid") or "")
        checked_files += _check_hashed_refs_strict(
            ws,
            h.get("refs", []),
            h.get("ref_hashes", {}),
            label=f"{hid}.json",
            hid=hid,
            require_all_file_refs_hashed=True,
            error_codes=error_codes,
            errors=errors,
            stale_hids=stale_hids,
        )

    error_codes = _dedup_list(error_codes)
    stale_hids = _dedup_list(stale_hids)
    return ProtocolGateResult(
        ok=len(error_codes) == 0,
        has_protocol_files=True,
        error_codes=error_codes,
        errors=[_sanitize_error(e) for e in errors[:20]],
        stale_hids=stale_hids,
        checked_files=checked_files,
        checked_at=checked_at,
    )


def validate_room_workspace(
    workspace_dir: Path,
    *,
    require_protocol: bool = False,
) -> ProtocolGateResult:
    """Read-only full v0.2 workspace validator (never creates dirs or writes files)."""
    ws = Path(workspace_dir)
    checked_at = now_iso()
    if not ws.exists():
        if require_protocol:
            return ProtocolGateResult(
                ok=False,
                has_protocol_files=False,
                error_codes=["PROTOCOL_MISSING"],
                errors=["workspace directory does not exist"],
                checked_at=checked_at,
            )
        return ProtocolGateResult(ok=True, has_protocol_files=False, checked_at=checked_at)

    if _is_link_or_junction(ws) or not ws.is_dir():
        return ProtocolGateResult(
            ok=False,
            has_protocol_files=True,
            error_codes=["PATH_UNSAFE"],
            errors=["workspace directory is a symlink/junction or not a directory"],
            checked_at=checked_at,
        )

    has_proto = _has_protocol_files(ws)
    if not has_proto:
        if require_protocol:
            return ProtocolGateResult(
                ok=False,
                has_protocol_files=False,
                error_codes=["PROTOCOL_MISSING"],
                errors=["no v0.2 protocol files present in workspace"],
                checked_at=checked_at,
            )
        return ProtocolGateResult(ok=True, has_protocol_files=False, checked_at=checked_at)

    registry = load_schemas()
    error_codes: list[str] = []
    errors: list[str] = []
    stale_hids: list[str] = []
    checked_files = 0

    for req_name in ("00_plan.md", "ownership_manifest.json"):
        req_path = ws / req_name
        if _is_link_or_junction(req_path):
            error_codes.append("PATH_UNSAFE")
            errors.append(f"symlink/junction forbidden: {req_name}")
        elif not req_path.is_file():
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"missing required workspace file: {req_name}")

    manifest_path = ws / "ownership_manifest.json"
    if manifest_path.is_file() and not _is_link_or_junction(manifest_path):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or manifest.get("lease_enabled") is not False or manifest.get("single_writer") is not True:
                error_codes.append("SCHEMA_INVALID")
                errors.append("ownership_manifest.json must enforce single_writer=true and lease_enabled=false")
        except Exception as exc:
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"ownership_manifest.json malformed JSON ({_sanitize_error(str(exc), 100)})")

    wp_outputs_owner: dict[str, str] = {}
    wp_status_by_id: dict[str, str] = {}
    barrier_arrivals: dict[str, list[tuple[str, str]]] = {}

    board_dir = ws / "board"
    if board_dir.exists():
        if _is_link_or_junction(board_dir) or not board_dir.is_dir():
            error_codes.append("PATH_UNSAFE")
            errors.append("board/ is a symlink/junction or not a directory")
        else:
            for board_file in sorted(board_dir.glob("*.json")):
                if _is_link_or_junction(board_file):
                    error_codes.append("PATH_UNSAFE")
                    errors.append(f"board/{board_file.name}: symlink/junction forbidden")
                    continue
                agent_name = board_file.stem
                try:
                    board_data = json.loads(board_file.read_text(encoding="utf-8"))
                except Exception as exc:
                    error_codes.append("SCHEMA_INVALID")
                    errors.append(f"board/{board_file.name}: malformed JSON ({_sanitize_error(str(exc), 100)})")
                    continue
                s_errs = validate_against_schema(board_data, registry["board.schema.json"], registry, board_file.name)
                if s_errs:
                    error_codes.append("SCHEMA_INVALID")
                    errors.extend(s_errs[:5])
                    continue
                if board_data.get("agent") != agent_name:
                    error_codes.append("SCHEMA_INVALID")
                    errors.append(f"{board_file.name}: agent mismatch")
                for wp in board_data.get("wps", []):
                    wp_status_by_id[wp.get("id", "")] = wp.get("status", "")
                    if wp.get("owner") != agent_name:
                        error_codes.append("WRONG_RESPONDER")
                        errors.append(f"{board_file.name}: WP {wp.get('id')} owner mismatch")
                    for ev_ref in wp.get("evidence_refs", []):
                        target, err = _safe_resolve_under_workspace(ws, ev_ref)
                        if err or target is None:
                            error_codes.append("PATH_UNSAFE")
                            errors.append(f"{board_file.name}/{wp.get('id')}: {err}")
                        elif not target.exists():
                            error_codes.append("EVIDENCE_MISSING")
                            errors.append(f"{board_file.name}/{wp.get('id')}: missing evidence_ref {ev_ref}")
                    for out_path in wp.get("outputs", []):
                        prev_owner = wp_outputs_owner.get(out_path)
                        if prev_owner and prev_owner != agent_name:
                            error_codes.append("CONFLICT")
                            errors.append(f"ownership conflict on output {out_path}: {prev_owner} vs {agent_name}")
                        wp_outputs_owner[out_path] = agent_name

            for events_file in sorted(board_dir.glob("*.events.jsonl")):
                if _is_link_or_junction(events_file):
                    error_codes.append("PATH_UNSAFE")
                    errors.append(f"board/{events_file.name}: symlink/junction forbidden")
                    continue
                expected_agent = events_file.name.split(".")[0]
                last_seq = 0
                for line_no, raw_line in enumerate(events_file.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                    if not raw_line.strip():
                        continue
                    try:
                        ev = json.loads(raw_line)
                    except Exception:
                        error_codes.append("SCHEMA_INVALID")
                        errors.append(f"{events_file.name}:{line_no}: malformed JSON")
                        continue
                    s_errs = validate_against_schema(
                        ev, registry["protocol_event.schema.json"], registry, f"{events_file.name}:{line_no}"
                    )
                    if s_errs:
                        error_codes.append("SCHEMA_INVALID")
                        errors.extend(s_errs[:3])
                        continue
                    if ev.get("agent") != expected_agent:
                        error_codes.append("SCHEMA_INVALID")
                        errors.append(f"{events_file.name}:{line_no}: agent mismatch")
                    seq = ev.get("seq", 0)
                    if seq <= last_seq:
                        error_codes.append("SCHEMA_INVALID")
                        errors.append(f"{events_file.name}:{line_no}: non-monotonic seq {seq} after {last_seq}")
                    last_seq = seq
                    if ev.get("event") == "BARRIER_ARRIVED" and ev.get("hid"):
                        barrier_arrivals.setdefault(ev["hid"], []).append((ev["ts"], ev["agent"]))

    handoffs_dir = ws / "handoffs"
    live_handoffs: dict[str, dict[str, Any]] = {}
    responded_hids: set[str] = set()
    if handoffs_dir.exists():
        if _is_link_or_junction(handoffs_dir) or not handoffs_dir.is_dir():
            error_codes.append("PATH_UNSAFE")
            errors.append("handoffs/ is a symlink/junction or not a directory")
        else:
            for h_file in sorted(handoffs_dir.glob("H-*.json")):
                if h_file.name.endswith(".resp.json"):
                    continue
                if _is_link_or_junction(h_file):
                    error_codes.append("PATH_UNSAFE")
                    errors.append(f"{h_file.name}: symlink/junction forbidden")
                    continue
                try:
                    h_data = json.loads(h_file.read_text(encoding="utf-8"))
                except Exception as exc:
                    error_codes.append("SCHEMA_INVALID")
                    errors.append(f"{h_file.name}: malformed JSON ({_sanitize_error(str(exc), 100)})")
                    continue
                s_errs = validate_against_schema(h_data, registry["handoff.schema.json"], registry, h_file.name)
                if s_errs:
                    error_codes.append("SCHEMA_INVALID")
                    errors.extend(s_errs[:5])
                    continue
                if h_data.get("hid") != h_file.stem:
                    error_codes.append("SCHEMA_INVALID")
                    errors.append(f"{h_file.name}: hid mismatch")
                    continue
                hid = str(h_data["hid"])
                checked_files += _check_hashed_refs_strict(
                    ws,
                    h_data.get("refs", []),
                    h_data.get("ref_hashes", {}),
                    label=h_file.name,
                    hid=hid,
                    require_all_file_refs_hashed=False,
                    error_codes=error_codes,
                    errors=errors,
                    stale_hids=stale_hids,
                )
                live_handoffs[hid] = h_data

            for resp_file in sorted(handoffs_dir.glob("H-*.resp.json")):
                if _is_link_or_junction(resp_file):
                    error_codes.append("PATH_UNSAFE")
                    errors.append(f"{resp_file.name}: symlink/junction forbidden")
                    continue
                try:
                    r_data = json.loads(resp_file.read_text(encoding="utf-8"))
                except Exception as exc:
                    error_codes.append("SCHEMA_INVALID")
                    errors.append(f"{resp_file.name}: malformed JSON ({_sanitize_error(str(exc), 100)})")
                    continue
                s_errs = validate_against_schema(
                    r_data, registry["handoff_response.schema.json"], registry, resp_file.name
                )
                if s_errs:
                    error_codes.append("SCHEMA_INVALID")
                    errors.extend(s_errs[:5])
                    continue
                hid = str(r_data.get("hid") or "")
                req = live_handoffs.get(hid)
                if req is None:
                    error_codes.append("SCHEMA_INVALID")
                    errors.append(f"{resp_file.name}: missing request handoff for {hid}")
                else:
                    responded_hids.add(hid)
                    if req.get("type") == "barrier":
                        req_wps = (req.get("barrier") or {}).get("required_wps", {})
                        for ag, wp_ids in req_wps.items():
                            for wp_id in wp_ids:
                                if wp_status_by_id.get(wp_id) != "DONE":
                                    error_codes.append("BARRIER_NOT_READY")
                                    errors.append(f"{resp_file.name}: BARRIER_NOT_READY ({ag}/{wp_id})")
                        arrivals = sorted(barrier_arrivals.get(hid, []), key=lambda item: item[0])
                        if len(arrivals) >= 2:
                            expected_closer = (
                                req["barrier"]["integrator"]
                                if arrivals[-1][0] == arrivals[-2][0]
                                else arrivals[-1][1]
                            )
                            if r_data.get("responder") != expected_closer:
                                error_codes.append("WRONG_RESPONDER")
                                errors.append(f"{resp_file.name}: responder != closer {expected_closer}")
                    else:
                        if r_data.get("responder") == req.get("from"):
                            error_codes.append("UNILATERAL_ACCEPT_FORBIDDEN")
                            errors.append(f"{resp_file.name}: responder == from")
                        if req.get("to") is not None and r_data.get("responder") != req.get("to"):
                            error_codes.append("WRONG_RESPONDER")
                            errors.append(f"{resp_file.name}: responder != to")
                checked_files += _check_hashed_refs_strict(
                    ws,
                    r_data.get("refs", []),
                    r_data.get("ref_hashes", {}),
                    label=resp_file.name,
                    hid=hid,
                    require_all_file_refs_hashed=False,
                    error_codes=error_codes,
                    errors=errors,
                    stale_hids=stale_hids,
                )

    open_barrier_closing = [
        hid
        for hid, h in live_handoffs.items()
        if h.get("status") == "OPEN" and h.get("type") in ("barrier", "closing") and hid not in responded_hids
    ]
    if len(open_barrier_closing) > 1:
        error_codes.append("DUP_OPEN_CONFLICT")
        errors.append(f"multiple open barrier/closing handoffs: {open_barrier_closing}")

    error_codes = _dedup_list(error_codes)
    stale_hids = _dedup_list(stale_hids)
    return ProtocolGateResult(
        ok=len(error_codes) == 0,
        has_protocol_files=True,
        error_codes=error_codes,
        errors=[_sanitize_error(e) for e in errors[:20]],
        stale_hids=stale_hids,
        checked_files=checked_files,
        checked_at=checked_at,
    )


# ---------------------------------------------------------------------------
# Single-Writer Ownership Manifest Resolution (P0-7 + v1.2 patch #5)
# ---------------------------------------------------------------------------


@dataclass
class _OwnershipRule:
    pattern: str                  # normalized relative posix pattern
    owner: str | None             # "xiaoqi" | "xiaoyu" | None
    writable: bool                # False for mode == "immutable"
    specificity: int              # higher beats lower
    exclude_suffix: str = ""      # e.g. ".resp.json" excluded from H-<from>-*


def _load_ownership_manifest(workspace_dir: Path) -> tuple[dict[str, Any] | None, bool]:
    """Return `(manifest_dict, manifest_exists)`.

    - `(None, False)` -> no manifest file exists (legacy room-wide scope applies).
    - `(None, True)`  -> manifest exists but is symlink/corrupt/invalid (fail-closed!).
    - `(dict, True)`  -> valid manifest loaded.
    """
    ws = Path(workspace_dir)
    if not ws.exists() or _is_link_or_junction(ws) or not ws.is_dir():
        return None, False
    mpath = ws / "ownership_manifest.json"
    if not mpath.exists() and not _is_link_or_junction(mpath):
        return None, False
    if _is_link_or_junction(mpath) or not mpath.is_file():
        return None, True
    try:
        data = json.loads(mpath.read_text(encoding="utf-8"))
    except Exception:
        return None, True
    if not isinstance(data, dict) or not isinstance(data.get("paths"), list):
        return None, True
    if data.get("single_writer") is not True or data.get("lease_enabled") is not False:
        return None, True
    return data, True


def _board_deliverable_outputs(workspace_dir: Path, agent: str) -> list[str]:
    board_path = workspace_dir / "board" / f"{agent}.json"
    if _is_link_or_junction(board_path) or not board_path.is_file():
        return []
    try:
        data = json.loads(board_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, dict) or data.get("agent") != agent:
        return []
    outputs: list[str] = []
    for wp in data.get("wps", []):
        if not isinstance(wp, dict) or wp.get("owner") != agent:
            continue
        for out in wp.get("outputs", []):
            norm = _normalize_rel_posix(out)
            if norm and norm.startswith("deliverables/"):
                outputs.append(norm)
    return _dedup_list(outputs)


def _pattern_specificity(pattern: str) -> int:
    if pattern.endswith("/**"):
        return 100 + len(pattern)
    if "*" in pattern or "?" in pattern:
        bonus = 50 if pattern.endswith(".resp.json") else 0
        return 200 + bonus + len(pattern)
    return 400 + len(pattern)


def _compile_ownership_rules(
    workspace_dir: Path,
    manifest: dict[str, Any],
    *,
    closer: str | None = None,
    integrator: str | None = None,
) -> list[_OwnershipRule]:
    default_integrator = str(manifest.get("integrator") or "").strip()
    resolved_integrator = integrator if integrator in AGENTS else (default_integrator if default_integrator in AGENTS else None)
    resolved_closer = closer if closer in AGENTS else resolved_integrator

    rules: list[_OwnershipRule] = []
    for entry in manifest.get("paths", []):
        if not isinstance(entry, dict):
            continue
        raw_pat = str(entry.get("pattern") or "").strip()
        raw_owner = str(entry.get("owner") or "").strip()
        raw_mode = str(entry.get("mode") or "").strip().lower()
        writable = raw_mode in ("single-writer", "append-only")
        if raw_mode == "immutable":
            writable = False

        # Validate pattern safety (allowing controlled glob characters * / ? in path)
        norm_pat = _normalize_rel_posix(raw_pat)
        if not norm_pat:
            continue

        if raw_owner in AGENTS:
            rules.append(_OwnershipRule(norm_pat, raw_owner, writable, _pattern_specificity(norm_pat)))
        elif raw_owner == "from" and "<from>" in norm_pat:
            for ag in AGENTS:
                expanded = norm_pat.replace("<from>", ag)
                # H-<from>-* must NEVER match *.resp.json (which belongs to responder `to`).
                rules.append(
                    _OwnershipRule(
                        expanded,
                        ag,
                        writable,
                        _pattern_specificity(expanded),
                        exclude_suffix=".resp.json",
                    )
                )
        elif raw_owner == "to" and "<from>" in norm_pat:
            for ag in AGENTS:
                # Each agent writes `.resp.json` ONLY for handoffs initiated by the OTHER agent.
                expanded = norm_pat.replace("<from>", _other_agent(ag))
                rules.append(_OwnershipRule(expanded, ag, writable, _pattern_specificity(expanded)))
        elif raw_owner.lower().startswith("barrier closer"):
            # Exclusive single owner: closer if known, else integrator (NEVER both!).
            rules.append(
                _OwnershipRule(
                    norm_pat,
                    resolved_closer,
                    writable and (resolved_closer in AGENTS),
                    _pattern_specificity(norm_pat),
                )
            )
        elif "wp owner" in raw_owner.lower():
            # Fail-closed: only grant explicit deliverable outputs registered in board/<agent>.json.
            for ag in AGENTS:
                for out_rel in _board_deliverable_outputs(workspace_dir, ag):
                    rules.append(_OwnershipRule(out_rel, ag, writable, _pattern_specificity(out_rel)))
        else:
            # Unknown owner expression -> fail-closed read-only rule.
            rules.append(_OwnershipRule(norm_pat, None, False, _pattern_specificity(norm_pat)))

    return rules


def _writable_patterns_overlap(pat_a: str, excl_a: str, pat_b: str, excl_b: str) -> bool:
    """Return True if two writable compiled rules targeting different owners overlap."""
    if pat_a == pat_b and excl_a == excl_b:
        return True
    if pat_a.endswith("/**"):
        prefix = pat_a[:-3].rstrip("/")
        if pat_b == prefix or pat_b.startswith(prefix + "/"):
            return True
    if pat_b.endswith("/**"):
        prefix = pat_b[:-3].rstrip("/")
        if pat_a == prefix or pat_a.startswith(prefix + "/"):
            return True
    return False


def validate_ownership_manifest(workspace_dir: Path) -> ProtocolGateResult:
    """Read-only fail-closed validator for `ownership_manifest.json` (T-20261227-12).

    - Missing workspace or missing `ownership_manifest.json` returns `ok=True, has_protocol_files=False`.
    - Present manifest validates symlink safety, JSON syntax, `single_writer=true`,
      `lease_enabled=false`, valid `mode` (`single-writer` / `append-only` / `immutable`),
      valid `owner` expressions (`AGENTS`, `from`, `to`, `Barrier Closer*`, `WP owner`),
      safe normalized relative patterns, and zero cross-owner writable rule conflicts.
    """
    ws = Path(workspace_dir)
    checked_at = now_iso()
    if not ws.exists() and not _is_link_or_junction(ws):
        return ProtocolGateResult(ok=True, has_protocol_files=False, checked_at=checked_at)
    if _is_link_or_junction(ws) or not ws.is_dir():
        return ProtocolGateResult(
            ok=False,
            has_protocol_files=True,
            error_codes=["PATH_UNSAFE"],
            errors=["workspace directory is a symlink/junction or not a directory"],
            checked_at=checked_at,
        )

    mpath = ws / "ownership_manifest.json"
    if not mpath.exists() and not _is_link_or_junction(mpath):
        return ProtocolGateResult(ok=True, has_protocol_files=False, checked_at=checked_at)
    if _is_link_or_junction(mpath) or not mpath.is_file():
        return ProtocolGateResult(
            ok=False,
            has_protocol_files=True,
            error_codes=["PATH_UNSAFE"],
            errors=["ownership_manifest.json is a symlink/junction or not a regular file"],
            checked_at=checked_at,
        )

    try:
        data = json.loads(mpath.read_text(encoding="utf-8"))
    except Exception as exc:
        return ProtocolGateResult(
            ok=False,
            has_protocol_files=True,
            error_codes=["SCHEMA_INVALID"],
            errors=[f"ownership_manifest.json malformed JSON ({_sanitize_error(str(exc), 100)})"],
            checked_files=1,
            checked_at=checked_at,
        )

    error_codes: list[str] = []
    errors: list[str] = []

    if not isinstance(data, dict):
        return ProtocolGateResult(
            ok=False,
            has_protocol_files=True,
            error_codes=["SCHEMA_INVALID"],
            errors=["ownership_manifest.json root must be a JSON object"],
            checked_files=1,
            checked_at=checked_at,
        )

    if data.get("single_writer") is not True or data.get("lease_enabled") is not False:
        error_codes.append("SCHEMA_INVALID")
        errors.append("ownership_manifest.json must enforce single_writer=true and lease_enabled=false")

    raw_integrator = data.get("integrator")
    if raw_integrator is not None and raw_integrator != "":
        if not isinstance(raw_integrator, str) or raw_integrator.strip() not in AGENTS:
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"ownership_manifest.json integrator must be in {AGENTS}")

    raw_paths = data.get("paths")
    if not isinstance(raw_paths, list):
        error_codes.append("SCHEMA_INVALID")
        errors.append("ownership_manifest.json paths must be a list")
        return ProtocolGateResult(
            ok=False,
            has_protocol_files=True,
            error_codes=_dedup_list(error_codes),
            errors=[_sanitize_error(e) for e in errors[:20]],
            checked_files=1,
            checked_at=checked_at,
        )

    valid_modes = {"single-writer", "append-only", "immutable"}
    for idx, entry in enumerate(raw_paths):
        label = f"ownership_manifest.json:paths[{idx}]"
        if not isinstance(entry, dict):
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"{label}: entry must be an object")
            continue
        raw_pat = entry.get("pattern")
        if not isinstance(raw_pat, str) or not raw_pat.strip():
            error_codes.append("PATH_UNSAFE")
            errors.append(f"{label}: missing or invalid pattern")
            continue
        norm_pat = _normalize_rel_posix(raw_pat)
        if norm_pat is None:
            error_codes.append("PATH_UNSAFE")
            errors.append(f"{label}: unsafe pattern {raw_pat!r}")
            continue
        # Verify concrete path prefix (before any glob or <from>) has no symlink/junction escape.
        concrete_parts: list[str] = []
        for part in norm_pat.split("/"):
            if "*" in part or "?" in part or "<from>" in part:
                break
            concrete_parts.append(part)
        if concrete_parts:
            _resolved, resolve_err = _safe_resolve_under_workspace(ws, "/".join(concrete_parts))
            if resolve_err:
                error_codes.append("PATH_UNSAFE")
                errors.append(f"{label}: {resolve_err}")

        raw_mode = str(entry.get("mode") or "").strip().lower()
        if raw_mode not in valid_modes:
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"{label}: unsupported mode {entry.get('mode')!r}")
            continue

        raw_owner = str(entry.get("owner") or "").strip()
        if not raw_owner:
            error_codes.append("SCHEMA_INVALID")
            errors.append(f"{label}: missing owner")
            continue

        owner_lower = raw_owner.lower()
        if raw_mode == "immutable":
            continue
        if raw_owner in AGENTS:
            continue
        if raw_owner in ("from", "to"):
            if "<from>" not in norm_pat:
                error_codes.append("SCHEMA_INVALID")
                errors.append(f"{label}: owner={raw_owner!r} requires '<from>' placeholder in pattern")
            continue
        if owner_lower.startswith("barrier closer"):
            continue
        if "wp owner" in owner_lower:
            continue
        error_codes.append("SCHEMA_INVALID")
        errors.append(f"{label}: unsupported writable owner expression {raw_owner!r}")

    if not error_codes:
        # Compile expanded rules using manifest integrator (or default xiaoqi for dynamic closer slot)
        # so from/to/AGENTS/Barrier Closer/WP owner are checked consistently without false positives.
        eff_integrator = (
            raw_integrator.strip()
            if isinstance(raw_integrator, str) and raw_integrator.strip() in AGENTS
            else "xiaoqi"
        )
        rules = _compile_ownership_rules(ws, data, closer=None, integrator=eff_integrator)
        writable_rules = [r for r in rules if r.writable and r.owner in AGENTS]
        for i, ra in enumerate(writable_rules):
            for rb in writable_rules[i + 1 :]:
                if ra.owner == rb.owner:
                    continue
                if _writable_patterns_overlap(ra.pattern, ra.exclude_suffix, rb.pattern, rb.exclude_suffix):
                    error_codes.append("CONFLICT")
                    errors.append(
                        f"writable ownership conflict between {ra.owner} ({ra.pattern}) and {rb.owner} ({rb.pattern})"
                    )

    error_codes = _dedup_list(error_codes)
    return ProtocolGateResult(
        ok=len(error_codes) == 0,
        has_protocol_files=True,
        error_codes=error_codes,
        errors=[_sanitize_error(e) for e in errors[:20]],
        stale_hids=[],
        checked_files=1,
        checked_at=checked_at,
    )


def _rule_matches(rule: _OwnershipRule, norm_rel: str) -> bool:
    if rule.exclude_suffix and norm_rel.endswith(rule.exclude_suffix):
        return False
    if rule.pattern.endswith("/**"):
        prefix = rule.pattern[:-3].rstrip("/")
        return norm_rel == prefix or norm_rel.startswith(prefix + "/")
    if "*" in rule.pattern or "?" in rule.pattern:
        # Match directory part exactly and glob filename/pattern cleanly.
        if "/" in rule.pattern:
            r_dir, r_name = rule.pattern.rsplit("/", 1)
            if "/" not in norm_rel:
                return False
            p_dir, p_name = norm_rel.rsplit("/", 1)
            return p_dir == r_dir and fnmatch.fnmatchcase(p_name, r_name)
        return "/" not in norm_rel and fnmatch.fnmatchcase(norm_rel, rule.pattern)
    return norm_rel == rule.pattern


def is_path_owned_by_agent(
    workspace_dir: Path,
    rel_path: str,
    agent: str,
    *,
    closer: str | None = None,
    integrator: str | None = None,
) -> bool:
    """Return True iff `rel_path` is writable by `agent` under `ownership_manifest.json`."""
    if agent not in AGENTS:
        return False
    norm_rel = _normalize_rel_posix(rel_path)
    if norm_rel is None:
        return False
    manifest, exists = _load_ownership_manifest(workspace_dir)
    if not exists:
        return True
    if manifest is None:
        return False
    rules = _compile_ownership_rules(workspace_dir, manifest, closer=closer, integrator=integrator)
    matched = [r for r in rules if _rule_matches(r, norm_rel)]
    if not matched:
        return False
    matched.sort(key=lambda r: r.specificity, reverse=True)
    winner = matched[0]
    return bool(winner.writable and winner.owner == agent)


def resolve_agent_ownership_paths(
    workspace_dir: Path,
    agent: str,
    *,
    closer: str | None = None,
    integrator: str | None = None,
) -> list[str] | None:
    """Resolve writable relative patterns owned by `agent` from `ownership_manifest.json`.

    Returns:
      - `None` if `ownership_manifest.json` does not exist (legacy room scope unchanged).
      - `[]`   if manifest is corrupt/unsafe or agent has zero writable entries (fail-closed).
      - sorted list of normalized relative patterns otherwise.
    """
    manifest, exists = _load_ownership_manifest(workspace_dir)
    if not exists:
        return None
    if manifest is None or agent not in AGENTS:
        return []

    rules = _compile_ownership_rules(workspace_dir, manifest, closer=closer, integrator=integrator)
    owned: list[str] = []
    for r in rules:
        if not r.writable or r.owner != agent:
            continue
        pat = r.pattern
        # Make exclusion of *.resp.json explicit in returned pattern when pattern is H-<agent>-*
        if r.exclude_suffix == ".resp.json" and pat.endswith("*"):
            pat = pat + ".json"
            # Note: callers using `is_path_owned_by_agent` enforce `.resp.json` exclusion strictly.
        owned.append(pat)
    return sorted(_dedup_list(owned))


def _path_is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def intersect_manifest_with_write_scope(
    workspace_dir: Path,
    owner_approved_scope: list[str],
    agent: str,
    *,
    closer: str | None = None,
    integrator: str | None = None,
) -> list[str]:
    """Intersect owner-approved absolute workspace scopes with `ownership_manifest.json`.

    Strictly shrink-only:
      - No manifest -> returns normalized `owner_approved_scope` unchanged.
      - Corrupt manifest / empty intersection -> returns `[]` (fail-closed to read_only).
      - Recursive dir (`scripts/**`) -> `<ws>/scripts` (or narrower approved child).
      - Exact file (`board/xiaoqi.json`) -> `<ws>/board/xiaoqi.json`.
      - Prefix/filename glob (`evidence/xiaoqi_*`) -> exact absolute glob `<ws>/evidence/xiaoqi_*`
        ONLY when `<ws>/evidence` is inside `owner_approved_scope` (NEVER widens to parent dir!).
    """
    ws = Path(workspace_dir)
    if not ws.exists() or _is_link_or_junction(ws) or not ws.is_dir():
        return []
    ws_resolved = ws.resolve()

    owned_patterns = resolve_agent_ownership_paths(
        ws_resolved, agent, closer=closer, integrator=integrator
    )
    if owned_patterns is None:
        return list(owner_approved_scope)
    if not owned_patterns or not owner_approved_scope:
        return []

    approved_paths: list[Path] = []
    for raw in owner_approved_scope:
        if not isinstance(raw, str) or not raw.strip():
            continue
        p = Path(raw.strip())
        if not p.is_absolute():
            p = ws_resolved / p
        try:
            resolved = p.resolve()
            rel = resolved.relative_to(ws_resolved)
        except Exception:
            continue
        if any(_is_blacklisted_part(part) for part in rel.parts):
            continue
        if _is_link_or_junction(resolved):
            continue
        approved_paths.append(resolved)
    if not approved_paths:
        return []

    manifest, _ = _load_ownership_manifest(ws_resolved)
    rules = _compile_ownership_rules(ws_resolved, manifest or {}, closer=closer, integrator=integrator)
    writable_rules = [r for r in rules if r.writable and r.owner == agent]

    out: list[str] = []
    for r in writable_rules:
        pat = r.pattern
        if pat.endswith("/**"):
            dir_rel = pat[:-3].rstrip("/")
            target_dir, err = _safe_resolve_under_workspace(ws_resolved, dir_rel)
            if err or target_dir is None:
                continue
            for app in approved_paths:
                if _path_is_within(target_dir, app):
                    out.append(str(target_dir))
                elif _path_is_within(app, target_dir):
                    out.append(str(app))
        elif "*" in pat or "?" in pat:
            parent_rel = pat.rsplit("/", 1)[0] if "/" in pat else ""
            fname_pat = pat.rsplit("/", 1)[1] if "/" in pat else pat
            if parent_rel:
                parent_dir, err = _safe_resolve_under_workspace(ws_resolved, parent_rel)
                if err or parent_dir is None:
                    continue
            else:
                parent_dir = ws_resolved
            for app in approved_paths:
                if _path_is_within(parent_dir, app):
                    # Emit exact absolute prefix glob (NEVER widen to parent_dir!).
                    out.append(f"{parent_dir}{os.sep}{fname_pat}")
                elif app.parent == parent_dir and fnmatch.fnmatchcase(app.name, fname_pat):
                    if not (r.exclude_suffix and app.name.endswith(r.exclude_suffix)):
                        out.append(str(app))
        else:
            target_file, err = _safe_resolve_under_workspace(ws_resolved, pat)
            if err or target_file is None:
                continue
            for app in approved_paths:
                if _path_is_within(target_file, app):
                    out.append(str(target_file))

    return sorted(_dedup_list(out))


# ---------------------------------------------------------------------------
# Fixture Replay Verifier (self-contained for regression testing)
# ---------------------------------------------------------------------------


class FixtureReplayResult:
    def __init__(
        self,
        fixture_id: str,
        ok: bool,
        error_codes: list[str],
        details: list[str],
        handoffs: dict[str, dict[str, Any]],
        messages: list[dict[str, Any]],
    ) -> None:
        self.fixture_id = fixture_id
        self.ok = ok
        self.error_codes = error_codes
        self.details = details
        self.handoffs = handoffs
        self.messages = messages


def _record_message(
    messages: list[dict[str, Any]],
    msg_index: dict[str, dict[str, Any]],
    msg_ref: str,
    kind: str,
    reply_to_msg_ref: str | None = None,
) -> None:
    entry: dict[str, Any] = {"msg_ref": msg_ref, "kind": kind}
    if reply_to_msg_ref is not None:
        entry["reply_to_msg_ref"] = reply_to_msg_ref
    messages.append(entry)
    msg_index[msg_ref] = entry


def _resolve_barrier_arrival(
    handoff: dict[str, Any],
    actor: str,
    wps: dict[str, dict[str, Any]],
    arrivals: dict[str, list[str]],
    tie: bool = False,
) -> None:
    if handoff.get("type") != "barrier" or handoff.get("status") != "OPEN":
        return
    barrier = handoff.get("barrier") or {}
    req_map: dict[str, list[str]] = barrier.get("required_wps", {})
    if actor not in req_map:
        return
    if not all(wps.get(wp_id, {}).get("status") == "DONE" for wp_id in req_map[actor]):
        return
    hid = handoff["hid"]
    arrived = arrivals.setdefault(hid, [])
    if actor not in arrived:
        arrived.append(actor)
    required_agents = [ag for ag, wp_list in req_map.items() if wp_list]
    if all(ag in arrived for ag in required_agents) and handoff.get("to") is None:
        closer = barrier["integrator"] if tie else actor
        handoff["to"] = closer
        handoff["_barrier_closer"] = closer


class _FixtureEngine:
    def __init__(self, fixture: dict[str, Any], registry: dict[str, dict[str, Any]]) -> None:
        self.fixture = fixture
        self.registry = registry
        self.artifacts: dict[str, str] = copy.deepcopy(fixture.get("artifacts", {}))
        self.wps: dict[str, dict[str, Any]] = {
            wp["id"]: copy.deepcopy(wp) for wp in fixture.get("initial", {}).get("wps", [])
        }
        self.handoffs: dict[str, dict[str, Any]] = {}
        self.used_hids: set[str] = set()
        self.active_msg_ref: dict[str, str] = {}
        self.messages: list[dict[str, Any]] = []
        self.msg_index: dict[str, dict[str, Any]] = {}
        self.barrier_arrivals: dict[str, list[str]] = {}
        self.error_codes: list[str] = []
        self.details: list[str] = []

        for h in fixture.get("initial", {}).get("handoffs", []):
            self.handoffs[h["hid"]] = copy.deepcopy(h)
            self.used_hids.add(h["hid"])

    def _fail(self, code: str, detail: str) -> None:
        self.error_codes.append(code)
        self.details.append(detail)

    def step_open_handoff(self, step: dict[str, Any]) -> None:
        actor = step["actor"]
        rec = copy.deepcopy(step["record"])
        msg = step["message"]
        msg_ref = step["msg_ref"]
        hid = rec.get("hid", "")

        s_errs = validate_against_schema(rec, self.registry["handoff.schema.json"], self.registry)
        if s_errs:
            self._fail("SCHEMA_INVALID", "; ".join(s_errs))
            return
        if actor != rec["from"] or not hid.startswith(f"H-{actor}-"):
            self._fail("INVALID_TRANSITION", f"actor {actor} cannot open handoff {hid}")
            return
        if rec["type"] in ("directed", "closing") and rec["from"] == rec["to"]:
            self._fail("UNILATERAL_ACCEPT_FORBIDDEN", f"{hid} {rec['type']} cannot set to == from")
            return
        if hid in self.used_hids:
            self._fail("ID_REUSE", f"handoff id {hid} reused")
            return
        if rec["status"] != "OPEN" or rec["revision"] != 1:
            self._fail("INVALID_TRANSITION", f"{hid} must open at revision 1 with status OPEN")
            return
        if rec["type"] == "closing" and msg.get("kind") != "ready_to_finish":
            self._fail("CLOSING_REQUIRES_READY_TO_FINISH", f"{hid} closing must use ready_to_finish")
            return
        if rec["type"] != "closing" and msg.get("kind") != "proposal":
            self._fail("INVALID_TRANSITION", f"{hid} open must use proposal")
            return
        for existing in self.handoffs.values():
            if existing["status"] != "OPEN":
                continue
            if rec["type"] == "directed" and existing["type"] == "directed":
                if (
                    existing["from"] == rec["from"]
                    and existing["to"] == rec["to"]
                    and existing.get("wp_id") == rec.get("wp_id")
                ):
                    self._fail("DUP_OPEN_CONFLICT", f"duplicate OPEN directed handoff on {rec.get('wp_id')}")
                    return
            elif rec["type"] in ("barrier", "closing") and existing["type"] in ("barrier", "closing"):
                self._fail("DUP_OPEN_CONFLICT", f"concurrent OPEN barrier/closing conflict with {existing['hid']}")
                return

        rec.setdefault("reject_counts", {"defect": 0, "dispute": 0})
        rec["_consecutive_dispute"] = 0
        self.handoffs[hid] = rec
        self.used_hids.add(hid)
        _record_message(self.messages, self.msg_index, msg_ref, msg["kind"])
        self.active_msg_ref[hid] = msg_ref

    def step_revise_handoff(self, step: dict[str, Any]) -> None:
        actor = step["actor"]
        rec = copy.deepcopy(step["record"])
        msg = step["message"]
        msg_ref = step["msg_ref"]
        reply_to = step.get("reply_to_msg_ref")
        hid = rec.get("hid", "")

        s_errs = validate_against_schema(rec, self.registry["handoff.schema.json"], self.registry)
        if s_errs:
            self._fail("SCHEMA_INVALID", "; ".join(s_errs))
            return
        prev = self.handoffs.get(hid)
        if prev is None or actor != prev["from"] or prev["status"] not in ("REJECTED", "STALE"):
            self._fail("INVALID_TRANSITION", f"{hid} cannot be revised by {actor}")
            return
        if rec["revision"] != prev["revision"] + 1:
            self._fail("REVISION_MISMATCH", f"{hid} expected rev {prev['revision'] + 1}")
            return
        if rec["status"] != "OPEN":
            self._fail("INVALID_TRANSITION", f"{hid} revised status must be OPEN")
            return
        if rec["type"] == "closing" and msg.get("kind") != "ready_to_finish":
            self._fail("CLOSING_REQUIRES_READY_TO_FINISH", f"{hid} closing revision must use ready_to_finish")
            return

        rec["reject_counts"] = copy.deepcopy(prev.get("reject_counts", {"defect": 0, "dispute": 0}))
        rec["_consecutive_dispute"] = prev.get("_consecutive_dispute", 0)
        if "_barrier_closer" in prev:
            rec["_barrier_closer"] = prev["_barrier_closer"]
        self.handoffs[hid] = rec
        _record_message(self.messages, self.msg_index, msg_ref, msg["kind"], reply_to)
        self.active_msg_ref[hid] = msg_ref

    def step_modify_artifact(self, step: dict[str, Any]) -> None:
        path = step["path"]
        new_hash = step["new_hash"]
        self.artifacts[path] = new_hash
        for handoff in self.handoffs.values():
            if handoff["status"] != "OPEN":
                continue
            ref_hashes = handoff.get("ref_hashes", {})
            if path in ref_hashes and ref_hashes[path] != new_hash:
                handoff["status"] = "STALE"

    def step_set_wp_status(self, step: dict[str, Any]) -> None:
        actor = step["actor"]
        wp_id = step["wp_id"]
        wp = self.wps.get(wp_id)
        if wp is None:
            self._fail("INVALID_TRANSITION", f"unknown WP {wp_id}")
            return
        if wp["owner"] != actor:
            self._fail("WRONG_RESPONDER", f"{actor} does not own {wp_id}")
            return
        wp["status"] = step["status"]
        if "evidence_refs" in step:
            wp["evidence_refs"] = list(step["evidence_refs"])
        for handoff in self.handoffs.values():
            _resolve_barrier_arrival(handoff, actor, self.wps, self.barrier_arrivals, tie=bool(step.get("tie", False)))

    def step_respond_handoff(self, step: dict[str, Any]) -> None:
        actor = step["actor"]
        rec = copy.deepcopy(step["record"])
        msg = step["message"]
        msg_ref = step["msg_ref"]
        reply_to = step.get("reply_to_msg_ref")
        hid = rec.get("hid", "")

        handoff = self.handoffs.get(hid)
        if handoff is None:
            self._fail("INVALID_TRANSITION", f"unknown handoff {hid}")
            return
        decision = rec.get("decision")
        if decision == "REJECT":
            if not (rec.get("blocking_items") or []) or not rec.get("counter_proposal") or not rec.get("next_check"):
                self._fail("EMPTY_REJECT", f"{hid} reject missing required fields")
                return
            rc = rec.get("reason_code")
            rcls = rec.get("reason_class")
            if (rc in DEFECT_CODES and rcls != "defect") or (rc in DISPUTE_CODES and rcls != "dispute"):
                self._fail("REASON_CLASS_MISMATCH", f"{hid} reason_code {rc} mismatches class {rcls}")
                return
        s_errs = validate_against_schema(rec, self.registry["handoff_response.schema.json"], self.registry)
        if s_errs:
            self._fail("SCHEMA_INVALID", "; ".join(s_errs))
            return
        if actor == handoff["from"] and handoff.get("to") != actor:
            self._fail("UNILATERAL_ACCEPT_FORBIDDEN", f"initiator {actor} cannot self-respond to {hid}")
            return
        if handoff["type"] == "barrier" and handoff.get("to") is None:
            self._fail("BARRIER_NOT_READY", f"barrier {hid} not ready")
            return
        if actor != handoff.get("to") or rec.get("responder") != actor:
            self._fail("WRONG_RESPONDER", f"expected responder {handoff.get('to')}")
            return
        if decision == "ACCEPT":
            hashes_ok = all(self.artifacts.get(p) == h for p, h in handoff.get("ref_hashes", {}).items())
            if handoff["status"] == "STALE" or not hashes_ok:
                handoff["status"] = "STALE"
                self._fail("STALE_REF", f"{hid} ref_hashes mismatch or already STALE")
                return
        if handoff["status"] != "OPEN":
            self._fail("INVALID_TRANSITION", f"{hid} status={handoff['status']}")
            return
        if rec["revision"] != handoff["revision"]:
            self._fail("REVISION_MISMATCH", f"{hid} rev mismatch")
            return
        if reply_to != self.active_msg_ref.get(hid):
            self._fail("INVALID_TRANSITION", f"{hid} reply_to mismatch")
            return
        if decision == "ACCEPT":
            if handoff["type"] == "closing":
                if self.msg_index.get(reply_to, {}).get("kind") != "ready_to_finish":
                    self._fail("CLOSING_REQUIRES_READY_TO_FINISH", f"{hid} target not ready_to_finish")
                    return
                if msg.get("kind") != "approved_done":
                    self._fail("MISSING_APPROVED_DONE", f"{hid} closing ACCEPT must use approved_done")
                    return
                handoff["status"] = "APPROVED_DONE"
            else:
                if msg.get("kind") != "review":
                    self._fail("INVALID_TRANSITION", f"{hid} ACCEPT must use review")
                    return
                handoff["status"] = "ACCEPTED"
            _record_message(self.messages, self.msg_index, msg_ref, msg["kind"], reply_to)
            return
        if msg.get("kind") != "review":
            self._fail("INVALID_TRANSITION", f"{hid} REJECT must use review")
            return
        counts = handoff.setdefault("reject_counts", {"defect": 0, "dispute": 0})
        if rec["reason_class"] == "defect":
            if counts["defect"] >= DEFECT_BUDGET:
                self._fail("DEFECT_BUDGET_EXCEEDED", f"{hid} defect budget exceeded")
                return
            counts["defect"] += 1
            handoff["_consecutive_dispute"] = 0
        else:
            consec = handoff.get("_consecutive_dispute", 0)
            if consec >= DISPUTE_CONSECUTIVE_BUDGET:
                self._fail("DISPUTE_BUDGET_EXCEEDED", f"{hid} dispute budget exceeded")
                return
            counts["dispute"] += 1
            handoff["_consecutive_dispute"] = consec + 1
        handoff["status"] = "REJECTED"
        _record_message(self.messages, self.msg_index, msg_ref, msg["kind"], reply_to)

    def run(self) -> FixtureReplayResult:
        handlers = {
            "open_handoff": self.step_open_handoff,
            "revise_handoff": self.step_revise_handoff,
            "modify_artifact": self.step_modify_artifact,
            "set_wp_status": self.step_set_wp_status,
            "respond_handoff": self.step_respond_handoff,
        }
        for idx, step in enumerate(self.fixture.get("steps", [])):
            handler = handlers.get(step.get("op"))
            if handler is None:
                self._fail("INVALID_TRANSITION", f"step {idx}: unknown op")
                continue
            handler(step)
        return FixtureReplayResult(
            fixture_id=self.fixture["fixture_id"],
            ok=len(self.error_codes) == 0,
            error_codes=self.error_codes,
            details=self.details,
            handoffs=self.handoffs,
            messages=self.messages,
        )


def check_fixture(fixture_path: Path, registry: dict[str, dict[str, Any]] | None = None) -> tuple[bool, list[str]]:
    """Replay one v0.2 fixture JSON and compare against its `expected` block."""
    reg = registry if registry is not None else load_schemas()
    fixture = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
    result = _FixtureEngine(fixture, reg).run()
    expected = fixture["expected"]
    mismatches: list[str] = []
    if result.ok != expected["ok"]:
        mismatches.append(f"ok={result.ok} != expected {expected['ok']} (errors={result.error_codes})")
    if result.error_codes != expected.get("error_codes", []):
        mismatches.append(f"error_codes={result.error_codes} != expected {expected.get('error_codes', [])}")
    for hid, exp_h in expected.get("final_handoffs", {}).items():
        actual_h = result.handoffs.get(hid)
        if actual_h is None:
            mismatches.append(f"missing final handoff {hid}")
            continue
        for key, exp_val in exp_h.items():
            actual_val = actual_h.get("_barrier_closer") if key == "barrier_closer" else actual_h.get(key)
            if actual_val != exp_val:
                mismatches.append(f"{hid}.{key}={actual_val!r} != expected {exp_val!r}")
    if "messages" in expected and result.messages != expected["messages"]:
        mismatches.append(f"messages={result.messages!r} != expected {expected['messages']!r}")
    return len(mismatches) == 0, mismatches
