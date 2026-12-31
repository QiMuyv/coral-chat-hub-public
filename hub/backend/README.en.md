# Coral Chat Hub · Backend (Phase 1–3.3)

[中文](./README.md) | [English](./README.en.md)

> Owner: Xiaoyu (DeepSeek Harness adapter) | Reviewer / Frontend: Xiaoqi (Antigravity & frontend)  
> API contract: [`hub/API_CONTRACT.md`](../API_CONTRACT.en.md) (v1.11, backward compatible with v1.0–v1.10; v1.6 completed parallel/gate contracts, v1.7 added `/api/health.paths`, v1.8 added owner-only storage path configuration `GET/PUT /api/config/paths`, v1.9 added owner-only native file/folder picker `POST /api/dialogs/pick-paths`, v1.10 added per-room `GET/PUT /api/rooms/{room_id}/agent-models...` dynamic model & reasoning effort, v1.11 added owner-only room rename `PUT /api/rooms/{room_id}/title`)  
> Status: Phase 1–3.3 core capabilities are all implemented (dual-sign state machine, free chat rooms, scoped write permissions, Q1 reconnect self-healing, room-scoped persistent sessions, sync/parallel loop + protocol gate, rich chat bubbles and read-only file preview); Plan B config unification, the v0.3 storage-path configuration API, the v0.4 all-mode read-only preview relaxation, the v1.9 native picker, v0.5.1 host/sandbox env scrubbing, derived-cache fail-open, bounded `STREAM_CLOSED` retry, launcher proxy dedupe/read-only diagnostics, and conditional manifest wording, v0.5.2 per-room model/effort API, DSH `--patch` overlays, token-usage audits, `BILI_SESSIONS_DIR` isolation and B-010 stale-dispatch cleanup broadcasts, v0.6.0 room rename with `room_title_updated` audits/`room_updated` broadcast, plus the v0.6.1 shared output-template math format rule (no new API) are implemented: in-config `CORAL_HUB_DIR` redirection, read-only `/api/health.paths`, `start_hub.ps1` three `.env` candidates + `CORAL_HUB_DATA_DIR` parsing, full `.env.example` template, owner-only 6-path read/write with targeted atomic rewrite, `native_picker.py`, and `scrub_sandbox_runtime_env()`; see §5 for tests.

A pure-local (`127.0.0.1` only) FastAPI backend: SQLite WAL single source of truth, transactional state machine, Outbox dispatch, `MockAdapter`, `ManualAdapter`, official DSH `HeadlessCliAdapter` (`DEEPSEEK_API_KEY` + `coral-control` structured dual sign-off), Antigravity Q1 `AntigravityQ1Adapter` (hot-refresh Q1 bridge), write-scope approvals, realtime WebSocket broadcast, and one-way Markdown export on completion/pause.

> This repository is a **sanitized public edition**: local paths, personal data, and internal document references have been removed; examples use `C:\CoralChatHub` as a placeholder.

---

## 1. Directory & Deliverables

```text
hub/
├─ .env/                            # local runtime config (untracked; recommended config.txt layout with DEEPSEEK_API_KEY / CORAL_DSH_COMMAND)
├─ start_hub.ps1                    # Windows one-click launcher (backend 8765 + frontend 5173; prints no secrets/tokens)
├─ backend/
│  ├─ main.py                       # FastAPI entry, auth dependencies, REST + WebSocket, CORS/Origin validation
│  ├─ hub.py                        # state machine, Outbox dispatch, recovery, reports, message rules, parallel/storage config
│  ├─ storage_config.py             # owner-only storage path preview/validation/atomic config rewrite (v0.3)
│  ├─ database.py                   # SQLite WAL schema (rooms/messages/dispatches/audit_events/approvals/reports/auth_tokens etc.)
│  ├─ security.py                   # local 3-role high-entropy Bearer tokens (DB/memory store SHA-256 only)
│  ├─ events.py                     # in-process WebSocket room broadcast
│  ├─ reports.py                    # ReportCard + Markdown archive export
│  ├─ config.py                     # path/secret/timeout parsing + env_sources provenance (default 600s / 1200s)
│  ├─ native_picker.py              # owner-only native file/folder picker (isolated tkinter child process, v1.9)
│  ├─ context_cache.py              # room-scoped derived context cache (index.md / chunks / optional mirror)
│  ├─ file_preview.py               # read-only preview allow-list, blacklist and size/type checks
│  ├─ protocol_gate.py              # v0.2 protocol gate, schema validation, ownership manifest and STALE detection
│  ├─ process_utils.py              # Windows taskkill /T /F + psutil recursive process-tree kill
│  ├─ protocol_schemas/             # v0.2 protocol JSON Schemas (board/handoff/work_package etc.)
│  ├─ adapters/
│  │  ├─ base.py                    # Adapter.dispatch(ctx) / cancel(dispatch_id)
│  │  ├─ mock.py                    # offline scripted Mock: chat×2 → ready_to_finish → approved_done
│  │  ├─ manual.py                  # manual adapter: waits for the matching role token to post via API
│  │  └─ headless.py                # official DSH Headless CLI (NDJSON parse/resume/timeout kill/secret redaction)
│  ├─ requirements.txt
│  ├─ .env.example
│  └─ tests/                        # automated tests & smoke scripts using isolated TestClient / temp dirs / fake CLI (incl. test_agent_models.py / test_stale_dispatch_broadcast.py / test_room_title.py)
└─ data/                            # runtime data (untracked): coral_hub.db*, tokens.local.json, q1_bridge.local.json, context_cache, dsh_home
```

> The frontend lives in `hub/frontend/`; this backend never writes to that directory. Test/runtime data is resolved through `Settings` and excluded by `.gitignore`.

---

## 2. Environment & Startup

### 2.1 Dedicated virtual environment

