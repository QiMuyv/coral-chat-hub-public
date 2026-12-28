"""Unit tests for T-20261227-11 Stage A `backend.protocol_gate` (v0.2 schemas, STALE gate, ownership)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from backend.protocol_gate import (
    SCHEMAS_DIR,
    check_closing_stale_gate,
    check_fixture,
    compute_sha256,
    intersect_manifest_with_write_scope,
    is_path_owned_by_agent,
    load_schemas,
    resolve_agent_ownership_paths,
    validate_room_workspace,
)

R01_WORKSPACE = Path(r"C:\CoralChatHub\rooms\R-20250101-01\workspace")


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _make_closing_handoff(
    hid: str,
    refs: list[str],
    ref_hashes: dict[str, str],
    *,
    status: str = "OPEN",
    revision: int = 1,
) -> dict:
    return {
        "schema_version": "0.2",
        "hid": hid,
        "revision": revision,
        "type": "closing",
        "from": "xiaoyu",
        "to": "xiaoqi",
        "wp_id": None,
        "scope": "结案双签测试",
        "done": ["完成交付"],
        "remaining": ["等待小七复核双签"],
        "request": "finish",
        "refs": refs,
        "ref_hashes": ref_hashes,
        "acceptance": ["全部校验通过"],
        "due_turn": 6,
        "barrier": None,
        "status": status,
        "reject_counts": {"defect": 0, "dispute": 0},
    }


def test_bundled_schemas_and_official_r01_fixtures_and_live_workspace() -> None:
    registry = load_schemas(SCHEMAS_DIR)
    assert len(registry) == 5
    for name in (
        "board.schema.json",
        "handoff.schema.json",
        "handoff_response.schema.json",
        "protocol_event.schema.json",
        "work_package.schema.json",
    ):
        assert name in registry

    if R01_WORKSPACE.is_dir():
        fixture_files = sorted((R01_WORKSPACE / "fixtures").glob("F-*.json"))
        assert len(fixture_files) == 6
        for fp in fixture_files:
            ok, mismatches = check_fixture(fp, registry)
            assert ok, f"{fp.name} failed: {mismatches}"

        live_res = validate_room_workspace(R01_WORKSPACE, require_protocol=True)
        assert live_res.ok is True, f"R-01 live workspace failed: {live_res.errors}"
        assert live_res.has_protocol_files is True
        assert live_res.checked_files > 0


def test_missing_or_plain_workspace_does_not_create_dirs_and_passes(tmp_path: Path) -> None:
    nonexistent = tmp_path / "does_not_exist"
    res = validate_room_workspace(nonexistent)
    assert res.ok is True and res.has_protocol_files is False
    assert not nonexistent.exists()

    plain = tmp_path / "plain_ws"
    plain.mkdir()
    (plain / "notes.txt").write_text("hello", encoding="utf-8")
    res_plain = validate_room_workspace(plain)
    assert res_plain.ok is True and res_plain.has_protocol_files is False
    stale_plain = check_closing_stale_gate(plain)
    assert stale_plain.ok is True and stale_plain.has_protocol_files is False


def test_closing_stale_gate_detects_tamper_stale_bypass_missing_and_path_escapes(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    doc = ws / "deliverables" / "out.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("v1 deliverable\n", encoding="utf-8")
    digest_v1 = compute_sha256(doc)

    # 1. Happy path (canonical lowercase sha256 hex required by handoff.schema.json)
    h_path = ws / "handoffs" / "H-xiaoyu-002.json"
    _write_json(
        h_path,
        _make_closing_handoff("H-xiaoyu-002", ["deliverables/out.md"], {"deliverables/out.md": digest_v1}),
    )
    res_ok = check_closing_stale_gate(ws)
    assert res_ok.ok is True and res_ok.checked_files == 1 and res_ok.stale_hids == []

    # 1b. Uppercase hex fails schema strictly
    _write_json(
        h_path,
        _make_closing_handoff("H-xiaoyu-002", ["deliverables/out.md"], {"deliverables/out.md": digest_v1.upper().replace("SHA256:", "sha256:")}),
    )
    res_upper = check_closing_stale_gate(ws)
    assert res_upper.ok is False and "SCHEMA_INVALID" in res_upper.error_codes
    _write_json(
        h_path,
        _make_closing_handoff("H-xiaoyu-002", ["deliverables/out.md"], {"deliverables/out.md": digest_v1}),
    )

    # 2. Tamper file after closing -> STALE_REF, and handoff file on disk stays untouched (read-only)!
    before_bytes = h_path.read_bytes()
    doc.write_text("v2 sneaky edit\n", encoding="utf-8")
    res_stale = check_closing_stale_gate(ws)
    assert res_stale.ok is False
    assert "STALE_REF" in res_stale.error_codes
    assert "H-xiaoyu-002" in res_stale.stale_hids
    assert h_path.read_bytes() == before_bytes

    # 3. Already-STALE closing with no newer OPEN closing MUST NOT bypass the gate!
    _write_json(
        h_path,
        _make_closing_handoff("H-xiaoyu-002", ["deliverables/out.md"], {"deliverables/out.md": compute_sha256(doc)}, status="STALE"),
    )
    res_bypass = check_closing_stale_gate(ws)
    assert res_bypass.ok is False and "STALE_REF" in res_bypass.error_codes

    # 4. File ref missing from ref_hashes -> EVIDENCE_MISSING
    _write_json(h_path, _make_closing_handoff("H-xiaoyu-002", ["deliverables/out.md"], {}))
    res_missing_hash = check_closing_stale_gate(ws)
    assert res_missing_hash.ok is False and "EVIDENCE_MISSING" in res_missing_hash.error_codes

    # 5. Path traversal & blacklisted segment -> PATH_UNSAFE
    _write_json(
        h_path,
        _make_closing_handoff(
            "H-xiaoyu-002",
            ["../outside.txt", ".env"],
            {"../outside.txt": digest_v1, ".env": digest_v1},
        ),
    )
    res_escape = check_closing_stale_gate(ws)
    assert res_escape.ok is False and "PATH_UNSAFE" in res_escape.error_codes

    # 6. Malformed JSON -> SCHEMA_INVALID
    h_path.write_text("{broken json", encoding="utf-8")
    res_bad = check_closing_stale_gate(ws)
    assert res_bad.ok is False and "SCHEMA_INVALID" in res_bad.error_codes

    # 7. Windows junction inside handoffs/ -> PATH_UNSAFE
    if os.name == "nt":
        import _winapi

        h_path.unlink()
        outside = tmp_path / "outside_dir"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret", encoding="utf-8")
        junc = ws / "handoffs" / "junc_dir"
        _winapi.CreateJunction(str(outside), str(junc))
        _write_json(
            h_path,
            _make_closing_handoff(
                "H-xiaoyu-002",
                ["handoffs/junc_dir/secret.txt"],
                {"handoffs/junc_dir/secret.txt": compute_sha256(outside / "secret.txt")},
            ),
        )
        res_junc = check_closing_stale_gate(ws)
        assert res_junc.ok is False and "PATH_UNSAFE" in res_junc.error_codes


def test_ownership_manifest_truth_table_dynamic_closer_and_shrink_only_intersection(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. No manifest -> resolve returns None and intersect preserves owner_approved_scope unchanged
    approved_ws = [str(ws.resolve())]
    assert resolve_agent_ownership_paths(ws, "xiaoqi") is None
    assert intersect_manifest_with_write_scope(ws, approved_ws, "xiaoqi") == approved_ws

    # 2. Self-contained full v0.2 manifest fixture (no dependency on any pre-existing room workspace).
    manifest = {
        "schema_version": "0.2",
        "single_writer": True,
        "lease_enabled": False,
        "integrator": "xiaoqi",
        "paths": [
            {"pattern": "scripts/**", "owner": "xiaoqi", "mode": "single-writer"},
            {"pattern": "tests/**", "owner": "xiaoqi", "mode": "single-writer"},
            {"pattern": "board/xiaoqi.json", "owner": "xiaoqi", "mode": "single-writer"},
            {"pattern": "board/xiaoyu.json", "owner": "xiaoyu", "mode": "single-writer"},
            {"pattern": "evidence/xiaoqi_*", "owner": "xiaoqi", "mode": "single-writer"},
            {"pattern": "evidence/xiaoyu_*", "owner": "xiaoyu", "mode": "single-writer"},
            {"pattern": "evidence/barrier_B-001_report.md", "owner": "Barrier Closer (tie: xiaoqi)", "mode": "single-writer"},
            {"pattern": "handoffs/H-<from>-*", "owner": "from", "mode": "single-writer"},
            {"pattern": "handoffs/H-<from>-*.resp.json", "owner": "to", "mode": "single-writer"},
            {"pattern": "deliverables/**", "owner": "按 WP owner", "mode": "single-writer"},
            {"pattern": "proposal_sync_async_v0.1.md", "owner": "xiaoyu", "mode": "immutable"},
            {"pattern": "review_xiaoqi_sync_async_v0.1.md", "owner": "xiaoyu", "mode": "immutable"},
            {"pattern": "proposal_sync_async_v0.2.md", "owner": "xiaoyu", "mode": "single-writer"},
            {"pattern": "schemas/**", "owner": "xiaoyu", "mode": "single-writer"},
            {"pattern": "fixtures/**", "owner": "xiaoyu", "mode": "single-writer"},
        ],
    }
    (ws / "ownership_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    # Immutable files are NEVER writable by either agent!
    for imm in ("proposal_sync_async_v0.1.md", "review_xiaoqi_sync_async_v0.1.md"):
        assert is_path_owned_by_agent(ws, imm, "xiaoyu") is False
        assert is_path_owned_by_agent(ws, imm, "xiaoqi") is False

    # Single-writer handoff request vs response disambiguation (more-specific .resp.json wins!)
    assert is_path_owned_by_agent(ws, "handoffs/H-xiaoqi-001.json", "xiaoqi") is True
    assert is_path_owned_by_agent(ws, "handoffs/H-xiaoqi-001.json", "xiaoyu") is False
    assert is_path_owned_by_agent(ws, "handoffs/H-xiaoqi-001.resp.json", "xiaoqi") is False
    assert is_path_owned_by_agent(ws, "handoffs/H-xiaoqi-001.resp.json", "xiaoyu") is True
    assert is_path_owned_by_agent(ws, "handoffs/H-xiaoyu-001.json", "xiaoyu") is True
    assert is_path_owned_by_agent(ws, "handoffs/H-xiaoyu-001.resp.json", "xiaoqi") is True
    assert is_path_owned_by_agent(ws, "handoffs/H-xiaoyu-001.resp.json", "xiaoyu") is False

    # Dynamic Barrier Closer: exclusive to ONE agent only!
    assert is_path_owned_by_agent(ws, "evidence/barrier_B-001_report.md", "xiaoyu", closer="xiaoyu") is True
    assert is_path_owned_by_agent(ws, "evidence/barrier_B-001_report.md", "xiaoqi", closer="xiaoyu") is False
    assert is_path_owned_by_agent(ws, "evidence/barrier_B-001_report.md", "xiaoqi", closer=None, integrator="xiaoqi") is True
    assert is_path_owned_by_agent(ws, "evidence/barrier_B-001_report.md", "xiaoyu", closer=None, integrator="xiaoqi") is False

    # deliverables/** fails closed unless registered in board/<agent>.json
    assert is_path_owned_by_agent(ws, "deliverables/unlisted.md", "xiaoqi") is False
    assert is_path_owned_by_agent(ws, "deliverables/unlisted.md", "xiaoyu") is False
    _write_json(
        ws / "board" / "xiaoqi.json",
        {
            "schema_version": "0.2",
            "agent": "xiaoqi",
            "updated_at": "2026-12-27T13:00:00+08:00",
            "wps": [{"id": "WP-9", "owner": "xiaoqi", "outputs": ["deliverables/qi_out.md"]}],
        },
    )
    assert is_path_owned_by_agent(ws, "deliverables/qi_out.md", "xiaoqi") is True
    assert is_path_owned_by_agent(ws, "deliverables/qi_out.md", "xiaoyu") is False

    # intersect_manifest_with_write_scope: strictly shrink-only, NEVER widens prefix globs to parent dir!
    qi_scope = intersect_manifest_with_write_scope(ws, approved_ws, "xiaoqi", closer="xiaoqi")
    yu_scope = intersect_manifest_with_write_scope(ws, approved_ws, "xiaoyu", closer="xiaoqi")
    ev_dir = str((ws / "evidence").resolve())
    assert ev_dir not in qi_scope
    assert ev_dir not in yu_scope
    assert f"{ev_dir}{os.sep}xiaoqi_*" in qi_scope
    assert f"{ev_dir}{os.sep}xiaoyu_*" in yu_scope
    assert str((ws / "evidence" / "barrier_B-001_report.md").resolve()) in qi_scope
    assert str((ws / "evidence" / "barrier_B-001_report.md").resolve()) not in yu_scope
    assert str((ws / "review_xiaoqi_sync_async_v0.1.md").resolve()) not in qi_scope

    # Narrower owner approval (single file inside scripts/) shrinks strictly to that file for xiaoqi, [] for xiaoyu!
    narrow = [str((ws / "scripts" / "validate_protocol.py").resolve())]
    assert intersect_manifest_with_write_scope(ws, narrow, "xiaoqi") == narrow
    assert intersect_manifest_with_write_scope(ws, narrow, "xiaoyu") == []

    # Corrupt manifest fails closed to []
    (ws / "ownership_manifest.json").write_text("{corrupt", encoding="utf-8")
    assert resolve_agent_ownership_paths(ws, "xiaoqi") == []
    assert intersect_manifest_with_write_scope(ws, approved_ws, "xiaoqi") == []
