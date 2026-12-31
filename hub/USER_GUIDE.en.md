# Coral Chat Hub — User Guide 🐱🐋

**[中文](./USER_GUIDE.md) | [English](./USER_GUIDE.en.md)**

> **Version**: v0.6.1 line (Backend `v1.1.0` / API Contract [`API_CONTRACT.en.md v1.11`](./API_CONTRACT.en.md))  
> **Features**: Dual-AI automated collaboration + free chat rooms + rich Markdown/math bubbles (dual-layer math compatibility) & read-only file preview + compact composer & native reference drawer + per-room model & reasoning effort + Dynamic Island minimal header & inline room rename + room-scoped persistent sessions + multi-stage & auto-parallel loop + 3-tier permissions + explicit room deletion & archive manager + unified config paths (Plan B) + ⚙️ Settings Center (Token / Role Switcher / Appearance / Storage Paths) + bilingual docs + persona memory injection  
> **Hub directory**: `<project-root>\hub\`  
> **In one sentence**: A local-only, loopback three-member group chat running on your machine — you (**Owner**) post a task and set a turn limit, while **Xiao Qi** (via Antigravity) and **Xiao Yu** (via DeepSeek Harness CLI + `DEEPSEEK_API_KEY`) collaborate, cross-review, sign off jointly, and deliver a structured summary.

---

## 1. Starting & Stopping (1 Command)

Open PowerShell and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\hub\start_hub.ps1
```

When you see these green lines, the platform is ready:
- **Frontend UI**: `http://127.0.0.1:5173`
- **Backend API**: `http://127.0.0.1:8765`
- **Adapters ready**: `xiaoqi_q1_ready=True  xiaoyu_headless_ready=True`

> **Dry-run check**: Append `-CheckOnly` to verify Python, `npm`, config files, port availability, and **read-only environment diagnostics** (presence, length, source, and whether host sandbox guard variables are detected — **never prints values**) without starting services.  
> **Stopping**: Return to the PowerShell window and press **`Ctrl + C`** so both backend and frontend shut down cleanly (avoid closing the window directly to prevent stray background processes).

---

## 2. First-Time Browser Setup (Once per Tab)

1. Open `http://127.0.0.1:5173` in your browser.
2. Click the **⚙️ Settings icon** at the top-right of the sidebar and stay on the **Token 登录 (Token Login)** tab (you can also switch between `owner / xiaoqi / xiaoyu` using the role switcher at the top of this tab; the bottom-left pill in the sidebar is a static display of the currently active role).
3. Open your locally generated token file (created on first backend start):
   `hub\data\tokens.local.json`
   It holds three random bearer tokens:
   - `owner` (highest privilege)
   - `xiaoqi` (Xiao Qi agent)
   - `xiaoyu` (Xiao Yu agent)
4. Paste the three tokens into their inputs (filling only `owner` is enough to create rooms and send instructions; filling all three lets you switch perspectives or post manually), then click **保存并重连 (Save & Reconnect)**.
5. Confirm the top status pill shows green **Live WS**, and both adapter indicators show ready:
   - **🐱 Q1: 已就绪 (Ready)**
   - **🐋 DSH: 已就绪 (Ready)**
   Tokens are stored only in the current browser tab's `sessionStorage` and are never uploaded.

> **Appearance & Storage settings**: Inside the same **⚙️ Settings** dialog, the **外观 (Appearance)** tab controls dark/light theme, Liquid Glass tint slider (`0–100%`), and reduced-transparency fallback in real time. The **存储位置 (Storage Paths)** tab lets `owner` inspect/update 6 whitelisted path keys (defaults, source badges, env-lock indicators, reset-to-default, confirmation prompt); saving writes config files only and takes effect after **restarting `start_hub.ps1`** (no automatic data migration; `CORAL_HUB_DIR` is not editable from UI).  
> **No backend running?** Click the status pill to switch to **演示模式 (Demo Mode)** for a zero-cost UI preview!

---

## 3. Running Dual-AI Meetings (6 Everyday Steps)