```powershell
cd hub
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

Dependency versions: see `backend/requirements.txt` (Python 3.12+, FastAPI, uvicorn, psutil, pytest, httpx, websockets, etc.).

### 2.2 Configuring `DEEPSEEK_API_KEY` and the DSH CLI

```powershell
# Copy the template and fill it in (never paste real keys into chat or code)
Copy-Item '.\backend\.env.example' '.\.env\config.txt'
notepad '.\.env\config.txt'
```

- `DEEPSEEK_API_KEY` is read only from the startup environment, `hub\.env` (single file), `hub\.env\config.txt` (directory layout; supports `KEY=value` or `KEY：` with the value on the next line), or `hub\backend\.env`; **it does not read or modify** OS credential stores. Fill in your own local values.
- `HeadlessCliAdapter` passes the key only into the child process environment variable `DEEPSEEK_API_KEY`; it never writes logs, messages, or DB; error text is always passed through `redact()`.
- **DSH CLI resolution order**:
  1. `CORAL_DSH_COMMAND` (env var or `.env`, JSON string array; also accepts a plain command-line string);
  2. `dsh` on PATH (Windows `.cmd` / `.bat` invoked via `cmd.exe`);
  3. bundled official CLI fallback: when `DSH_NODE_EXECUTABLE` + `DSH_INSTALL_DIR\lib\bin.js` exist, run with `ELECTRON_RUN_AS_NODE=1`;
  4. if still missing, `HeadlessCliAdapter` fails closed with `ADAPTER_UNAVAILABLE`, the room moves to `PAUSED_ERROR`, and no fake reply is produced.
- `CORAL_DSH_COMMAND` example (replace placeholders with your installation paths):
  ```dotenv
  CORAL_DSH_COMMAND=["C:\\path\\to\\DeepSeek Harness.exe","C:\\path\\to\\resources\\app.asar\\dsh\\node_modules\\@deepseek-ai\\dsh\\lib\\bin.js"]
  ```
  When the adapter detects a `.js` inside `.app.asar` or an Electron launcher, it automatically adds `ELECTRON_RUN_AS_NODE=1`.
- Every Headless call uses fixed flags: `--profile headless --json [--session-id SID] --permission-mode read-only --approval-policy never -` (task body via stdin), working directory `rooms\<room_id>\workspace`, and `DSH_HOME` fixed to `<data_dir>\dsh_home` (isolated from local default profile; strips `DSH_PROFILE`, `DSH_WEB_URL`, etc.).
- On first call, the `sessionId` from the first NDJSON `session` event is stored in the room's `adapter_state_json`; subsequent turns in the same room automatically pass `--session-id` to resume the same persistent session.
- **Scoped write permission mechanism**: default stays strict `read-only` + `approval-policy never`; only when `room.write_scope` intersects the **latest** unexpired `owner` approval (and strictly stays inside `rooms\<room_id>\workspace`, passing escape and blacklist checks) does the Hub issue scoped write grants in `DispatchContext.effective_write_scope` (supports `POST /approvals/{id}/revoke`, taking effect **from the next turn**, without interrupting in-flight turns; the Antigravity Q1 side is a prompt-level soft constraint, not a process sandbox).
- Automated tests use `fake_headless_cli.py` for deterministic offline validation (missing-key fail-closed, NDJSON, session resume, timeout process-tree kill, secret redaction).

**Config variable quick reference (template: [`backend/.env.example`](.env.example))**

Load order (first loaded wins, `setdefault` semantics): **external process env > `hub\.env` (single file) > `hub\.env\config.txt` (directory layout; mutually exclusive with the single file) > `hub\backend\.env`**. All path variables accept relative or absolute paths; defaults are derived relative to the Hub location:

| Variable | Default / Description |
|---|---|
| `DEEPSEEK_API_KEY` | Required for Headless; injected only into the DSH child env, never into logs/DB/messages |
| `CORAL_DSH_COMMAND` | Official DSH CLI command (JSON string array or command-line string); when unset, falls back to PATH `dsh` → `DSH_NODE_EXECUTABLE` + `DSH_INSTALL_DIR` |
| `CORAL_HUB_DIR` | Defaults to `DEFAULT_HUB_DIR` (parent of backend); when set in local config, the current hub config is loaded first, then the target hub's `.env` candidates once |
| `CORAL_HUB_DATA_DIR` | Defaults to `<hub>/data` (root for `coral_hub.db*`, `tokens.local.json`, `q1_bridge.local.json`, `context_cache/`, `logs/`, `dsh_home/`) |
| `CORAL_HUB_TASKS_DIR` | Defaults to `<repo>/tasks` |
| `CORAL_HUB_ROOMS_DIR` | Defaults to `<repo>/rooms` |
| `CORAL_HUB_ARCHIVE_DIR` | Defaults to `<repo>/archive` (`/api/health.paths.archive_root` is its `deleted_workspaces` child) |
| `CORAL_DSH_HOME` | Defaults to `<data_dir>/dsh_home`; injected into DSH child as `DSH_HOME` |
| `CORAL_CONTEXT_CACHE_DIR` | Defaults to `<data_dir>/context_cache` |
| `CORAL_CONTEXT_CACHE_MIRROR` | Off by default; `1/true/yes/on` enables workspace mirroring |
| `CORAL_DISCUSS_TIMEOUT` / `CORAL_CODE_TIMEOUT` | Defaults `600` / `1200` seconds |
| `CORAL_XIAOQI_SKILL_PATH` / `CORAL_XIAOQI_DIARY_PATH` / `CORAL_XIAOYU_SKILL_PATH` / `CORAL_XIAOYU_DIARY_PATH` | Read-only persona/diary path overrides; nothing is loaded by default; missing files safely return empty |
| `CORAL_DISABLE_MEMORY_INJECTION` | `1/true/yes/on` disables all persona/diary injection |
| `CORAL_XIAOQI_MODEL` / `CORAL_Q1_AUTO_ARCHIVE` / `CORAL_ANTIGRAVITY_BRAIN_DIR` | Q1 bridge default model / auto-archive switch / brain dir override |
| `DSH_NODE_EXECUTABLE` / `DSH_INSTALL_DIR` | Bundled official CLI fallback when `dsh` is absent |

### 2.3 One-click start (loopback only, single worker)

**Recommended (one-click backend + frontend)**:
```powershell
# Run from the repository root
pwsh -NoProfile -File .\hub\start_hub.ps1
# Check environment only without starting:  -CheckOnly
```
The script checks the venv/dependencies/ports, starts the backend on `127.0.0.1:8765` and frontend Vite on `127.0.0.1:5173` in the background, writes logs to `<data_dir>\logs\`, and only prints the **paths** of `tokens.local.json` and `q1_bridge.local.json` (never tokens/API keys/CSRF); Ctrl+C stops both process trees. `start_hub.ps1` is aligned with backend config sources: parses config in order `hub\.env` → `hub\.env\config.txt` → `hub\backend\.env` with external env winning, supports reading `CORAL_HUB_DATA_DIR` from config or process env (relative paths resolved against Hub) and `CORAL_HUB_DIR` redirection; `-SmokeSeconds 4` is available for startup smoke tests.
`start_hub.ps1` is stored as **UTF-8 with BOM** and verified under both Windows PowerShell 5.1 and PowerShell 7; `conftest.py` uses an autouse fixture to scrub host `ANTIGRAVITY_*` / `CORAL_XIAOQI_*` env vars so tests stay offline and isolated.

Starting the backend alone:
```powershell
cd hub
.\.venv\Scripts\python.exe -m uvicorn backend.main:app `
  --host 127.0.0.1 --port 8765 --workers 1 --no-access-log
```

