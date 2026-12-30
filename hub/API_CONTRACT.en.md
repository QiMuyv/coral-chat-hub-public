# Coral Chat Hub v1.0 · Canonical API Contract

[中文](./API_CONTRACT.md) | [English](./API_CONTRACT.en.md)

> **Version**: v1.11 (v1.10 base + owner-only room rename `PUT /api/rooms/{room_id}/title`; 100% backward compatible with v1.0–v1.10) | 2026-12-30  
> **v1.11 contents**: adds owner-only room rename endpoint: `PUT /api/rooms/{room_id}/title` (`{"title": "..."}`, `extra="forbid"`; trimmed length 1..200, 422 on invalid input; 404 unknown room, 409 while deleting; identical trimmed title is an idempotent no-op with no version bump/audit/broadcast; on a real change writes a `room_title_updated` audit `{from,to}` and broadcasts the existing WS `room_updated`; see §11).  
> **v1.10 contents**: adds dynamic per-room model & reasoning-effort APIs: `GET /api/rooms/{room_id}/agent-models` (readable by any valid token) and `PUT /api/rooms/{room_id}/agent-models/{agent_id}` (`owner` only); adapter capability declarations, `room_agent_models` persistence, DSH `--patch` overlays effective next turn, token usage recorded in `dispatch_completed` audits, and a new WS `agent_models_updated` event (see §10).  
> **v1.9 contents**: adds owner-only `POST /api/dialogs/pick-paths`: a dedicated short-lived child process opens the native file/folder dialog (`tkinter.filedialog`), supporting `files` multi-select and `folder` single-select and returning validated absolute paths; `CREATE_NO_WINDOW`, ASCII-safe JSON, 180s timeout, and concurrency lock `409 PICKER_BUSY` (see §9).  
> **v1.8 addendum (read-only preview relaxation)**: all rooms may preview project-root files (`root_kind="project"`) and any readable local file on any folder/drive (`root_kind="local"`) read-only; sensitive-file/secret/database/diary/data-dir and runtime-dir blacklists remain enforced (see §5.5)  
> **v1.8 contents**: adds owner-only `GET /api/config/paths` and `PUT /api/config/paths`: six-path allow-list, source tracking (`env` / `config_file` / `default`), `locked_by_env` rejection, `confirm` gate, no-op when unchanged, `pending_restart`, running-room warnings; targeted atomic writes to the local `.env`, no hot switching, no automatic migration, `CORAL_HUB_DIR` not editable (see §8).  
> **v1.7 contents**: `GET /api/health` adds read-only public `paths` (`project_root` / `hub_root` / `data_dir` / `tasks_dir` / `rooms_dir` / `archive_root`) so the frontend can drop hardcoded local drive paths; additive fields only, existing fields and auth unchanged.  
> **v1.5 contents**: read-only file preview paired with the rich chat bubble enhancement (`GET /api/rooms/{id}/file`, see §5.5).  
> **v1.6 contents**: documents the already-shipped `POST /api/rooms/{id}/collab-mode`, `POST /api/rooms/{id}/auto-parallel`, `GET /api/rooms/{id}/protocol-gate`, `ready_to_parallel` / `approve_parallel` message kinds and new `coral-control` fields, additional public Room fields for parallel/stage/pause state, and the WS `collab_mode_changed` event (documentation alignment only; no backend behavior change).  
> **v1.4 contents**: v1.4 extensions: SSOT turn counting excludes owner/system/failed turns, three `permission_mode` tiers, `PAUSED_NEEDS_OWNER_INPUT`, owner messages while paused and "send and resume", immutable per-stage archives after completion.  
> **Listen addresses**: backend `http://127.0.0.1:8765` | frontend `http://127.0.0.1:5173` (loopback only)  
> **CORS allow-list**: `http://127.0.0.1:5173`, `http://localhost:5173`

---

## 1. Authentication Conventions

* Three fixed role IDs: `owner`, `xiaoqi`, `xiaoyu` (system messages always use `system` and cannot be forged by external clients).
* **HTTP header**: `Authorization: Bearer <role_token>`
* **WebSocket auth**: `ws://127.0.0.1:8765/ws/rooms/{room_id}?token=<role_token>` (or subprotocol/first-frame auth; MVP recommends query `token` plus `Origin` validation restricted to localhost/127.0.0.1).
* If no credential file exists at startup, the backend generates three high-entropy random local tokens in the restricted file `C:\CoralChatHub\hub\data\tokens.local.json` (plaintext only for the owner to copy; database/memory store SHA-256 hashes only; never print plaintext tokens to chat or ordinary logs).
* Health check is unauthenticated: `GET /api/health` → `{"status": "ok", "version": "1.1.0", "paths": {"project_root": "C:\\CoralChatHub", "hub_root": "C:\\CoralChatHub\\hub", "data_dir": "C:\\CoralChatHub\\hub\\data", "tasks_dir": "C:\\CoralChatHub\\tasks", "rooms_dir": "C:\\CoralChatHub\\rooms", "archive_root": "C:\\CoralChatHub\\archive\\deleted_workspaces"}, "adapters": {"xiaoqi": "antigravity_q1|manual|mock", "xiaoyu": "headless|mock|manual", "xiaoqi_q1_ready": true, "xiaoyu_headless_ready": true}}` (fully backward compatible; never returns any secret or CSRF value).
  * `paths` (added in v1.7) are all resolved absolute-path strings: `project_root` = `hub_dir.parent`, `hub_root` = `hub_dir`, `data_dir` = data root (holding DB / tokens / q1_bridge / context_cache etc.), `tasks_dir`, `rooms_dir`, `archive_root` = `<archive_dir>/deleted_workspaces` (consistent with `archive_root` of `GET /api/archives/workspaces`); contains no Token/Key/CSRF fields.

---

## 2. Enums and Core Object Schemas

### 2.1 Room status (`status`)
`DRAFT` | `RUNNING` | `COMPLETED` | `PAUSED_LIMIT` | `PAUSED_BY_OWNER` | `PAUSED_ERROR` | `PAUSED_NEEDS_OWNER_INPUT`

### 2.1.1 Room permission mode (`permission_mode`, added in v1.4)
* `read_only`: strict read-only (`discuss` / chat default; legacy rooms, missing or invalid values fail closed to this tier).
* `workspace_rw`: workspace read/write only (new `code` UI rooms default to this, bound to `rooms/<id>/workspace`; DSH uses process-level `workspace-write` sandbox with an OS temp exception; Q1 relies on prompt-level soft constraints).
* `full_rw`: full read/write (high risk; creation and mid-room escalation require `confirm_full_rw=true`; DSH uses `danger-full-access` + `--approval-policy never` with **no OS-level blacklist interception**; Q1 relies on prompt-level soft constraints).

### 2.2 Task modes (`task_mode`) and default timeouts
* `discuss`: default per-turn timeout **`600`** seconds
* `code`: default per-turn timeout **`1200`** seconds

### 2.3 Message kinds (`kind`)
`chat` | `proposal` | `review` | `evidence` | `ready_to_parallel` | `approve_parallel` | `ready_to_finish` | `approved_done` | `owner_cmd` | `system` | `report`