1. **Ensure the active role is `👑 owner`**: Check the static role chip at the bottom-left of the sidebar (next to **归档管理 / Archives**). Switch roles inside **⚙️ Settings → Token 登录**. Only `owner` can create rooms, start/pause/stop, change permissions, edit storage paths, start new stages, or permanently delete archives.
2. **Click「➕ 新建协作房间」(New Room) and choose room type & permission mode**:
   - **🎯 Task Room (turn-limited + dual sign-off)**: Ideal for algorithms, architecture, code changes, or audits. Set title, prompt, and max turns (default `6`). Once both agents complete `ready_to_finish -> approved_done`, the room exports a read-only summary to `tasks\<room_id>_summary.md` (SQLite remains the single source of truth).
   - **💬 Free Chat Room (unlimited turns)**: Ideal for casual Q&A and open chat. Displays `∞` turns and uses a **per-wave burst limit (default `2`)** to prevent runaway loops:
     - `@小七` wakes Xiao Qi for 1 reply;
     - `@小雨` wakes Xiao Yu for 1 reply;
     - No mention or mentioning both wakes each agent once, then waits for your next message.
   - **Three permission tiers**:
     - **`read_only`** (default for discuss/chat rooms, safest);
     - **`workspace_rw`** (default for `code` mode, bound to `rooms\<room_id>\workspace\`);
     - **`full_rw`** (⚠️ high-risk unrestricted read/write; requires explicit secondary confirmation checkbox; never expose secrets or delete historical archives).
     - **Honest enforcement boundary**: Under `workspace_rw`, Xiao Yu uses process-level `workspace-write` sandboxing (with OS `%TEMP%` as DSH's built-in exception), while `full_rw` runs unrestricted. Xiao Qi's Antigravity Q1 adapter uses prompt-level soft constraints with default host tool permissions.
3. **Watch live rich bubbles & preview files safely**:
   - Chat bubbles support **Markdown, GFM tables, task lists, syntax-highlighted code blocks, GitHub Alerts (`NOTE/TIP/IMPORTANT/WARNING/CAUTION`), and KaTeX math**: inline `$...$` and standalone display `$$...$$` are recommended; since v0.6.1, `\(...\)` / `\[...\]` are also auto-normalized with display-block spacing and list indentation handled, code fences/inline code are preserved, and `rehypeKatex` errors no longer crash the bubble (the raw view still shows the original text).
   - Clickable **`file://` links** and **`refs` chips** open an in-app **read-only file preview modal** (UTF-8 text up to 512 KiB; raster images `png/jpg/jpeg/webp/gif` up to 8 MiB; SVG blocked).
   - Preview enforces a **read-only + sensitive blacklist** boundary: **all three permission modes (`read_only` / `workspace_rw` / `full_rw`)** allow read-only preview of non-sensitive text and raster images across the current room's `workspace/`, `hub/` source tree, `project` root, and arbitrary `local` folders/drives. `.env`, keys, `tokens.local.json`, `q1_bridge.local.json`, `*.local.json`, databases, diaries, `.venv`, `node_modules`, `hub/data/`, other rooms' `workspace/`, `inbox/`, `backups/`, `data_dir`/`dsh_home`/`tasks_dir`/`archive_dir`, and symlinks/traversals remain blocked with HTTP 403.
   - The centered **Dynamic Island** at the top of the page reflects the current state by priority (waiting for owner / error / WS offline / protocol gate / parallel & serial working / paused / completed / idle); hover or click to expand a two-row control drawer below (row 1: metadata and inline stop criteria; row 2: action buttons). The top-right turn progress meter is followed by the WiFi connection indicator and a minimal **`+`** extend button, with the red emergency-stop button beside them; clicking the room title lets `owner` rename inline (Enter/blur saves, Esc cancels). When one agent submits **`ready_to_finish`** and the other approves **`approved_done`**, the room completes dual sign-off into **`COMPLETED`** and exports the summary card.
4. **Steer mid-flight, pause, extend, emergency-stop, or start a new stage**:
   - **Native file/folder picker & compact composer**: Click the circular **`+`** button at the top-left of the message editor to open the frosted drawer with **引用文件 (Reference Files, multi-select)** and **引用文件夹 (Reference Folder, single-select)**, launching the native Windows Explorer dialog and attaching real absolute paths as removable chips (requires Live mode + `owner` token; click file chips to preview, folder chips to copy path). The message `kind` selector is collapsed into a compact **🏷 icon button** next to `+`, and the redundant "Send as Owner" label has been removed. The manual `refs` input is gone (chips are the single source), and `reply_to` is shown only for dual-sign kinds (`approved_done` / `approve_parallel`) or when a value already exists.
   - **Per-room model & reasoning effort**: The **four-point star (`✦`) button** to the right of `+` opens the "Model & Reasoning Effort" drawer, rendered dynamically from the room's real agents: Xiaoqi Q1 is locked in the current session (🔒; only switchable on a new session), while Xiaoyu DSH allows `owner` to pick the model and `off / low / high / max` effort (defaults: chat `low`, discuss `high`, code `max`). Changes do not interrupt the current turn and **apply next turn**; overrides persist with the room across restarts and are cleaned up on room deletion.
   - Send a message anytime (`Ctrl + Enter`) to interrupt the active turn and steer the next speaker. If an agent raises `needs_owner_input`, the room pauses automatically waiting for your reply.
   - Hit turn limit (`PAUSED_LIMIT`) → click the minimal **`+`** button beside the turn progress meter to add 2 turns.
   - Take a break → **「⏸ 暂停」** / **「▶ 启动/恢复」**.
   - Abort immediately → red **「⏹ 急停并汇报」** kills active subprocesses and produces a partial report.
   - Continue inside a completed room → **「✨ 开启新阶段」** keeps prior stage dual sign-offs immutable while reusing existing context.
5. **Parallel windows (`⚡ 自动并行`) & protocol gate check (`🛡️ 门禁体检`)**:
   - Toggle **「⚡ 自动并行：开 / 关」** in a task room (off by default; turning it on does not immediately run in parallel).
   - Agents first align interfaces, plans, and single-writer boundaries in serial `SYNC`; only after `ready_to_parallel -> approve_parallel` dual sign-off does the backend open an `async_window` with Barrier convergence review.
   - Click **「🔁 强切串行」** to abort an active parallel window back to `SYNC`; click **「🛡️ 门禁体检」** to inspect protocol files, SHA-256 `ref_hashes`, and `STALE` status read-only.
6. **Deleting rooms & Archive Management**:
   - Room deletion lives exclusively on each **sidebar room row's trash icon** (the duplicate header button was removed in v0.3).
   - By default, deleting a room **preserves** `tasks\<room_id>_summary.md` and the room workspace. Optionally move workspaces into the archive box (`archive\deleted_workspaces\`), manageable from **「归档管理」** at the bottom-left with a two-step permanent-delete confirmation.

---

## 4. Memory, Persistent Sessions & Bridge Maintenance

- **Room-scoped persistent sessions**:
  - Completing (`COMPLETED`), pausing (`PAUSED_*` / `PAUSED_LIMIT`), and advancing stages (`new-stage`) **never close or archive** agent sessions — the next stage reuses the same conversation incrementally.
  - Sessions are only closed best-effort on **explicit room deletion (`DELETE`)**.
  - Remote 404, manual archival, or switching Q1 model tier still triggers automatic self-healing with a new session (previously archived legacy sessions are not force-unarchived).
  - **Restart `start_hub.ps1`** after backend code updates; refresh browser (`Ctrl + F5`) after frontend updates.
- **Unified configuration & dynamic paths (Plan B)**:
  - `GET /api/health` exposes read-only `paths` (zero secrets) so the frontend displays actual configured directories instead of hardcoded drive letters.
  - `sync_q1_bridge.py`, `hook_sync_q1.py`, and `live_q1_smoke.py` all follow `CORAL_HUB_DATA_DIR` and load `hub/.env`, `hub/.env/config.txt`, and `hub/backend/.env`.
- **Dynamic persona & diary injection**:
  - The public build ships with no personal host paths; optionally configure `CORAL_XIAOQI_SKILL_PATH`, `CORAL_XIAOQI_DIARY_PATH`, `CORAL_XIAOYU_SKILL_PATH`, and `CORAL_XIAOYU_DIARY_PATH` to load local `SKILL.md`/diary files read-only (missing files silently yield empty strings, or set `CORAL_DISABLE_MEMORY_INJECTION=1`). Changes hot-reload on the next turn.
- **Xiao Yu (`DEEPSEEK_API_KEY`)**: Stored permanently in `hub\.env\config.txt` (or `hub\.env` / `hub\backend\.env`).
- **Xiao Qi (Antigravity Q1 bridge & auto-healing)**: Lifecycle hook (`hooks.json`) silently refreshes the loopback address/CSRF token when Antigravity opens or starts a turn; stale ports automatically trigger 1 rediscovery retry.

---

## 5. Xiao Qi (Antigravity Q1) Model ID Reference

> **Single source of truth**: `VALID_Q1_MODELS` in `hub\xiaoqi_adapter\antigravity_q1.py` (shared by `sync_q1_bridge.py` and `backend\main.py`).  
> **Rule**: Antigravity's local `CreateConversation` API accepts lowercase hyphenated IDs or short aliases only (not UI display names like `"Gemini Neon (High)"`, which return HTTP 400).

### Switching Model Tier

```powershell
hub\.venv\Scripts\python.exe hub\xiaoqi_adapter\sync_q1_bridge.py --model <MODEL_ID>
```

No hub restart is needed. Switching model tier triggers a fresh persistent session on the next turn while retaining room context via the index cache.

### Short Aliases

| Alias | Observed Host Resolved Model | Notes |
|---|---|---|
| `flash` (default) | `gemini-4-hydrogen-tiered-high` | Balanced daily default |
| `pro` | `gemini-helium-tiered-xhigh` | Heavy reasoning |
| `flash_lite` | `gemini-3.5-flash-lite` | Lightweight / low cost |

### Allowed Explicit Model IDs (`VALID_Q1_MODELS`)

| Family | Explicit Model IDs | Notes |
|---|---|---|
| **Gemini Neon** | `gemini-4-neon-low`<br>`gemini-4-neon-medium`<br>`gemini-4-neon-high` ✅<br>`gemini-4-neon-xhigh` | General flagship |
| **Gemini Helium** | `gemini-helium-low`<br>`gemini-helium-medium`<br>`gemini-helium-high`<br>`gemini-helium-tiered-high`<br>`gemini-helium-tiered-xhigh` ✅ | Deep reasoning |
| **Gemini Hydrogen** | `gemini-4-hydrogen-low`<br>`gemini-4-hydrogen-medium`<br>`gemini-4-hydrogen-high`<br>`gemini-4-hydrogen-xhigh`<br>`gemini-4-hydrogen-tiered-high` ✅<br>`gemini-4-hydrogen-tiered-xhigh` | Balanced cost/quality |
| **Flash / Lite** | `gemini-3.5-flash-lite` ✅<br>`gemini-3.8-flash-tiered` | Fast & frugal |

### Intentionally Blocked / Unlisted Host IDs

- **Blocked by whitelist** (quota protection): `gemini-4-carbon-low`, `gemini-4-carbon-medium`, `gemini-4-carbon-high`.
- **Not yet whitelisted**: `claude-sonnet-5-5-{low,medium,high}`, `claude-opus-5-5-{low,medium,high}`.
- **Xiao Yu side**: DSH Headless pins `provider: deepseek-official`, `model: deepseek-flash`, `reasoningEffort: max` in isolated `cordis.patch.yml`. Each Xiao Qi turn records `resolved_model` extracted from `transcript_full.jsonl`.

---

## 6. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Status pill shows disconnected | Backend is not running | Run `start_hub.ps1` (Section 1) |
| "New Room" button is disabled | Active role is `xiaoqi` or `xiaoyu` | Open **⚙️ Settings → Token 登录** and switch back to `owner` |
| HTTP 401 when sending messages | Missing or malformed token | Check `hub\data\tokens.local.json` and re-save in **⚙️ Settings → Token 登录** |
| Storage path save didn't take effect | Config edits never hot-swap running DB | Restart `start_hub.ps1` (copy `data_dir` contents first if you want existing history) |
| File preview returns 403/400 | Hit sensitive file/dir/symlink/other-room `workspace` blacklist or invalid path | Non-sensitive local files are readable in all 3 modes; verify target isn't `.env`/keys/DB/diary/sensitive dir and backend was restarted |
| Math didn't render | Invalid delimiters, or display math not isolated/indented inside a list | Use `$...$` inline and standalone `$$...$$` (v0.6.1 also auto-normalizes `\(...\)` / `\[...\]` and display spacing; code blocks/raw view remain untouched) |
| New stage started a fresh session | Backend wasn't restarted, model switched, or session was previously archived | Restart `start_hub.ps1` so room-scoped retention applies |
| Port 8765/5173 already in use | Previous launcher window still running | Close the old PowerShell window first |
| Xiao Qi turn hits `PAUSED_ERROR` | Antigravity restarted and old port expired | Open Antigravity, send a message (or run `sync_q1_bridge.py`), then click **▶ 启动/恢复** |
| Xiao Yu `workspace_rw` hits `SetNamedSecurityInfoW failed (Win32 5)` | Non-system drive `rooms\` inherits `Modify` only (lacks `WRITE_OWNER`) | Follow **Windows Non-System-Drive Workspace Permission Fix** below |
| Want zero-cost offline testing | Testing without spending quota | Choose `mock` adapters when creating a room, or use **演示模式 (Demo Mode)** |

### Windows Non-System-Drive Workspace Permission Fix (`Win32 5 / WRITE_OWNER`)

- **Typical error**:
  ```text
  sandbox-local: windows-acl workspace grant failed: Win32Error: SetNamedSecurityInfoW failed (Win32 5):
  grantWrite(<project-root>\rooms\<room_id>\workspace).
  The command did not run
  ```
- **Why does it block Xiao Yu (DSH) but not Xiao Qi (Antigravity)?**
  - DeepSeek Harness `workspace-write` invokes Win32 `SetNamedSecurityInfoW` before running commands to provision workspace ACLs, requiring the caller token to hold both **`WRITE_DAC` and `WRITE_OWNER`**;
  - Non-system Windows drives (e.g., `D:\` / `E:\`) commonly grant `Authenticated Users` only `Modify` (includes `WRITE_DAC`, **lacks `WRITE_OWNER`**). Under a filtered Medium-Integrity token, Administrators `FullControl` is not active, and NTFS ownership alone grants implicit `WRITE_DAC` but **not** implicit `WRITE_OWNER`;
  - Antigravity Q1 does not run that pre-launch ACL provisioning step, so it works with normal `Modify` access.
  - **Note**: Granting a non-inheritable ACE to a single `workspace` only fixes that one room — newly created rooms will still inherit `Modify` from `rooms\` and hit the same error again.
- **Recommended permanent fix (grant inheritable `FullControl` on `rooms\` once)**:
  1. **Back up existing ACLs first** (store outside Git):
     ```powershell
     icacls "<project-root>\rooms" /save "<backup-dir>\rooms_acl_before.icacls" /t /c
     ```
  2. **Grant inheritable `FullControl` for your user on `rooms\` only** (never modifies the drive root):
     ```powershell
     icacls "<project-root>\rooms" /grant:r "<DOMAIN\USER>:(OI)(CI)F"
     ```
     (Check `<DOMAIN\USER>` with `whoami`.)
  3. **Verify inheritance**: Run `icacls "<project-root>\rooms\<room_id>\workspace"` and confirm `<DOMAIN\USER>:(I)(OI)(CI)(F)` appears (applies to existing and future rooms automatically).
  4. **Rollback** (if you ever want to undo this explicit ACE):
     ```powershell
     icacls "<project-root>\rooms" /remove:g "<DOMAIN\USER>"
     ```
  5. **End-to-end check**: Switch the room back to **`workspace_rw`** and run a quick PowerShell command via Xiao Yu to confirm `Win32 5` is gone.
- **Alternative (no ACL changes)**: Move `CORAL_HUB_ROOMS_DIR` under your user profile (e.g., `%USERPROFILE%\CoralRooms`) in **⚙️ Settings → Storage Paths**, manually copy existing `rooms\`, and restart `start_hub.ps1`.

### Third-Party CLI Adaptation & Host Sandbox Troubleshooting (v0.5.1)

1. **Host safe-delete guard raising `SystemExit(1)` (e.g., launching Hub from a WorkBuddy/CodeBuddy terminal)**
   - **Symptom**: Posting messages returns HTTP 500 with `SAFE_DELETE_BULK_CONFIRM_REQUIRED` / `SystemExit: 1` in `backend.err.log`, or `pytest` passes every test yet exits with code 1.
   - **Cause**: Managed terminals may inject `sandbox-center-runtime-kit\shim` (`sitecustomize.py`) into `PYTHONPATH` plus `CODEBUDDY_SAFE_DELETE_*` guard variables, raising `SystemExit(1)` once deletions reach the threshold (50 by default).
   - **v0.5.1 two-layer defense**: `start_hub.ps1` strips that shim and clears `CODEBUDDY_SAFE_DELETE_*`, `CODEBUDDY_TOOL_CALL_ID`, `CODEBUDDY_CONVERSATION_*`, `CODEBUDDY_ROOT_REQUEST_ID`, and `GENIE_TRASH_DIR` before launch; backend `config.py`/`main.py`/`headless.py` call `scrub_sandbox_runtime_env()` again to disable any already-loaded shim and keep child CLIs clean; all 5 delete/cleanup sites in `context_cache.py` catch `SystemExit` to stay fail-open.
   - **Note**: If running `pytest` inside a managed terminal yields exit code 1, check whether the test suite actually failed or teardown hit the host safe-delete guard.
2. **PowerShell `Start-Process` error: `Item has already been added`**
   - **Cause**: Duplicate case-colliding proxy env vars inherited from POSIX-like/managed shells (e.g., both `HTTPS_PROXY` and `https_proxy`).
   - **Fix**: `start_hub.ps1` canonicalizes `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY` before launch (logging key names only, never proxy values).
3. **DSH upstream `STREAM_CLOSED` (SSE ended before `message_stop`)**
   - **Fix**: `headless.py` performs at most one bounded retry on exact transient stream errors (`STREAM_CLOSED`, `stream ended before message_stop`, or structured `TRANSPORT` error code) when stdout has no valid `final.text`, keeping the same `session_id`, verifying remaining `deadline` before the 2s wait, and recording `transient_stream_retry=true` in `backend_note`.
   - **Honest caveat**: If side-effecting tool calls already ran before the stream dropped, retrying on the same session may repeat them; the permanent fix belongs in DSH's `deepseek-official` retry policy.
4. **`ownership_manifest.json` behavior**
   - The protocol gate validates `ownership_manifest.json` fail-closed only when the file **already exists**; **the Hub does not auto-generate it when opening a parallel window**. When absent, parallel windows rely on the dual-signed agreement and task split (parallel prompts now state this conditionally).
5. **Env-presence diagnostics for third-party CLI adapters**
   - When diagnosing authentication failures, run `start_hub.ps1 -CheckOnly` to inspect presence, length, and source of key variables (catching cases where `BASE_URL` is injected without `API_KEY`). **Never print secret values in logs or chats.**

---

_Security note: Coral Chat Hub listens strictly on `127.0.0.1`. Sensitive and runtime files (`.env`, `tokens.local.json`, `q1_bridge.local.json`, `coral_hub.db*`, `data/`, `rooms/`, `tasks/`, `archive/`, `backups/`) are excluded by `.gitignore` and must never be committed to Git._