- **`--workers 1` is mandatory**: the Outbox scheduler and `asyncio` single-writer locks are in-process; SQLite transactions protect cross-process access, but multiple workers would each own scheduler tasks, which is not supported.
- `--no-access-log` reduces logs; `main.py` also installs a `token=***` redaction filter on `uvicorn` loggers (WebSocket connection logs never leak query tokens).
- Health check: `GET http://127.0.0.1:8765/api/health` → `{"status":"ok","version":"1.1.0","paths":{"project_root":"...","hub_root":"...","data_dir":"...","tasks_dir":"...","rooms_dir":"...","archive_root":".../archive/deleted_workspaces"},"adapters":{"xiaoqi":"antigravity_q1|manual|mock","xiaoyu":"headless|mock|manual","xiaoqi_q1_ready":false,"xiaoyu_headless_ready":false}}` (booleans dynamically reflect Q1 bridge config + Headless key/CLI availability; `paths` are read-only public absolute paths with no keys/tokens/CSRF).
- On first start, `hub\data\tokens.local.json` is created (three random high-entropy tokens `owner` / `xiaoqi` / `xiaoyu`, file mode 0600). Enter them in the frontend **⚙️ Settings → Token Login**; **never** paste tokens into chat/logs/code.
- CORS allow-list: `http://127.0.0.1:5173`, `http://localhost:5173`; WebSocket requires query `token`, and if `Origin` is present only localhost / 127.0.0.1 is allowed (non-browser clients may omit Origin but must still present a token).

---

## 3. State Machine & Security Guardrails

- **Room status**: `DRAFT → RUNNING → COMPLETED | PAUSED_LIMIT | PAUSED_BY_OWNER | PAUSED_ERROR`; `/start` resumes from `DRAFT/PAUSED_*`; `/extend` increases `max_turns` and can `auto_resume`.
- **Atomic reservation**: `_ensure_dispatch` checks `status='RUNNING' AND active_speaker IS NULL AND version=?` in a `BEGIN IMMEDIATE` transaction, then increments `turn_count`, sets `active_speaker=target`, inserts `dispatches(pending)` before launching the adapter; `max_turns` is a hard cap → `PAUSED_LIMIT`.
- **Anti-monologue**: based on `last_agent_sender`; same-agent consecutive turns are rejected (409) whether manual or automatic; owner interjection does NOT reset `last_agent_sender`; explicit `next_speaker` equal to the previous agent is also rejected.
- **Dual-sign termination**: `approved_done` must `reply_to` a same-room `ready_to_finish`, `sender != ready.sender`, and not already approved; on pass it immediately becomes `COMPLETED`, stops dispatching, generates a `ReportCard`, inserts `system/report` messages, and exports `tasks\<room_id>_summary.md` one-way.
- **Stale response blocking**: after adapter return, re-check `status='RUNNING' AND active_speaker=agent AND expected_seq=dispatch.expected_seq`; late responses after `/pause`, `/stop`, or owner interjection are marked `aborted` and discarded (no message, no next turn).
- **Outbox + crash recovery**: at startup, leftover `pending/running` dispatches are marked `unknown`, their rooms set to `PAUSED_ERROR`, and a stage report is generated; never silently replay. Timeout/exception/invalid adapter result: dispatch `failed`, room `PAUSED_ERROR`, reserved turn consumed, no automatic retry.
- **Process-tree kill**: timeout/stop calls adapter `cancel()`; Windows uses `taskkill /PID <pid> /T /F` + psutil recursion; POSIX uses process groups; children are started with `CREATE_NO_WINDOW`.
- **Stage reports**: `COMPLETED` and all `PAUSED_*` generate a ReportCard (room_id, progress, dual-sign references, deliverables, open_risks, archive path) and emit `report_ready`; `/stop` directly returns `{"room", "report"}`.
- **WS events**: `room_snapshot` (window snapshot on connect), `message_created`, `room_updated`, `dispatch_status`, `report_ready`, `collab_mode_changed`, `room_deleted`, matching API contract §4.
- **Read-only archive**: archives only add `tasks\<room_id>_summary.md`; existing historical documents or legacy inbox files are never modified.