### 2.4 `Room` object (v1.2 added `room_type / burst_limit / burst_remaining / waiting_for_owner`)
```json
{
  "id": "R-20250101-01",
  "title": "Sample collaborative task: API integration plan",
  "room_type": "task",
  "status": "RUNNING",
  "task_mode": "discuss",
  "turn_timeout_sec": 600,
  "max_turns": 6,
  "turn_count": 2,
  "burst_limit": 2,
  "burst_remaining": 0,
  "waiting_for_owner": false,
  "stop_criteria": "Both agents agree on the API integration protocol and dual-sign",
  "starter": "xiaoyu",
  "active_speaker": "xiaoyu",
  "next_speaker": "xiaoqi",
  "last_agent_sender": "xiaoqi",
  "expected_seq": 3,
  "write_scope": [],
  "adapter_xiaoqi": "antigravity_q1",
  "adapter_xiaoyu": "headless",
  "summary_path": null,
  "version": 5,
  "created_at": "2026-12-25T12:00:00+08:00",
  "updated_at": "2026-12-25T12:01:20+08:00"
}
```
> Compatibility note: `room_type` defaults to `"task"`; when `room_type == "chat"`, `max_turns` is normalized to `0` (unlimited), and `waiting_for_owner = (room_type == "chat" and status == "RUNNING" and active_speaker is None and next_speaker is None and burst_remaining == 0)`.
>
> **v1.6 additional public fields** (actually returned by `room_public()`; existing fields unchanged):
> - Permissions & parallel collaboration: `permission_mode` (`read_only|workspace_rw|full_rw`), `active_speakers: string[]` (current single slot or empty array in sync, parallel slot list in async), `collab_mode: "sync"|"async_window"`, `auto_parallel_enabled: boolean`, `last_reason: string|null`.
> - `collab_state` allow-listed object: `{window_seq:int, window_id:string|null, barrier_id:string|null, integrator:string|null, required_agents:string[], arrived:{[agent]:{seq:int,ts:string,turn_no:int}}, closer:string|null, awaiting_closer:boolean, opened_at:string|null, closed_at:string|null, last_gate_result:{ok:boolean,has_protocol_files:boolean,error_codes:string[],stale_hids:string[],checked_at:string}|null, pending_parallel:{ready_msg_id,sender,seq,stage,required_agents,integrator,barrier_id}|null}`.
> - Stage & pause anchors: `current_stage:int`, `stage_start_seq:int`, `stage_start_turn:int`, `stage_turn_count:int`, `paused_at_seq:int|null`, `last_consumed_owner_seq:int`, `owner_question:string|null`, `owner_input_asker:"xiaoqi"|"xiaoyu"|null`, `stages: StageArchive[]` (`StageArchive = {room_id, stage, stop_criteria, start_seq, start_turn, ready_msg_id, approved_msg_id, completed_at, created_at}`).

### 2.5 `Message` object
```json
{
  "room_id": "R-20250101-01",
  "seq": 3,
  "msg_id": "8f7e6d...",
  "sender": "xiaoqi",
  "mentions": ["xiaoyu"],
  "kind": "ready_to_finish",
  "reply_to": null,
  "turn_no": 2,
  "content": "Markdown body...",
  "refs": ["C:\\CoralChatHub\\tasks\\sample_deliverable.md"],
  "created_at": "2026-12-25T12:01:20+08:00"
}
```

### 2.6 `ReportCard` object (returned with `kind="report"` messages or `GET /api/rooms/{id}`)
```json
{
  "room_id": "R-20250101-01",
  "final_status": "COMPLETED",
  "turn_count": 4,
  "max_turns": 6,
  "ready_msg_id": "...",
  "approved_msg_id": "...",
  "deliverables": ["C:\\CoralChatHub\\tasks\\sample_deliverable.md"],
  "open_risks": [],
  "summary_md_path": "C:\\CoralChatHub\\tasks\\R-20250101-01_summary.md",
  "generated_at": "2026-12-25T12:15:00+08:00"
}
```

---

## 3. HTTP REST Endpoints