---

## 4. REST / WS Contract Implementation Notes

Strictly aligned with [`hub/API_CONTRACT.md`](../API_CONTRACT.en.md):
- All object key sets match the contract examples: `Room` (including later additive fields `room_type/burst_limit/burst_remaining/waiting_for_owner/permission_mode/collab_mode/collab_state/auto_parallel_enabled/stage and pause anchors`), `Message`, `ReportCard` are asserted in tests with `set(keys)`; internal hidden fields (`initial_prompt`, `adapter_state_json`, etc.) are not exposed via API.
- `POST /api/rooms` supports `auto_start=true` (frontend default); the returned `room` already reflects the post-start/reservation state; `initial_message` is `owner/owner_cmd`.
- `GET /api/rooms` sorts by `updated_at DESC, id DESC`; `GET /api/rooms/{id}/messages` supports `after_seq`/`limit` (`1..500`) plus v1.4 window pagination (`tail/before_seq/mode/signals`).
- `POST /api/rooms/{id}/extend` with `auto_resume=true` can lift `PAUSED_LIMIT/PAUSED_BY_OWNER/PAUSED_ERROR/DRAFT` back to `RUNNING` (requires `turn_count < max_turns` and `next_speaker != last_agent_sender`).
- `room.expected_seq` is the "current last message seq" (including system/report messages); client-supplied `expected_seq` must match or returns 409. The `room` in responses is the latest snapshot after commit/reservation so the frontend can overwrite state directly.
- **Extra compatibility**: `adapter_xiaoyu` allows `manual` (for offline tests/manual control; frontend default remains `headless`); `adapter_xiaoqi` is `antigravity_q1|manual|mock` (backend default remains `manual` for legacy clients; the frontend defaults to `antigravity_q1`).
- `POST /api/rooms/{id}/messages` only accepts externally-safe kinds: `system`/`report` always rejected; `owner` may only send `chat|owner_cmd`; `xiaoqi/xiaoyu` may send `chat|proposal|review|evidence|ready_to_finish|approved_done`, and only under the `manual` adapter (rooms with automatic adapters can only be written by the adapter, preventing double writes).
- Owner interjection: if an automatic dispatch is in flight, abort it first (`aborted`, kill process/cancel task), then record the owner message while keeping `last_agent_sender`.

### 4.1 Phase 2 extensions (contract v1.1)

- `adapter_xiaoqi` adds `antigravity_q1`; `HubService` registers the real `xiaoqi_adapter.AntigravityQ1Adapter(bridge_file=hub\data\q1_bridge.local.json)`.
- **Q1 bridge endpoints** (refresh without restart):
  - `GET /api/adapters/xiaoqi/q1-bridge` (any valid token) → sanitized status (`configured/source/ls_address/project_id/brain_dir/model/auto_archive/updated_at`), **never echoes `csrf_token`**;
  - `POST /api/adapters/xiaoqi/q1-bridge` (`owner` or `xiaoqi` only; `xiaoyu` 403) → `save_q1_bridge` atomically persists and returns sanitized status; non-loopback address → 400; validation 422 errors also scrub the `csrf_token` input field to `***`;
  - `csrf_token` is added to the Hub-wide redaction set (loaded from existing config at startup + remembered on every submission); errors/audits/logs never leak it; the Q1 adapter also redacts CSRF itself.
- **Shared `coral-control` structured protocol**: `HeadlessCliAdapter` reuses `xiaoqi_adapter.protocol.build_turn_prompt` and `parse_structured_reply` (same protocol as `AntigravityQ1Adapter`); automatic adapter replies have the trailing `coral-control` block stripped and mapped to `kind=chat/proposal/review/evidence/ready_to_finish/approved_done`, `reply_to`, `refs`, `mentions`; malformed blocks silently downgrade to `chat`, invalid `approved_done` (missing/wrong `reply_to`, self-approval, duplicate approval) downgrades to `review`, and the state machine keeps a final hard block; Headless always uses `--permission-mode read-only --approval-policy never`.
- **Approval and controlled escalation endpoints (contract v1.3 §5.3)**: `POST /api/rooms/{id}/approvals` (owner only; supports `"@workspace"` expansion; `ttl_sec` 1..86400 default 1800); `POST /api/rooms/{id}/approvals/{approval_id}/revoke` (owner only; sets `status='revoked'`, **takes effect next turn**); `PUT /api/rooms/{id}/write-scope` (owner only; supports `"@workspace"`); `GET /api/rooms/{id}/approvals` (non-owner gets only `{"approvals":[...]}`; owner additionally gets `effective_write_scope / active_approval_id / active_expires_at / workspace_dir`). Effective grant = `room.write_scope ∩ latest active owner approval`, strictly limited to `rooms\<id>\workspace` in the first version.

### 4.2 Phase 3 extensions (contract v1.2)

- **Free chat rooms (`room_type="chat"`)**:
  - `Room` additive fields: `room_type` (`task|chat`, default `task`), `burst_limit` (1..6, default 2), `burst_remaining`, derived read-only `waiting_for_owner`; for `chat` rooms `max_turns` is forced to `0`, never `PAUSED_LIMIT`/`COMPLETED`, and `POST /extend` returns 409.
  - **Owner messages are the only wave starter**: in `chat`, `next_speaker` override returns 400 (targets come only from structured `mentions`); @ one agent → `burst_remaining=1` and the target may equal `last_agent_sender` (relaxed only for explicit mentions); no @ / both @ → `burst_remaining=burst_limit`, first speaker is one different from `last_agent_sender` (or `starter` with no history), strict alternation within the wave; every agent reply (including manual side) decrements by 1, and at zero `next_speaker=None` and the room waits quietly for the owner; owner interjection cancels in-flight work and resets the wave budget; `/start` starts a new wave for `DRAFT/PAUSED_*` or waiting chat rooms (body `starter` can pick the first speaker), and `auto_start` on DRAFT follows initial message `mentions`.
  - **Anti-accidental closure**: in `chat`, `ready_to_finish`→`chat` and `approved_done`→`review` (clearing `reply_to`) at persistence; `HeadlessCliAdapter` passes `room_type` during parsing, `AntigravityQ1Adapter` uses the same protocol, and the backend state machine normalizes a second time; `/pause` and `/stop` still produce stage reports and archives.
- **Explicit room deletion `DELETE /api/rooms/{id}?force=false&delete_summary=false&delete_workspace=true`**:
  - Owner only (non-owner 403, missing token 401, unknown room 404); in-flight dispatch (`active_speaker` / `pending/running` dispatch / active task) with `force=false` → 409; `force=true` first sets `PAUSED_BY_OWNER`, marks `aborted`, clears active/next/burst, kills process trees (**does not trigger `finalize_room` or generate new reports**), then deletes DB rows; a `RUNNING` room without in-flight work (waiting manual/owner) can be deleted directly.
  - `_deleting_rooms` tombstones prevent concurrent/late dispatches/finalize resurrection; `_ensure_dispatch`, `_commit_dispatch_result`, `_handle_dispatch_failure`, `finalize_room`, and `pause/stop/post/start/extend` all have delete guards; `_ensure_dispatch` safely returns None for deleted rooms; single `BEGIN IMMEDIATE` transaction cascade-deletes `approvals → reports → messages → dispatches → rooms`, retains `audit_events` and writes `room_deleted` (no body/secrets).
  - **ID reuse prevention**: persistent `room_id_seq(prefix,next_n)` atomically increments inside the create transaction; migration seeds from max suffix in `rooms` and `audit_events.room_id`; deleting the last room of the day keeps incrementing.
  - **Archive protection**: `tasks\<room_id>_summary.md` is kept by default; `delete_summary=true` deletes only when the DB-recorded `summary_path` exactly equals `(tasks_dir / f"{room_id}_summary.md").resolve()` and is a real non-symlink/junction plain file (never trusts client paths, no globbing); `rooms\<room_id>` is `rmtree`d only when the path is safe and not a link; file cleanup failures never roll back the DB, returning `summary_deleted=false`/`workspace_deleted=false` with a redacted warning; response `200 {"deleted":true,"room_id":"...","summary_deleted":bool,"workspace_deleted":bool}`.
  - WS: after the DB commit succeeds, broadcast `{"event":"room_deleted","room_id":"..."}` then call `EventBus.close_room(room_id, code=4004)` to close and unregister that room's connections; no further events for that room are broadcast.
- **Legacy DB migration**: after ensuring SCHEMA, `Database.__init__` runs `_migrate()` using `PRAGMA table_info(rooms)` + idempotent `ALTER TABLE ADD COLUMN` for three columns (old rows default `task/2/0`) and initializes/merges `room_id_seq`; original table data and WAL/FULL settings are unchanged; repeated startup is idempotent; unit tests verify migration and ID sequence using a temporary legacy DB copy.

### 4.3 Phase 3.1 extensions (Q1 reconnect self-healing Hub coordination)

- **`AdapterError.retryable`**: `backend\adapters\base.py` adds backward-compatible field `retryable: bool = False` (class default False, `__init__(*args, retryable=False)`); failure audit `dispatch_failed` carries `retryable`; the Hub does not auto-replay failed dispatches.
- **Failure report de-duplication**: `FAILURE_REPORT_COOLDOWN_SEC = 30.0` + in-process `self._failure_reports[room_id] = (fingerprint, monotonic_ts)`. `_handle_dispatch_failure` computes a fingerprint from redacted normalized `(code, error)` (UUID/hex/whitespace):
  - first failure / fingerprint change / cooldown expiry → `finalize_room` generates a `PAUSED_ERROR` report card and a `report` message, audit `failure_report_scheduled`;
  - same room + same fingerprint within the cooldown (e.g., immediate `/start` retry still unreachable) → still updates dispatch=`failed`, room=`PAUSED_ERROR`, `last_reason`, broadcasts `dispatch_status failed` + `room_updated`, but **skips `finalize_room`** (no new `report` message/`report_ready`/reports row), audit `failure_report_suppressed`;
  - clears on successful agent reply (automatic or manual post) and room deletion; dedup state is in-process memory.
- **End-to-end failure/report redaction**: `_sanitize_failure_text()` extends `_redact_secrets` by removing loopback/domain/IP:port, `port/端口 N`, bare `:NNNNN`, `csrf/csrf_token`, `session/session_id`, `authorization/bearer/api_key/token/ls_address` key-values and `fake-conv-* / sess-* / session-*` session IDs, and replacing stored `adapter_state_json` session_ids; used consistently for `dispatch.error`, `room.last_reason`, audits, WS `dispatch_status.detail`, ReportCard `open_risks`, and summary Markdown.
- **`GET /api/health` discovery summary**: calls Q1 adapter `discovery_status()`, keeps all legacy fields and adds:
  - `xiaoqi_q1_discovery`: only `ok|rediscovering|unavailable` (invalid values fall back based on configured);
  - `xiaoqi_q1_generation`: non-negative int (invalid → 0);
  - `xiaoqi_q1_last_refresh_at`: strict ISO timestamp validation, else `null`;
  - `xiaoqi_q1_ready` prefers `discovery_status().configured` else `_q1_status`; **never exposes `ls_address`, ports, `csrf_token`, `session_id`, project/brain, etc.**
- **Chat failure semantics**: `_ensure_dispatch` pre-increments `turn_count`; on failure it does not deduct `burst_remaining`, does not rewrite `next_speaker/last_agent_sender`, the room enters `PAUSED_ERROR` (never `COMPLETED`), no agent message is written; `/start` restarts a chat wave with a fresh `burst_limit` budget.