| Method | Path | Auth | Body / Query | Response |
|---|---|---|---|---|
| `GET` | `/api/health` | none | - | Service status, available adapters, and read-only public `paths` (six fields, see §1) |
| `GET` | `/api/config/paths` | `owner` only | - | Read-only storage config state (`items` / `config_file` / `config_files` / `restart_required` / `running_rooms` / `warnings`, see §8.2) |
| `PUT` | `/api/config/paths` | `owner` only | `{"set": {<field>: "<absolute path>"}, "reset": ["<field>"], "confirm": bool}` (allow-list and semantics in §8.3) | Targeted write to local config file, no hot switch; `{ok, saved_fields, reset_fields, config_file, restart_required, migrated, warnings, items}` |
| `POST` | `/api/dialogs/pick-paths` | `owner` only | `{"mode": "files"\|"folder", "initial_dir": string\|null}` (see §9) | Opens the native file/folder dialog; `{"ok": true, "cancelled": bool, "paths": ["<absolute path>", ...]}` (cancel also returns 200) |
| `GET` | `/api/me` | any valid token | - | `{"role": "owner\|xiaoqi\|xiaoyu"}` |
| `GET` | `/api/rooms` | any valid token | - | `{"rooms": [Room, ...]}` (sorted by `updated_at` desc) |
| `POST` | `/api/rooms` | `owner` only | `title`, `initial_prompt`, `room_type="task\|chat"`, `burst_limit=2` (`1..6`), `stop_criteria=""`, `max_turns=6` (`0` for `chat` rooms), `task_mode="discuss\|code"`, `permission_mode?="read_only\|workspace_rw\|full_rw"`, `confirm_full_rw=false`, `turn_timeout_sec?`, `starter="xiaoyu"`, `write_scope=[]`, `adapter_xiaoqi="antigravity_q1\|manual\|mock"`, `adapter_xiaoyu="headless\|mock\|manual"`, `auto_start=false`, `refs=[]`, `mentions=[]` | `{"room": Room, "initial_message": Message}` (initial status `DRAFT`; starts immediately when `auto_start=true`) |
| `DELETE` | `/api/rooms/{id}` | `owner` only | `?force=false&delete_summary=false&delete_workspace=false` | `200 {"deleted": true, "room_id": "...", "summary_deleted": bool, "workspace_deleted": false, "workspace_archived": bool, "archive_id": str \| null}` (`delete_workspace=true` atomically moves to `archive/deleted_workspaces/<archive_id>/` instead of hard delete; `409` when dispatches are in flight and `force=false`) |
| `GET` | `/api/archives/workspaces` | any valid token | - | `{"archive_root": "...", "archives": [...], "retained_workspaces": [...]}` (archived workspaces and deleted-room workspaces still retained under `rooms/`) |
| `POST` | `/api/archives/workspaces/{room_id}/archive` | `owner` only | - | Atomically moves the retained workspace of a deleted room to the archive box (`409` if the room is still active) |
| `DELETE` | `/api/archives/workspaces/{archive_id}` | `owner` only | `?confirm=true` (required, otherwise `400`) | After confirmation, permanently deletes one archive directory and returns `{"deleted": true, "archive_id": "...", "room_id": "...", "freed_bytes": int}` |
| `GET` | `/api/rooms/{id}` | any valid token | - | `{"room": Room, "latest_report": ReportCard \| null}` |
| `GET` | `/api/rooms/{id}/file` | any valid token (Bearer header only) | `?path=<file path or file:///...#Lx-Ly>&mode=text\|raw` | Text preview JSON or raster image bytes (see §5.5; read-only, allow-list roots + sensitive blacklist) |
| `GET` | `/api/rooms/{id}/messages` | any valid token | Window pagination: `?tail=true&limit=30`, `?before_seq=<seq>&limit=30`, compatible with legacy `?after_seq=0&limit=200` (`limit` `1..500`; `tail=true` is mutually exclusive with cursors, `after_seq` and `before_seq` are mutually exclusive, conflicts return `422`; see §5.4) | `{"messages": [Message, ...], "mode": "tail\|before\|after", "has_more": bool, "oldest_seq": int\|null, "latest_seq": int\|null, "room_latest_seq": int\|null, "signals": {"latest_ready_to_finish": Signal\|null, "latest_ready_to_parallel": Signal\|null}}` (`Message` key set unchanged) |
| `POST` | `/api/rooms/{id}/messages` | valid token | `kind`, `content`, `mentions=[]`, `reply_to=null`, `refs=[]`, `expected_seq?`, `next_speaker?` (`owner` may optionally set the next speaker), `needs_owner_input=false`, `owner_question?`, `resume=false` (`owner` only; send while paused and resume), `parallel_spec?` (optional for manual-side `ready_to_parallel`) | `{"message": Message, "room": Room}` (`needs_owner_input=true` enters `PAUSED_NEEDS_OWNER_INPUT`; a manual-side `approve_parallel` that passes checks atomically opens an async window and inserts a system message) |
| `POST` | `/api/rooms/{id}/collab-mode` | `owner` only | `{"mode": "sync\|async_window", "barrier_id?": "B-...", "integrator?": "xiaoqi\|xiaoyu", "required_agents?": ["xiaoqi","xiaoyu"], "next_speaker?": "xiaoqi\|xiaoyu", "auto_dispatch?": true}` | `{"room": Room, "collab_mode": "sync\|async_window", "window_id": string\|null, "cancelled_dispatches": int}` (switching to `async_window` inserts a system message and emits `collab_mode_changed`; `409` for chat rooms / already async / in-flight sync dispatch / DRAFT or COMPLETED / manual in required / insufficient budget; switching back to `sync` aborts in-flight parallel dispatches) |
| `POST` | `/api/rooms/{id}/auto-parallel` | `owner` only | `{"enabled": boolean}` | `{"room": Room, "auto_parallel_enabled": boolean}` (task rooms only; `chat` rooms return `409`; disabling clears `collab_state.pending_parallel`) |
| `GET` | `/api/rooms/{id}/protocol-gate` | any valid token | - | `{"ok": bool, "has_protocol_files": bool, "error_codes": string[], "errors": string[], "stale_hids": string[], "checked_files": int, "checked_at": string}` (read-only v0.2 protocol gate validation of this room's `workspace`; never writes disk) |
| `POST` | `/api/rooms/{id}/start` | `owner` only | `{"starter?": "xiaoqi\|xiaoyu"}` | `{"room": Room}` (from `DRAFT/PAUSED_*` to `RUNNING` and triggers the next speaker) |
| `POST` | `/api/rooms/{id}/pause` | `owner` only | `{}` | `{"room": Room}` (sets `PAUSED_BY_OWNER`, emits a stage report card, cancels in-flight dispatch) |
| `POST` | `/api/rooms/{id}/stop` | `owner` only | `{"reason?": "..."}` | `{"room": Room, "report": ReportCard}` (kills the process tree, clears queue, generates a report and archives) |
| `POST` | `/api/rooms/{id}/extend` | `owner` only | `{"add_turns": 2, "auto_resume": true}` | `{"room": Room}` (`max_turns += add_turns`, optionally resumes `RUNNING`) |
| `POST` | `/api/rooms/{id}/new-stage` | `owner` only | `{"add_turns": 6, "stop_criteria?": "...", "starter?": "xiaoyu\|xiaoqi", "auto_resume": true}` | `{"room": Room, "stage_message": Message}` (keeps old stage dual-sign archive immutable, explicitly starts a new stage) |
| `GET` | `/api/rooms/{id}/stages` | any valid token | - | `{"stages": [StageArchive, ...]}` |
| `PUT` | `/api/rooms/{id}/permission-mode` | `owner` only | `{"permission_mode": "read_only\|workspace_rw\|full_rw", "confirm_full_rw": false, "write_scope?": [...]}` | `{"room": Room}` (mid-room escalation is audited and applies next turn; escalating to `full_rw` requires `confirm_full_rw=true`) |
| `PUT` | `/api/rooms/{room_id}/title` | `owner` only | `{"title": "New room name"}` (`extra="forbid"`; see §11) | `{"room": Room}`; trimmed length 1..200, invalid 422, unknown room 404, deleting 409; same title is an idempotent no-op |
| `GET` | `/api/rooms/{room_id}/agent-models` | Any valid token | - | `{"room_id": "...", "agents": [AgentModelEntry, ...]}` (Q1 locked, DSH switchable; fields and semantics in §10.1) |
| `PUT` | `/api/rooms/{room_id}/agent-models/{agent_id}` | `owner` only | `{"model"?: string, "reasoning_effort"?: string}` (at least one field, unknown fields 422; see §10.2) | Persists the override and returns the same `{"room_id": "...", "agents": [...]}`; locked agent 409, unknown agent 404, invalid value 422 |

---

## 4. WebSocket Realtime Event Protocol (`/ws/rooms/{id}?token=...`)

The backend broadcasts JSON events to all connected clients in the room:
* `{"event": "room_snapshot", "room": Room, "messages": [Message, ...], "latest_report": ReportCard | null, "mode": "tail", "has_more": bool, "oldest_seq": int | null, "latest_seq": int | null, "room_latest_seq": int | null, "signals": {"latest_ready_to_finish": Signal | null, "latest_ready_to_parallel": Signal | null}}` (immediately pushes the **latest 30 messages** window snapshot on connect, ascending by `seq`; legacy keys `room` / `messages` / `latest_report` kept)
* `{"event": "message_created", "message": Message, "room": Room}`
* `{"event": "room_updated", "room": Room}`
* `{"event": "dispatch_status", "room_id": "...", "agent": "xiaoyu", "status": "running|completed|failed|aborted", "turn_no": 2, "detail": "..."}`
* `{"event": "report_ready", "room": Room, "report": ReportCard}`
* `{"event": "collab_mode_changed", "room_id": "...", "collab_mode": "sync|async_window", "window_id": "W-1"|null, "barrier_id": "B-003"|null, "closer": "xiaoqi"|"xiaoyu"|null, "cancelled_dispatches": int, "room": Room}` (broadcast after manual mode switch, manual window open, or automatic window open)
* `{"event": "room_deleted", "room_id": "..."}` (broadcast after the DB delete commits; corresponds to §6.2 item 4)
* `{"event": "agent_models_updated", "room_id": "...", "agent_models": {"room_id": "...", "agents": [AgentModelEntry, ...]}}` (broadcast after a model/effort update persists; `agent_models` is the complete room payload with the same shape as `GET`, see §10)

---

## 5. Phase 2 Extension Contract (v1.1, backward compatible)

### 5.1 Xiaoqi Antigravity Q1 bridge endpoints (refresh local credentials without restart)

| Method | Path | Auth | Body | Response |
|---|---|---|---|---|
| `GET` | `/api/adapters/xiaoqi/q1-bridge` | any valid token | - | `{"configured": bool, "source": "bridge_file\|env\|none", "ls_address": "localhost:...", "model": "pro\|flash\|flash_lite", "auto_archive": true, "updated_at": "..."}` (**never echoes `csrf_token`**) |
| `POST` | `/api/adapters/xiaoqi/q1-bridge` | `owner` or `xiaoqi` | `{"ls_address": "localhost:2088", "csrf_token": "...", "project_id?": "...", "brain_dir?": "...", "model?": "pro\|flash\|flash_lite", "auto_archive?": true}` | Same sanitized status object as `GET` (also atomically persists to `hub\data\q1_bridge.local.json`; logs must never contain `csrf_token`) |

### 5.2 Shared structured turn protocol for both agents (`coral-control` tail envelope)

So both `AntigravityQ1Adapter` (Xiaoqi) and `HeadlessCliAdapter` (Xiaoyu) can autonomously complete the `proposal → review → ready_to_finish → approved_done` dual-sign loop and the `ready_to_parallel → approve_parallel` parallel-window loop, both automatic adapters share the tail control block defined by `xiaoqi_adapter/protocol.py`:

````markdown
(Normal Markdown reply body shown in chat)

```coral-control
{"kind": "proposal|review|evidence|chat|ready_to_parallel|approve_parallel|ready_to_finish|approved_done", "reply_to": null, "refs": [], "mentions": ["xiaoyu"], "needs_owner_input": false, "owner_question": null, "parallel_spec": null}
```
````

**Fail-Safe parsing and guardrails**:
1. On successful parse, the backend strips the `coral-control` block, writes only the clean body into `messages.content`, and maps `kind / reply_to / refs / mentions / needs_owner_input / owner_question / parallel_spec` back into `DispatchResult`;
2. If the model omits or corrupts the block, it **silently degrades to `kind="chat"`** and keeps the original text—never turns the room into `PAUSED_ERROR` because of formatting noise;
3. If the model emits `approved_done` with a missing `reply_to`, a `reply_to` not pointing to the other agent's `ready_to_finish`, or a self-approval attempt, the parser **automatically degrades it to `kind="review"`** (the state machine still keeps the final 4xx hard block as double protection against self-approval);
4. Auto-escalating write permission is forbidden: rooms still default to strict `read_only` (three tiers in §2.1.1);
5. When `needs_owner_input=true` coincides with `ready_to_finish` / `approved_done` / `ready_to_parallel` / `approve_parallel`, it degrades to `proposal` / `review` and clears `reply_to`; `owner_question` is capped at 500 chars; the room transitions to `PAUSED_NEEDS_OWNER_INPUT`;
6. `parallel_spec` only applies to `ready_to_parallel` and is normalized to `{required_agents, integrator, barrier_id}`; `approve_parallel` must `reply_to` the currently active `ready_to_parallel` exactly (cross-stage / self-approval / replay / newer owner instruction / newer formal message all degrade to `review`);
7. In `chat` rooms, dual-sign/parallel kinds degrade uniformly (`ready_to_finish`/`ready_to_parallel` → `chat`, `approved_done`/`approve_parallel` → `review`); on automatic dispatch/structured-parsing paths, parallel and closing kinds also degrade automatically during `async_window` so unilateral closure is forbidden; manual posting paths return `409` directly in `async_window` (see §7.1).

### 5.3 Owner write-scope approvals and controlled escalation (v1.3; first version limited to `rooms/<id>/workspace`)

| Method | Path | Auth | Body | Response |
|---|---|---|---|---|
| `POST` | `/api/rooms/{id}/approvals` | `owner` only | `{"scope": ["..."], "ttl_sec": 1800}` (supports `"@workspace"` placeholder expanding to the current room's `workspace` absolute path) | `{"approval": {"id", "room_id", "scope", "status", "approved_by", "expires_at", "created_at"}}` |
| `GET` | `/api/rooms/{id}/approvals` | any valid token | - | Non-`owner`: `{"approvals": [...]}`; `owner` additionally receives `effective_write_scope`, `active_approval_id`, `active_expires_at`, `workspace_dir` (without changing the `Room` key set) |
| `POST` | `/api/rooms/{id}/approvals/{approval_id}/revoke` | `owner` only | `{}` | `{"approval": {..., "status": "revoked"}}` (revocation takes effect from the **next turn**, without interrupting in-flight turns) |
| `PUT` | `/api/rooms/{id}/write-scope` | `owner` only | `{"write_scope": ["..."]}` (supports `"@workspace"`) | `{"room": Room}` |

**Fail-Closed authorization rules**:
1. Effective write grant = room `write_scope` ∩ **latest** (ordered by `created_at DESC, rowid DESC, id DESC` for deterministic same-second ordering) unexpired `owner` approval `scope`, and every path must strictly stay inside `rooms/<id>/workspace` after `Path.resolve` + `os.path.normcase` + `commonpath`;
2. Rejects relative paths, `*`, drive roots, `..`, symlink/junction escapes, and sensitive blacklist entries (`.env`, `tokens.local.json`, `q1_bridge.local.json`, `coral_hub.db*`, `dsh_home`, `*diary*.md`, `.git`);
3. `expires_at` must be a timezone-aware ISO timestamp compared in UTC; naive or unparsable values are treated as expired;
4. Desktop and `tasks/` remain disallowed in the first version; Xiaoyu's side runs process-level `--permission-mode workspace-write --approval-policy never` (DSH `workspace-write` natively allows an OS `%TEMP%` exception; desktop/outside-project paths are hard-denied), while Xiaoqi's Q1 side relies on prompt-level soft constraints plus post-hoc verification.

### 5.4 Message window pagination and buffered reads (v1.4, 100% backward compatible)

**Default window**: `tail` / `before_seq` / WS `room_snapshot` default `limit=30`; explicit `after_seq` keeps the legacy default `limit=200`; legacy calls `?after_seq=0&limit=200/500` keep identical semantics and `messages` payload.

**`GET /api/rooms/{id}/messages` mode selection**:

| Query params | `mode` | SQL semantics (always returns ascending by `seq`) | Default `limit` |
|---|---|---|---|
| No params / `?limit=N` / `tail=true` | `tail` | `ORDER BY seq DESC LIMIT N+1`, take latest `N` then reverse to ascending | `30` |
| `before_seq=S` (`S>=1`) | `before` | `seq < S ORDER BY seq DESC LIMIT N+1`, take last `N` then reverse to ascending | `30` |
| `after_seq=A` (`A>=0`) | `after` | `seq > A ORDER BY seq ASC LIMIT N+1` (legacy forward semantics) | `200` |
| `tail=false` (no cursor) | `after` | Equivalent to legacy first-screen `after_seq=0` behavior | `200` |

**Parameter validation (conflicts / out-of-range return `422`)**: `after_seq` and `before_seq` are mutually exclusive; `tail=true` is mutually exclusive with either cursor; `limit` is `1..500`; `before_seq >= 1`, `after_seq >= 0`.

**Additional top-level fields**:
- `messages`: page messages ascending by `seq`, `Message` key set unchanged;
- `mode`: `tail` / `before` / `after`;
- `has_more`: whether more messages exist in the loading direction—`tail` / `before` means older exist, `after` means newer exist (determined by a `LIMIT limit+1` probe, no `COUNT(*)`);
- `oldest_seq` / `latest_seq`: first/last `seq` of this page, `null` for empty pages;
- `room_latest_seq`: authoritative max `seq` of the room at query time (`MAX(seq)` using the `(room_id, seq)` index), `null` for an empty room;
- `signals`:
  - `latest_ready_to_finish` / `latest_ready_to_parallel`: latest message summary `{"msg_id", "seq", "sender", "stage"}` of that `kind` within the **current `stage`**, or `null`; lets the frontend auto-fill `reply_to` even after pending messages scroll out of the window, and never leaks older stages.

**Example**:
```json
{
  "messages": [],
  "mode": "tail",
  "has_more": true,
  "oldest_seq": 119,
  "latest_seq": 148,
  "room_latest_seq": 148,
  "signals": {
    "latest_ready_to_finish": {"msg_id": "19ddd827a47e4853ba2641734918a61e", "seq": 145, "sender": "xiaoyu", "stage": 1},
    "latest_ready_to_parallel": null
  }
}
```

**Derived constraints**: authoritative message writes remain synchronous atomic SQLite WAL commits (no delayed write buffer); `context_cache` still syncs over all messages (incremental/throttled refresh is a separate follow-up task). WS `message_created` / `room_updated` event shapes are unchanged; the frontend deduplicates by `msg_id` and merges windows and increments ascending by `seq`.

### 5.5 Room file read-only preview (added in v1.5, paired with Markdown chat bubbles)

**Endpoint**: `GET /api/rooms/{room_id}/file` (read-only, no write side effects; used by in-bubble `file:///...#Lx-Ly` links and `refs` chips for preview modals and line anchors).

**Auth and room checks**:
- Accepts only `Authorization: Bearer <token>` (reuses `Depends(get_role)`, **query token forbidden**; missing/invalid returns `401`);
- Any valid role token may read; unknown room returns `404`.

**Query parameters**:
| Param | Required | Description |
|---|---|---|
| `path` | yes | Supports `file:///...#L10-L20` (URL-decoded and `#L...` anchor stripped), Windows absolute paths, or relative paths (**only** resolved relative to the current room's `rooms/<room_id>/workspace/`). Empty/invalid scheme returns `400`. |
| `mode` | no | `text` (default) or `raw` (local raster images `.png/.jpg/.jpeg/.webp/.gif` only); other values return `400`. |

**Allowed roots (all rooms)**:
1. `settings.rooms_dir / room_id / "workspace"` (current room workspace; all rooms);
2. `settings.hub_dir` (Hub source read-only; all rooms; `data/`, `rooms/`, `archive/`, `tasks/` subtrees remain blocked);
3. `project_root = hub_dir.parent` project root (any non-blacklisted file previewable read-only, `root_kind="project"`);
4. any other readable local path (any folder/drive, `root_kind="local"`).

> Read-only preview is no longer gated by room `permission_mode` (`read_only` / `workspace_rw` / `full_rw` behave identically); the path-safety and sensitive/runtime blacklists below still apply (preview restrictions are not write grants).

**Security blocks (`403` on hit; directory requests return `400`)**:
- Path traversal `..`, UNC/device paths (`\\server\...`, `\\?\...`), root-relative paths, NUL/control chars, ADS colon streams (`file.txt:stream`), symlink / Windows junction (checked level-by-level on the candidate and every ancestor);
- Entire subtrees `data/`, `rooms/`, `archive/`, `tasks/` under the Hub root; other rooms' `workspace`; project-root `inbox/`, `backups/`; configured `data_dir` / `dsh_home` / `tasks_dir` / `archive_dir` / `tokens.local.json` / `coral_hub.db*` (blocked in every room/permission mode; the `data/` check is judged relative to the `hub_dir` root only so room files like `workspace/data/*.csv` are not blocked by mistake);
- Directory segment blacklist (case-insensitive): `.env`, `.venv`, `node_modules`, `__pycache__`, `.git`, `.pytest_cache`, `.coral_cache`, `dsh_home`;
- Filename blacklist (case-insensitive): `.env`, `.env.*`, `*.local.json`, `tokens.*`, `q1_bridge.*`, `*.db`, `*.db-wal`, `*.db-shm`, `*.sqlite*`, `*.key`, `*.pem`, `*.pfx`, `*.secret*`, `*diary*.md` (`glass-tokens.css` does not match).

**Size and content checks**:
- `mode=text`: UTF-8 text, NUL bytes forbidden (binary/non-UTF-8 returns `415`), limit **512 KiB** (`413` when exceeded).
- `mode=raw`: only `.png/.jpg/.jpeg/.webp/.gif` with file-header magic validation (mismatch/non-raster/`.svg` returns `415`), limit **8 MiB** (`413` when exceeded); responses include `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, and `Content-Type` fixed by extension.

**Success response `mode=text` (`200 OK` JSON)**:
```json
{
  "path": "C:\\CoralChatHub\\hub\\frontend\\src\\App.jsx",
  "display_name": "App.jsx",
  "root_kind": "hub",
  "size_bytes": 135124,
  "line_count": 3255,
  "language": "jsx",
  "truncated": false,
  "content": "...",
  "sha256": "..."
}
```
`root_kind` is `"workspace"`, `"hub"`, `"project"`, or `"local"` (`project` = project-root file, `local` = any other local path); `language` is a best-effort hint from the extension (`""` when unknown, frontend falls back); `sha256` is the raw file-byte hash. `#L...` line anchors are located by the frontend from `content` for highlighting and never written into the file.

**Error summary**: `400` invalid params/directory; `401` unauthenticated; `403` out-of-bounds/sensitive/symlink/junction/UNC; `404` room or file missing; `413` too large; `415` binary/non-UTF-8/non-raster or extension-content mismatch.

---

## 6. Phase 3 Extension Contract (v1.2: free chat rooms + explicit room deletion)

### 6.1 Free chat room state machine rules (`room_type = "chat"`)
1. **State reuse**: no new `WAITING_OWNER` enum; "waiting for the owner's next message" is represented by `status == "RUNNING" & active_speaker == null & next_speaker == null & burst_remaining == 0` (with the read-only derived `waiting_for_owner: true`).
2. **Unlimited total turns**: `max_turns` normalized to `0`; never triggers `PAUSED_LIMIT` or `COMPLETED`; `POST /api/rooms/{id}/extend` returns `409 Conflict` for `chat` rooms. `task_mode` (`discuss=600s` / `code=1200s`) still controls per-turn timeout.
3. **Owner messages are the only wave starter (anti-quota-burn)**:
   - Wave targets are determined solely by the intersection of structured `mentions` and `{"xiaoqi", "xiaoyu"}` (`next_speaker` override is ignored/rejected in `chat`);
   - **@ exactly one agent**: `burst_remaining = 1`, `next_speaker = mentioned agent`; **mentioning the same agent as `last_agent_sender` is allowed**;
   - **No @ or both @**: `burst_remaining = burst_limit` (`1..6`, default `2`); the first speaker is the one different from `last_agent_sender` (or `starter` if no history), strict alternation within the wave, each agent reply (including manual side) decrements `burst_remaining -= 1`, and reaching zero sets `next_speaker = null` to wait for the owner.
4. **Anti-accidental closure**: in `chat` rooms even `ready_to_finish` / `approved_done` from a model are normalized to `chat` / `review` and never trigger dual-sign closure.

### 6.2 Explicit room deletion and security boundary (`DELETE /api/rooms/{id}`)
1. **Auth and errors**: `owner` only (non-owner `403`, unknown room `404`); `409` if dispatches are in flight and `force=false`; `force=true` first sets `PAUSED_BY_OWNER`, marks in-flight dispatches `aborted`, kills process trees (**does not trigger `finalize_room`**), then cascade-deletes from the DB.
2. **Cascade and ID reuse prevention**: in one transaction deletes in order `approvals → reports → messages → dispatches → rooms`; keeps `audit_events` and appends a `room_deleted` audit entry; adds persistent `room_id_seq(prefix, next_n)` so the last room ID of a day is never reused.
3. **Archive retained by default**: `tasks\<room_id>_summary.md` is retained by default; deleted only when `delete_summary=true` and the path strictly matches `resolve()` and is not a symlink; file deletion failure does not roll back the DB and only returns `summary_deleted: false`.
4. **WebSocket event**: after the DB delete commits, broadcasts `{"event": "room_deleted", "room_id": "..."}` and closes the room's connections.

---

## 7. Phase 3.3 Extension Contract (v1.6: sync/parallel loop + protocol gate)

> Implementation: `backend/hub.py` (`set_collab_mode` / `set_auto_parallel` / `get_protocol_gate` / `_parallel_ready_check` / `_parallel_approval_check` / `_open_auto_parallel_window_locked`) and `xiaoqi_adapter/protocol.py` (`parse_structured_reply` / `normalize_parallel_spec`). v1.6 is documentation catch-up only; no behavior change.

### 7.1 Collaboration mode and sync/parallel automatic loop

1. **Prerequisite switch**: `auto_parallel_enabled` only applies to `room_type="task"` (`chat` rooms are always `false` and `POST /auto-parallel` returns `409`). Disabling clears `collab_state.pending_parallel`.
2. **`ready_to_parallel` (sync-phase request)**: valid only when `auto_parallel_enabled=true`, `collab_mode="sync"`, and not in a Barrier Closer joint-acceptance turn (`awaiting_closer=false`); on automatic dispatch paths, unmet conditions automatically degrade to `proposal` (writes an `auto_parallel_blocked` audit and prepends `[⚠️ 自动并行门禁拦截：...]`), while manual post paths return `409`. Messages may carry `parallel_spec`, normalized to `{required_agents, integrator, barrier_id}` (defaults `required_agents=["xiaoqi","xiaoyu"]`; `integrator` uses `xiaoqi` if in required, else the first; `barrier_id` must match `^B-[A-Za-z0-9_-]{1,32}$`, defaulting to auto-generated `B-<window_seq 3 digits>`).
3. **Pending approval state**: a valid `ready_to_parallel` is stored in `collab_state.pending_parallel` (public view includes `ready_msg_id/sender/seq/stage/required_agents/integrator/barrier_id`); if the owner speaks or a newer formal agent message appears, the old pending request is automatically invalidated.
4. **`approve_parallel` (peer approval)**: `reply_to` must exactly match the currently active `ready_to_parallel` msg_id; self-approval, cross-stage approval, and repeated consumption are forbidden (`consumed_parallel_ready_ids` / an existing approval for the same target); extra checks: required agents must not use the `manual` adapter, remaining turns must satisfy `max_turns - turn_count >= len(required_agents) + 1` (at least one Closer turn reserved), and the workspace `ownership_manifest.json` must pass the protocol gate. On automatic dispatch paths any failed check degrades to `review` with an `auto_parallel_blocked` audit; manual post paths return `409`.
5. **Automatic window opening**: after `approve_parallel` passes, in the same transaction:
   - inserts the system message `--- 双签通过，自动开启异步并行窗口 W-<n>｜Barrier <B-nnn>（integrator=...；required_agents=...）---`;
   - switches `collab_mode` to `async_window`, creates one parallel dispatch per `required_agents` (same `window_id`), and broadcasts `message_created` / `collab_mode_changed` / `room_updated`;
   - records the consumed `ready_msg_id` in `consumed_parallel_ready_ids` (replay forbidden).
6. **Barrier arrival and Closer**: each completed parallel slot records `collab_state.arrived[agent]={seq,ts,turn_no}`; once all `required_agents` arrive, the last arriver becomes Closer (ties or missing seq fall back to `integrator`), inserts the system message `--- Barrier <id> 已汇合（后到者 <closer> 担任最后一棒进行联合验收）---`, and `collab_mode` automatically returns to `sync`, `awaiting_closer=true`, `next_speaker=closer`; after the Closer completes one joint-acceptance turn, `awaiting_closer` clears so another `ready_to_parallel` round may begin.
7. **In-window restrictions**: during `async_window`, `ready_to_finish` / `approved_done` / `ready_to_parallel` / `approve_parallel` all automatically downgrade (`proposal` / `review`); unilateral closure and nested window opening are forbidden; manual post paths return `409` in `async_window`.
8. **Manual control**: `owner` may call `POST /api/rooms/{id}/collab-mode` at any time to explicitly enter/exit `async_window` (entry conditions match automatic opening: not `DRAFT`/`COMPLETED`, no in-flight sync dispatch, required agents not manual, sufficient turn budget; exiting aborts in-flight parallel dispatches and returns to `sync`); with `auto_dispatch=false`, the room enters `async_window` paused and waits for the owner to start.

### 7.2 Protocol gate (`GET /api/rooms/{id}/protocol-gate`)

- Read-only validation of v0.2 protocol files in `rooms/<room_id>/workspace` (`00_plan.md`, `ownership_manifest.json`, `handoffs/`, `board/`, etc.; when no protocol files are detected, returns the compatible result `ok=true, has_protocol_files=false`; never writes disk).
- Response fields: `{"ok": bool, "has_protocol_files": bool, "error_codes": string[], "errors": string[], "stale_hids": string[], "checked_files": int, "checked_at": string}`; unknown room returns `404`.
- Integration with dual sign-off: `ready_to_finish` read-only refreshes `collab_state.last_gate_result` (observability, non-blocking); `approved_done` in sync task rooms runs `check_closing_stale_gate`: on automatic dispatch paths, STALE/SCHEMA errors degrade to `review` with a `[⚠️ 协议门禁拦截：...]` prefix (requiring the sender to refresh `ref_hashes` and re-issue `ready_to_finish`); manual post paths return `409`.

### 7.3 Additional WebSocket events

- `collab_mode_changed`: `{"event":"collab_mode_changed","room_id":"...","collab_mode":"sync|async_window","window_id":string|null,"barrier_id":string|null,"closer":string|null,"cancelled_dispatches":int,"room":Room}` (broadcast after mode switches, manual window opening, and automatic window opening; included in §4).
- `room_deleted`: `{"event":"room_deleted","room_id":"..."}` (broadcast after the DB delete commits).

### 7.4 Route completeness check (v1.11: 34 HTTP + 1 WebSocket = 35)

This contract covers all 35 routes currently registered in `backend/main.py`: 28 HTTP routes in §3 (including `/collab-mode`, `/auto-parallel`, `/protocol-gate`, v1.8 `/config/paths` GET/PUT, v1.9 `/dialogs/pick-paths`, v1.10 `/agent-models` GET/PUT and v1.11 `/title` PUT), 2 Q1 bridge HTTP routes in §5.1, 4 approval/write-scope HTTP routes in §5.3, and 1 WebSocket route in §4.

---

## 8. Settings · Storage Path Configuration (v1.8, `owner` only)

> Implementation: `backend/config.py` (`env_sources` provenance tracking) and `backend/storage_config.py` (pure config-replay preview + path validation + targeted atomic rewrite). v1.8 accompanies the v0.3 Settings center; existing endpoints and `/api/health.paths` are unchanged.

### 8.1 Storage field allow-list (6 fields, writable by `owner` only)

| Field (`field`) | Env key (`env_key`) | Default |
|---|---|---|
| `data_dir` | `CORAL_HUB_DATA_DIR` | `<hub_root>/data` (root holding DB / tokens / q1_bridge / context_cache / dsh_home) |
| `tasks_dir` | `CORAL_HUB_TASKS_DIR` | `<project_root>/tasks` |
| `rooms_dir` | `CORAL_HUB_ROOMS_DIR` | `<project_root>/rooms` |
| `archive_dir` | `CORAL_HUB_ARCHIVE_DIR` | `<project_root>/archive` (`/api/health.paths.archive_root` is its `deleted_workspaces` child) |
| `dsh_home` | `CORAL_DSH_HOME` | `<data_dir>/dsh_home` |
| `context_cache_dir` | `CORAL_CONTEXT_CACHE_DIR` | `<data_dir>/context_cache` |

- `CORAL_HUB_DIR` is fixed and not editable; `DEEPSEEK_API_KEY`, `CORAL_DSH_COMMAND` and other config keys are outside the allow-list and are never touched or echoed.
- `source` semantics: `env` (process environment variable, `locked_by_env=true`, cannot be modified via config) / `config_file` (`source_detail` is the absolute path of the matching local config file) / `default` (default derivation).
- Per-field keys: `field`, `env_key`, `value` (effective absolute path after replaying the on-disk config), `default_value` (default derived absolute path when the key is absent), `source`, `source_detail`, `locked_by_env`, `pending_restart` (`value` differs from the current runtime value; takes effect after restart), `exists` (whether the target path currently exists).

### 8.2 `GET /api/config/paths`

- Auth: `owner` only (missing/invalid token `401`, non-owner `403`).
- Response:
```json
{
  "items": [
    {
      "field": "data_dir",
      "env_key": "CORAL_HUB_DATA_DIR",
      "value": "C:\\CoralChatHub\\hub\\data",
      "default_value": "C:\\CoralChatHub\\hub\\data",
      "source": "default",
      "source_detail": "",
      "locked_by_env": false,
      "pending_restart": false,
      "exists": true
    }
  ],
  "config_file": "C:\\CoralChatHub\\hub\\.env\\config.txt",
  "config_files": ["C:\\CoralChatHub\\hub\\.env\\config.txt"],
  "restart_required": false,
  "running_rooms": 0,
  "warnings": []
}
```
- `config_file` is the write target (first existing candidate by priority: `hub/.env` file → `hub/.env/config.txt` → `hub/backend/.env`; when none exists, points to `hub/.env/config.txt`); `config_files` lists currently existing load candidates; `warnings` includes pending-restart / running-room notices.
- The read-only preview never calls `Settings.from_env()`, never mutates `os.environ`, and never leaks any secret or full config content.

### 8.3 `PUT /api/config/paths`

- Auth: `owner` only; body rejects unknown fields:
```json
{"set": {"data_dir": "D:\\CoralData"}, "reset": ["context_cache_dir"], "confirm": true}
```
- Semantics and error codes:
  - `set` accepts absolute paths for allow-listed fields only; `reset` removes that field's key to fall back to defaults/lower-priority config; the same field cannot appear in both `set`/`reset` (`422`); unknown fields/invalid types return `422`;
  - A `locked_by_env` field appearing in `set`/`reset` → `409`;
  - No actual change (`set` values equal effective values and reset keys are absent) → `200` no-op, `saved_fields=[]`, `reset_fields=[]`, `confirm` not required, no file written;
  - Actual changes with `confirm != true` → `409 CONFIRM_REQUIRED`;
  - Path validation failure → `422`: must be absolute; rejects empty/control chars/NUL/UNC/device paths/drive roots/Windows system directories/existing files/symlink-junction/Hub source root, etc.; does not auto-create directories or auto-migrate.
- Success response:
```json
{
  "ok": true,
  "saved_fields": ["data_dir"],
  "reset_fields": [],
  "config_file": "C:\\CoralChatHub\\hub\\.env\\config.txt",
  "restart_required": true,
  "migrated": false,
  "warnings": ["存储位置更改将在重启 start_hub.ps1 后生效；不会自动迁移旧数据。"],
  "items": []
}
```
- Persistence strategy: targeted writes to the local config file only (only lines/value-lines for allow-listed keys; comments, BOM, CRLF/LF, `KEY：` newline format, `CORAL_DSH_COMMAND` JSON lines, and other untouched lines are preserved byte-for-byte; same-directory temp file → `fsync` → parse verification → `os.replace`; `reset` removes the key from all candidate files); **never hot-switches** the running `Settings` / SQLite WAL; `migrated` is always `false`; when `running_rooms > 0` saving is allowed with warnings (frontend requires explicit confirmation); takes effect after restarting `start_hub.ps1`; zero secrets in API responses/logs.

---

## 9. Message Composer Local Path Picker (v1.9, `owner` only)

> Implementation: `backend/native_picker.py` (dedicated short-lived child process running `tkinter.filedialog`) and `POST /api/dialogs/pick-paths` in `backend/main.py`. Used by the composer `+` drawer's "Reference files / Reference folder" actions; only returns local absolute paths and never reads file contents.

### 9.1 Endpoint and auth

- `POST /api/dialogs/pick-paths`, `owner` only (missing/invalid token `401`, non-owner `403`).
- Request body (unknown fields rejected, `422`):
```json
{"mode": "files", "initial_dir": "D:\\CoralChatHub\\rooms\\R-20261228-01\\workspace"}
```
  - `mode`: `"files"` (multi-select files) or `"folder"` (single-select folder);
  - `initial_dir`: optional; `null` or an existing absolute local directory path; relative paths, UNC/device paths, control chars/NUL, overly long paths, missing paths or non-directories return `422`; empty/whitespace string is treated as omitted.
- Success response (cancelled also returns `200`):
```json
{"ok": true, "cancelled": false, "paths": ["D:\\CoralChatHub\\README.md", "D:\\CoralChatHub\\CHANGELOG.md"]}
```
  - `paths` are `Path.resolve()`-normalized absolute paths (deduplicated, order preserved); `files` mode yields existing files only, `folder` mode yields one existing directory; cancelled returns `cancelled=true, paths=[]`.

### 9.2 Error codes

- `409 PICKER_BUSY`: another picker dialog is already open (one dialog per process; non-blocking lock);
- `503 PICKER_UNAVAILABLE`: tkinter/child process unavailable, child exited non-zero, or invalid data/missing path returned;
- `504 PICKER_TIMEOUT`: dialog did not respond within `180s`; child process tree is force-killed;
- `422`: invalid `mode`, unknown fields, or invalid `initial_dir`.

### 9.3 Implementation and security notes

- The child uses the current venv's `sys.executable -c` to run a pure-ASCII script (venv bundles `tkinter 8.6`; no new dependency) — **never calls `Tk()` inside a uvicorn thread**;
- Windows uses `CREATE_NO_WINDOW` to avoid a console flash; `root.withdraw()` + `-topmost` keeps the dialog on top;
- parent/child JSON over stdin/stdout uses `ensure_ascii=True` in both directions so Chinese paths/titles never depend on the Windows console code page;
- timeout uses `process_utils.kill_process_tree`; the concurrency lock is released in `finally`;
- the endpoint never reads file contents or writes to disk; returned paths are only for `refs`; pytest mocks the subprocess boundary and never opens a real GUI.

---

## 10. Dynamic Per-Room Model & Reasoning Effort (v1.10)

> Implementation: `backend/main.py`, `backend/hub.py`, `backend/database.py` (`room_agent_models` table), and each adapter's `describe_model_capabilities()`; the frontend renders dynamically via `AgentModelDrawer.jsx`. v1.10 is purely additive; existing endpoints and message shapes are unchanged.

### 10.1 Read room model capabilities (any valid token)

`GET /api/rooms/{room_id}/agent-models`

- Auth: any valid role token (`owner` / `xiaoqi` / `xiaoyu` may read); missing room returns `404`.
- Response:

```json
{
  "room_id": "R-...",
  "agents": [
    {
      "agent_id": "xiaoyu",
      "display_name": "Xiaoyu",
      "adapter": "headless",
      "provider": "deepseek-official",
      "model": "deepseek-flash",
      "reasoning_effort": "low",
      "default_model": "deepseek-flash",
      "default_reasoning_effort": "low",
      "available_models": ["deepseek-flash"],
      "available_efforts": ["off", "low", "high", "max"],
      "can_switch_model": true,
      "can_switch_effort": true,
      "editable": true,
      "locked": false,
      "lock_reason": "",
      "apply_scope": "next_turn",
      "source": "default"
    }
  ]
}
```

- Field semantics: `source` is `default` (runtime default / room-type default) or `room` (persisted per-room override); `apply_scope` is `next_turn` / `new_session_only` / `restart`; `locked=true` entries include `lock_reason`.
- Capability differences:
  - `antigravity_q1` (Xiaoqi / Q1): cannot switch inside the current session; `locked=true`, `editable=false`, `apply_scope="new_session_only"`, `available_models=[]`, `available_efforts=[]`, with a `lock_reason` explaining that model/effort can only be chosen when opening a new session.
  - `headless` (Xiaoyu / DSH): `can_switch_model=true`, `can_switch_effort=true`, `apply_scope="next_turn"`, `available_efforts=["off","low","high","max"]`; `available_models` comes from `CORAL_DSH_AVAILABLE_MODELS` (default `["deepseek-flash"]`); default effort follows room type: `chat=low`, `task/discuss=high`, `task/code=max`.
  - Unsupported adapters such as `manual` / `mock` return a locked entry with a reason.

### 10.2 Update model / reasoning effort (`owner` only)

`PUT /api/rooms/{room_id}/agent-models/{agent_id}`

- Auth: `owner` only (missing/invalid token 401, non-owner 403); unknown `agent_id` returns `404`.
- Request body (`extra="forbid"`, at least one field required):

```json
{"model": "deepseek-flash", "reasoning_effort": "high"}
```

- Validation and errors:
  - `422`: empty body, unknown fields, invalid field type/length, `model` not in `available_models`, `reasoning_effort` not in `available_efforts` (including values such as `medium` outside `off/low/high/max`);
  - `409`: target agent is locked (e.g. Q1 `new_session_only`) or the adapter rejects switching;
  - `404`: room or agent does not exist.
- Success returns the same shape as `GET` (`{"room_id", "agents"}`) with the updated entry marked `source="room"`; overrides persist in the `room_agent_models` table across restarts and cascade-delete with the room.
- Side effects: writes an `agent_model_updated` audit (`agent_id` / `old_model` / `old_reasoning_effort` / `model` / `reasoning_effort` / `source` / `updated_at`) and broadcasts the WS `agent_models_updated` event (see §4).

### 10.3 Dispatch application and audit observability

- Changes never interrupt an in-flight dispatch and take effect on the next dispatch: `DispatchContext` carries `model` and `reasoning_effort`; locked agents are rejected before persisting.
- DSH `--patch` overlays: the backend pre-generates complete `(provider, model, reasoning_effort)` YAML files under `<dsh_home>/overlays/`, tracking a SHA-256 baseline of `<dsh_home>/profiles/headless/cordis.patch.yml`; when the baseline changes, overlays are regenerated and stale ones cleaned; the child command receives `--profile headless --patch <overlay> --json`.
- `billion-context` state isolation: DSH child processes receive `BILI_SESSIONS_DIR=<DSH_HOME>/billion_context_sessions` so the plugin SQLite store is not shared with desktop DSH.
- Token usage: parses and sums `usage` from DSH NDJSON `status/step_end` events and counts `tool_call` events; `dispatch_completed` audits record `configured_model`, `reasoning_effort`, and `token_usage` (`inputTokens` / `outputTokens` / `totalTokens` / `cacheReadTokens` / `cacheWriteTokens` / `reasoningTokens` / `steps` / `tool_calls`); responses and logs never expose secrets.
- Implementation boundary: only whitelisted capability values are accepted; overlays are generated solely from the fixed profile baseline and validated parameters, never from client-supplied paths or arbitrary config; pytest uses fake child processes and never calls a real model.

---

## 11. Room Rename (v1.11, `owner` only)

`PUT /api/rooms/{room_id}/title`

- Auth: `owner` only (missing/wrong token 401, non-owner 403).
- Request body (`extra="forbid"`):

```json
{"title": "New room name"}
```

- Validation and errors:
  - `422`: missing `title`, non-string `title` (including `null`), unknown fields, empty after trim, or trimmed length > 200 characters;
  - `404`: room does not exist;
  - `409`: room is in the deletion flow.
- Success returns `{"room": Room}` with the trimmed `title`; if the trimmed title equals the stored value, it is an idempotent no-op: no `version` bump, no audit row, no WS broadcast.
- On an actual change: `version+1` and `updated_at` are updated, a `room_title_updated` audit is written (`{"from": "<old title>", "to": "<new title>"}`), and the existing WS `room_updated` event is broadcast (`{"event": "room_updated", "room": Room}`).
- Only `title` (plus `version`/`updated_at` on change) and the audit row are touched; `room_type` / `status` / permissions / `workspace` / messages / reports / summary files are unchanged, and no dispatch is triggered.