### 4.4 Persistent session lifecycle (room-scoped, "room lives, session lives")

- Persistent `adapter_state_json` binding is managed over the **room lifecycle**: `RUNNING`, `PAUSED_*`, `PAUSED_LIMIT`, `COMPLETED`, and across `new-stage` all skip `close_session()`, never archive or mark `invalidated/archived`, and keep `session_meta` + `last_delivered_seq`; cross-stage continues with incremental context (`context_mode=incremental`), and `session_meta.stage` only records the most recent served stage rather than invalidating the binding; `dispatch_completed.session_restarted` is also not falsely `True` due to stage changes.
- Only explicit `DELETE /api/rooms/{id}` calls `_close_sessions_for_room(reason="room_deleted")` (5s timeout, best-effort, failure never blocks room deletion); Q1 sessions are archived via `UpdateConversation(archived=true)` on room deletion.
- Self-healing fallback remains: Q1 `GetConversation` 404/archived, model profile switch still auto-create a session and bootstrap from the index; legacy sessions already `archived/invalidated` before the upgrade are not force-unarchived; cross-stage `approved_done` blocking rules unchanged.

### 4.5 Settings · Storage path configuration (v1.8 / v0.3, owner only)

- `GET /api/config/paths`: returns the 6 writable paths (`data_dir` / `tasks_dir` / `rooms_dir` / `archive_dir` / `dsh_home` / `context_cache_dir`) with `value` / `default_value` / `source` / `source_detail` / `locked_by_env` / `pending_restart` / `exists`, plus `config_file` / `config_files` / `restart_required` / `running_rooms` / `warnings`; `source` comes from `Settings.env_sources` (recorded at startup as `env` / absolute config file path / default, never inferred from `os.environ` at runtime); the read-only preview does not mutate process env.
- `PUT /api/config/paths`: `{"set": {...}, "reset": [...], "confirm": true}`, owner only; non-allow-listed/unknown fields/overlaps/invalid paths `422`, `locked_by_env` or missing `confirm` `409`; no actual change returns `200` without requiring `confirm`; `migrated` is always `false`; non-allow-listed keys such as `CORAL_HUB_DIR`, `DEEPSEEK_API_KEY`, `CORAL_DSH_COMMAND` are never read/written/echoed.
- Targeted atomic rewrite: write target is the first existing file among `hub/.env` file → `hub/.env/config.txt` → `hub/backend/.env` (creates `.env/config.txt` if none exists); `reset` removes the key from all candidate files; line-by-line preservation of comments / BOM / CRLF-LF / `KEY：` newline format and `CORAL_DSH_COMMAND` JSON lines, all untouched lines byte-identical; same-directory temp file → `fsync` → parse verification → `os.replace`; never hot-switches the running `Settings` / SQLite WAL, never auto-migrates old data, requires restarting `start_hub.ps1`; when `running_rooms > 0` saving is allowed with warnings.
- Tests: `backend/tests/test_storage_config.py` uses `tmp_path` fake configs exclusively (never touches real `.env`/data), covering owner auth 401/403, unknown/overlap/confirm 409/422, fullwidth colon + DSH line/BOM/CRLF preservation, cross-file reset, `locked_by_env`, path validation, noop, `pending_restart`, and no hot switch (`/api/health.paths` unchanged before/after).

### 4.6 Native file/folder picker dialog (v1.9, owner only)

- `POST /api/dialogs/pick-paths`: `{"mode": "files"|"folder", "initial_dir": string|null}` → `{"ok": true, "cancelled": bool, "paths": ["<absolute path>", ...]}`; owner only (missing/invalid token 401, non-owner 403); unknown fields/mode/invalid `initial_dir` 422; `files` multi-select, `folder` single-select; cancelled still returns 200; returned paths are `resolve(strict=True)`-validated and deduplicated (files must be files, folder must be a directory).
- `initial_dir` is optional; when non-empty it must be an existing absolute local directory path; relative/UNC/device/control chars/NUL/too long/file/missing paths are rejected; empty/whitespace is treated as omitted.
- The native dialog is opened by `native_picker.py` in a dedicated short-lived child process running `tkinter.filedialog` (**never call `Tk()` inside a uvicorn thread**); Windows uses `CREATE_NO_WINDOW`, `root.withdraw()` + `-topmost`; parent/child stdin/stdout JSON uses `ensure_ascii=True` pure ASCII to avoid console code-page issues for Chinese paths.
- Concurrency lock `threading.Lock(blocking=False)` allows one dialog at a time (busy returns `409 PICKER_BUSY`, released in `finally`); child timeout `180s` force-kills the process tree via `process_utils.kill_process_tree` and returns `504 PICKER_TIMEOUT`; spawn failure/non-zero exit/bad JSON/missing paths return `503 PICKER_UNAVAILABLE`.
- Returns only paths selected via the OS dialog; never reads file contents or writes disk; `backend/tests/test_native_picker.py` mocks the runner and `asyncio.create_subprocess_exec`, so **pytest never opens a real GUI**.

### 4.7 Host sandbox scrubbing, derived-cache fail-open and stream retry (v0.5.1)

- **Environment scrubbing**: `config.py:scrub_sandbox_runtime_env()` removes all `CODEBUDDY_SAFE_DELETE_*`, `CODEBUDDY_TOOL_CALL_ID`, `CODEBUDDY_CONVERSATION_*`, `CODEBUDDY_ROOT_REQUEST_ID`, and `GENIE_TRASH_DIR` variables, and drops only `PYTHONPATH` entries containing `sandbox-center-runtime-kit`; `main.py` calls it at import time and `adapters/headless.py::_build_env()` scrubs child env again. `start_hub.ps1` also performs pre-launch scrubbing, canonicalizes case-colliding proxy variables, and `-CheckOnly` reports presence/length/source only.
- **Derived-cache fail-open**: all 5 cleanup/delete sites in `context_cache.py` (`_atomic_write_bytes` temp-file `unlink`, `_sync_full` / `_sync_incremental` stale-chunk `unlink`, source/mirror `rmtree` in `delete()`) catch `SystemExit`, preserve the original exception, and never block the message path.
- **Single bounded `STREAM_CLOSED` retry**: only when `rc != 0`, there is no valid `final.text`, and the error matches exactly (`STREAM_CLOSED` / `stream ended before message_stop` / structured `TRANSPORT` error code) does the adapter retry once with the same `session_id`; remaining deadline is checked before the 2s wait and `backend_note` records `transient_stream_retry=true`. Caveat: if the failed turn already executed side-effecting tool calls, re-sending may repeat them; the root fix belongs in DSH's provider retry policy.
- **Tests**: 5 `test_runtime_env_sanitization.py` tests, 4 fail-open tests in `test_context_cache.py`, 5 retry tests in `test_headless_adapter.py`; `test_start_hub_config.py` covers launcher scrubbing, proxy deduplication, and diagnostics redaction under both PowerShell 5.1 and 7.

### 4.8 Dynamic per-room model & reasoning effort (v1.10 / v0.5.2)

- **API**: `GET /api/rooms/{room_id}/agent-models` (readable by any valid token) returns `{"room_id", "agents": [...]}` with `agent_id / display_name / adapter / provider / model / reasoning_effort / default_model / default_reasoning_effort / available_models / available_efforts / can_switch_model / can_switch_effort / editable / locked / lock_reason / apply_scope / source`; `PUT /api/rooms/{room_id}/agent-models/{agent_id}` (`owner` only, `extra="forbid"`, at least one field) validates against capability allow-lists and persists overrides in `room_agent_models`; locked agents (e.g. Q1 `new_session_only`) return `409`, invalid values/unknown fields/empty payload `422`, unknown agents `404`.
- **Defaults and capabilities**: Q1 `antigravity_q1` is locked in the current session (model/effort only selectable on new sessions); DSH `headless` switches `available_models` (from `CORAL_DSH_AVAILABLE_MODELS`, default `["deepseek-flash"]`) and `off / low / high / max`, `apply_scope="next_turn"`, defaults `chat=low`, `task/discuss=high`, `task/code=max`; updates never interrupt in-flight turns and apply to the next dispatch.
- **DSH overlays and state isolation**: pre-generates complete `(provider, model, reasoning_effort)` YAML under `<dsh_home>/overlays/` with a SHA-256 baseline of `profiles/headless/cordis.patch.yml`; baseline changes regenerate and clean stale overlays; child command receives `--profile headless --patch <overlay> --json`; injects `BILI_SESSIONS_DIR=<DSH_HOME>/billion_context_sessions` to isolate the `billion-context` plugin state.
- **Audit and broadcast**: updates write `agent_model_updated` audits and broadcast WS `agent_models_updated`; DSH `status/step_end` `usage` sums and `tool_call` counts are written to `dispatch_completed` audits' `token_usage` (with `configured_model` / `reasoning_effort`). `test_agent_models.py` mocks child processes and never calls a real model; B-010 stale-dispatch cleanup is covered by `test_stale_dispatch_broadcast.py` (broadcast `dispatch_status aborted` after commit across auto timeout and room-level stale cleanup paths).

### 4.9 Room rename (v1.11 / v0.6.0)

- **API**: `PUT /api/rooms/{room_id}/title` (`owner` only) with body `{"title": "..."}` (`extra="forbid"`, `StrictStr`, trimmed length 1..200); unknown room `404`, deleting room `409`.
- **Idempotency and side effects**: an identical title is an idempotent no-op (no version bump, no audit); a real change atomically stores the new title with `version+1` and refreshed `updated_at`, writes a `room_title_updated` audit (`{from, to}`), broadcasts the existing WS `room_updated` after commit, and triggers no dispatch or state transition.
- **Tests**: 4 tests in `test_room_title.py`, covering owner auth 401/403, trim validation 422, unknown/deleting room, identical-title no-op, and real-change version bump, audit, WS broadcast and zero dispatch side effects.

### 4.10 Math formatting rule (v0.6.1)

- **Shared constant and injection points**: `hub/xiaoqi_adapter/protocol.py` defines `MATH_FORMAT_RULE` (requiring inline `$...$`, display `$$...$$` with blank lines around standalone blocks and no list indentation, and avoiding `\(...\)` / `\[...\]`) and injects it into all four shared output templates: incremental chat, incremental task, full chat and full task.
- **Tests**: `test_protocol.py` adds `test_math_format_rule_included_in_all_shared_output_templates`, covering all four template modes and asserting the rule appears exactly once while keeping the `coral-control` block; `xiaoqi_adapter/tests` now has 30 tests.

---

## 5. Automated Tests & Smoke

All tests use isolated temporary directories and a fake CLI; no real `.env` / data / secrets are touched.

```powershell
cd hub
.\.venv\Scripts\python.exe -m pytest backend\tests xiaoqi_adapter\tests -q
```

Coverage:
- **Phase 1 / 2 / 3 acceptance**: Mock dual-sign 4-turn + report/archive, `max_turns` limit and `/extend`, auth/anti-consecutive/stale seq/self-approval/forged-kind checks, timeout/recovery/process-tree kill, pause/stop and late `aborted`, missing-key fail-closed, Headless fake-CLI integration and session resume, archive read-only protection;
- **Config & launcher**: `.env` candidate precedence, `CORAL_HUB_DIR` redirection, `CORAL_HUB_DATA_DIR`, `health.paths`, `start_hub.ps1` (PowerShell 5.1/7) parsing and BOM;
- **Free chat**: `burst_limit` waves, mentions/alternation/anti-closure, owner interjection resets budget, manual-side deduction;
- **Room deletion**: cascade cleanup, audit retention, archive protection, force kill, ID no-reuse, WS `room_deleted`;
- **Protocol gate & parallel**: schema/STALE/ownership validation, sync/async dual slots, automatic parallel open/Closer arrival/gate downgrade;
- **Persistent sessions & self-healing**: Q1/DSH session binding across stages, 30s failure report de-dup, health discovery redaction and port-drift self-healing;
- **File preview**: allow-listed roots, sensitive-file blacklist, symlink/junction, size/type checks, line anchors;
- **Settings & storage paths**: owner-only auth, source/locked/pending, fullwidth colon + DSH JSON line/BOM/CRLF preservation, cross-file reset, noop/confirm, path validation, no hot switch;
- **Native path picker (v1.9)**: owner-only auth 401/403, mode/unknown fields/`initial_dir` 422, files/folder/cancel/Chinese paths, busy lock 409 and release, bad result/child failure 503, timeout 504 process-tree kill (all mocked; never opens a real GUI).
- **Host sandbox & stream hardening (v0.5.1)**: 5 runtime-env scrubbing tests, 4 `context_cache` fail-open tests, 5 narrowed `STREAM_CLOSED` retry tests, and 15 `start_hub.ps1` dual-shell tests for env scrubbing/proxy dedupe/diagnostics redaction.
- **Dynamic models & stale dispatch (v0.5.2)**: room model/effort defaults, locked agents, authorization/validation errors, persistence and room cascade, DSH `--patch` overlay baseline and child args, `BILI_SESSIONS_DIR` injection, token-usage audit and WS broadcast; B-010 auto/manual stale-dispatch `aborted` broadcast and frontend thinking-pill cleanup regression tests.
- **Room rename (v0.6.0)**: `PUT /api/rooms/{room_id}/title` owner auth 401/403, trim validation 422, unknown room 404, deleting 409, identical-title idempotent no-op, and real-change `version+1`, `room_title_updated` audit, WS `room_updated` broadcast and zero dispatch side effects (4 `test_room_title.py` tests).
- **Math formatting rule (v0.6.1)**: all four shared output templates (incremental chat/incremental task/full chat/full task) inject `MATH_FORMAT_RULE`; `test_protocol.py` adds the four-template assertion and `xiaoqi_adapter/tests` now has 30 tests.

Full result: **218 passed, 1 skipped** (including 10 native-picker tests, all mocking the subprocess boundary and never opening a real dialog; including 4 room-rename tests and the v0.6.1 shared-template math format rule assertion).

Real uvicorn + WebSocket smoke:

```powershell
.\.venv\Scripts\python.exe backend\tests\live_smoke.py
```

Starts a real `uvicorn` subprocess on a random free loopback port, creates a Mock room, and uses a real `websockets` client to validate `room_snapshot`, the event stream, and ReportCard consistency.

---

## 6. Known Limitations / Follow-ups

- **Scoped write boundary**: first version only allows writes inside `rooms\<id>\workspace` (**Desktop or `tasks/` not writable**); requires non-empty intersection of `room.write_scope` and the latest active `owner` approval; revocation takes effect next turn; Antigravity Q1 side is prompt-level soft constraints + post-hoc hash verification, not a process sandbox.
- **Single worker**: `uvicorn --workers >1` is unsupported; `start_hub.ps1` provides one-click startup; crash recovery/DB backups/boot daemon remain future work.
- **Antigravity Q1 bridge dependency**: requires the Antigravity session-side local language server to stay alive and `q1_bridge.local.json` refreshed via `sync_q1_bridge.py` or `POST /api/adapters/xiaoqi/q1-bridge`; re-sync needed after restart.
- **Q1 structured output depends on model compliance**: if the model omits `coral-control`, it safely downgrades to `chat` instead of faking dual-sign/crashing the room; on `PAUSED_LIMIT` the owner can `/extend` or start a new topic.
- **Phase 3 boundary**: `chat` rooms do not auto-compress/clean history; single-wave bounded by `burst_limit≤6` + requiring a new owner message to start another wave; `delete_summary=true` permanently deletes archives (default false, frontend double confirms); `room_id_seq` persists per day-prefix and skips deleted IDs.
- **Phase 3.1 boundary**: failure report dedup uses an in-process 30s cooldown (after restart, the first same-fingerprint failure may report once again; cleared on success); `retryable` is audit-only, the Hub does not auto-replay failed dispatches (pre-send safe retries live inside the Q1 adapter); discovery summary comes from Q1 adapter's `discovery_status()`; `GET /api/adapters/xiaoqi/q1-bridge` still exposes sanitized `ls_address` (owner/xiaoqi bridge-management endpoint, not `/api/health`).
- **Persona/diary**: not loaded by default; paths must be explicitly configured through env vars; missing files safely return empty; `CORAL_DISABLE_MEMORY_INJECTION=1` disables all injection.

---

## 7. Frontend Integration Quick Reference

1. One-click start: from the repository root run `pwsh -NoProfile -File .\hub\start_hub.ps1` (equivalent separate commands in §2.3).
2. Open the frontend `http://127.0.0.1:5173`, enter `owner/xiaoqi/xiaoyu` from `hub\data\tokens.local.json` into **⚙️ Settings → Token Login** (the script only prints paths, never tokens).
3. When creating a room choose **🎯 Collaborative Task Room** (turn-capped + dual-sign) or **💬 Free Chat Room** (unlimited, `burst_limit` 1..6 default 2); for automatic engines choose `adapter_xiaoqi=antigravity_q1`, `adapter_xiaoyu=headless`; offline mode supports `manual/manual` or `mock/mock`.
4. Sidebar room-list 🗑️ room deletion: `tasks\<room_id>_summary.md` is kept by default with `delete_workspace=true`; `delete_summary=true` only when "also delete archive" is checked; running rooms require force confirmation.
5. Any 401/403/409 response is JSON `{"detail": "..."}`; frontend `api.js` parses accordingly.
