# Changelog

[中文](./CHANGELOG.md) | [English](./CHANGELOG.en.md)

> This repository follows semantic-versioning-style release notes; the internal API contract version (`hub/API_CONTRACT.md`) is versioned independently.  
> This file corresponds to the **sanitized public edition**: local paths, personal data, and internal document references have been removed; functionality matches v0.6.1.

## [v0.6.1] - 2026-12-31

### Added
- **Dual-layer math compatibility (Plan B)**: a new frontend pure preprocessor `hub/frontend/src/utils/mathUtils.js` (`normalizeMathMarkdown`) rewrites `\(...\)` to inline `$...$` and `\[...\]` to standalone display `$$...$$` before rendering (keeping blank lines around display blocks, handling multiline, adjacent display blocks and list indentation, while skipping code fences, inline code, unclosed/escaped math and blockquote lines); `MarkdownBubble.jsx` uses the preprocessor and sets `rehypeKatex` to `throwOnError: false` so math errors no longer crash an entire bubble; the `showRaw` source view keeps the original text.
- **Unified math-format prompt rule**: `hub/xiaoqi_adapter/protocol.py` adds shared constant `MATH_FORMAT_RULE` and injects it into all four shared output templates (incremental chat / incremental task / full chat / full task), requiring `$...$` and `$$...$$`, with display formulas surrounded by blank lines and kept out of list indentation, and avoiding `\(...\)` / `\[...\]`.
- **Test coverage**: `markdownPipeline.test.mjs` updates and expands regressions for `\(...\)`/`\[...\]`, multiline/adjacent/list-indented display math, code fences/inline code/unclosed/escaped cases and `throwOnError`; `test_protocol.py` adds 1 test asserting all four shared templates include the math format rule.

### Fixed
- **Math rendering robustness**: a math parse error in `MarkdownBubble` no longer crashes the whole bubble; the previously unsupported `\(...\)`/`\[...\]` forms are now auto-normalized for compatibility, while `$...$` / `$$...$$` remain the recommended syntax.

### Changed
- The sidebar version label and bilingual README / USER_GUIDE / backend README / frontend README / CHANGELOG are aligned to `v0.6.1`; the API contract remains **v1.11** (34 HTTP + 1 WS = 35 routes, no new API).
- The sanitized public edition syncs v0.6.1 math compatibility, tests and bilingual docs while continuing to remove local paths, personal data, and internal document references.

### Verification
- Full backend `pytest backend/tests xiaoqi_adapter/tests -q`: **218 passed, 1 skipped**; frontend `node --test` **39 pass, 0 fail** and `npm run build` pass.

## [v0.6.0] - 2026-12-30

### Added
- **Dynamic Island minimal header**: a centered, expandable "Dynamic Island" status capsule (`DynamicIsland.jsx` + pure state selector `dynamicIslandState.js`, 24 unit tests) aggregates waiting-owner-input, error, WS offline, protocol gate, parallel/serial working, paused, completed and idle states by priority; expanding reveals a two-row drawer below (metadata + inline stop criteria / action buttons).
- **Header control cleanup**: the backend WiFi connection indicator moves to the far top-right beside the turn progress meter; redundant room-status and "waiting for owner" labels are removed from the drawer; `+2 turns` collapses into a minimal borderless `+` button next to the turn meter.
- **Inline room rename (API contract v1.11, 35 routes)**: adds owner-only `PUT /api/rooms/{room_id}/title` (`{"title": "..."}`, `extra="forbid"`; trimmed length 1..200, identical title is an idempotent no-op; real changes write a `room_title_updated` audit and broadcast the existing WS `room_updated`); the room header supports click-to-edit inline rename (Enter/blur saves, Esc cancels, IME-safe); total routes rise to 34 HTTP + 1 WS = 35.

### Changed
- The sidebar version label and bilingual README / USER_GUIDE / backend README / frontend README / CHANGELOG are aligned to `v0.6.0`, with the API contract synced to v1.11.

### Verification
- Backend full `pytest`: **217 passed, 1 skipped**; frontend `node --test` **36 pass, 0 fail** and `npm run build` passed.

## [v0.5.2] - 2026-12-29

### Added
- **Dynamic per-room model & reasoning effort (API contract v1.10, 34 routes)**: adds `GET /api/rooms/{room_id}/agent-models` (readable by any valid token) and `PUT /api/rooms/{room_id}/agent-models/{agent_id}` (`owner` only). Capabilities are derived dynamically from the room's real agents: Xiaoqi Q1 stays locked in the current session (`new_session_only`; only selectable in a new session); Xiaoyu DSH can switch models (from `CORAL_DSH_AVAILABLE_MODELS`, default `deepseek-flash`) and effort `off / low / high / max` (defaults: chat `low`, discuss `high`, code `max`). Updates never interrupt in-flight turns and apply next turn; overrides persist in the `room_agent_models` table and cascade-delete with the room.
- **DSH `--patch` overlays & token-usage audits**: pre-generates complete YAML overlays per `(provider, model, reasoning_effort)` with a SHA-256 profile-baseline check; child processes run `--profile headless --patch <overlay> --json` and receive `BILI_SESSIONS_DIR` to isolate `billion-context` plugin state; parses `status/step_end` `usage` and `tool_call` counts into `dispatch_completed` audits' `token_usage` (with `configured_model` / `reasoning_effort`).
- **Model & reasoning-effort drawer (`AgentModelDrawer.jsx`)**: adds a circular frosted-glass four-point star (`✦`) button to the right of `+`; the drawer renders dynamically from `agents[]`; locked agents show 🔒 and a lock reason, while switchable agents open a cascading "Reasoning Effort" flyout and model picker leftward; `owner` updates sync live over WS `agent_models_updated`; the permission-tier button moves to the far right and opens leftward.
- **Stale-dispatch cleanup broadcast (B-010)**: both automatic dispatch timeout/stale-result paths and room-level stale cleanup now broadcast `dispatch_status` `aborted` after transaction commit; the frontend clears the matching thinking pill to eliminate ghost "thinking" indicators; added `test_stale_dispatch_broadcast.py` regression tests.

### Changed
- API contract upgraded to **v1.10** (33 HTTP + 1 WS = 34 routes), adding WS event `agent_models_updated` and §10 contract notes; sidebar label, user guide and frontend docs versions upgraded to `v0.5.2`.
- Sanitized public edition synced with v0.5.2 features, tests and bilingual docs, continuing to remove local paths, personal data, and internal document references.

### Verification
- Backend full suite `pytest backend/tests xiaoqi_adapter/tests -q`: **213 passed, 1 skipped**; frontend `node --test` 12 pass and `npm run build` pass; model/overlay/usage tests mock child processes and never call real models or open real GUIs.

## [v0.5.1] - 2026-12-29

### Fixed
- **Host/sandbox environment scrubbing (Hub launched from WorkBuddy/CodeBuddy terminals)**: `backend/config.py` adds `scrub_sandbox_runtime_env()` to remove `CODEBUDDY_SAFE_DELETE_*` prefixes, `CODEBUDDY_TOOL_CALL_ID`, `CODEBUDDY_CONVERSATION_*`, `CODEBUDDY_ROOT_REQUEST_ID`, and `GENIE_TRASH_DIR`, and to drop only `PYTHONPATH` entries containing `sandbox-center-runtime-kit`; `main.py` calls it at import time, `adapters/headless.py` scrubs child env again, and `start_hub.ps1` applies two-layer pre-launch scrubbing.
- **Derived-cache delete fail-open**: all 5 cleanup/delete sites in `context_cache.py` (atomic-write temp file, full/incremental stale chunks, source/mirror `delete`) catch `SystemExit`, preventing host safe-delete guards from turning message APIs into HTTP 500 and wedging derived caches.
- **Bounded `STREAM_CLOSED` retry**: `adapters/headless.py` adds a single narrowed retry (exact `STREAM_CLOSED` / `stream ended before message_stop` / structured `TRANSPORT` error code; no valid `final.text`; same `session_id`; remaining `deadline` verified before the 2s wait; `transient_stream_retry=true` in `backend_note`; docs honestly note possible duplicate tool side effects).
- **Windows launcher hardening**: `start_hub.ps1` canonicalizes case-colliding proxy variables (`HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY`) to avoid `Start-Process` raising `Item has already been added`; adds a `Get-Command npm` fallback; `-CheckOnly` reports read-only env diagnostics (presence/length/source only, never values).
- **Parallel-window manifest wording**: `xiaoqi_adapter/protocol.py` now states the `ownership_manifest.json` boundary conditionally (obey it when present; otherwise follow the dual-signed agreement and task split); the validator remains fail-closed and does not auto-generate the manifest.
- **Bilingual docs**: USER_GUIDE / README / backend README gain a "Third-Party CLI Adaptation & Host Sandbox Troubleshooting" section; sidebar and guide versions bump to `v0.5.1`.

### Changed
- No new API routes; the API contract remains v1.9 (31 HTTP + 1 WS = 32 routes). Third-party adapter modules without live acceptance are not merged.
- The sanitized public edition is synchronized with v0.5.1 while continuing to remove local paths, personal data, and internal document references.

### Verification
- Full backend `pytest backend/tests xiaoqi_adapter/tests -q`: **206 passed, 1 skipped**; `test_start_hub_config.py` (PowerShell 5.1 + 7 parameterized) **15 passed**; frontend `node --test` 12 pass and `npm run build` passed.

## [v0.5.0] - 2026-12-29

### Added
- **Native file/folder picker (API contract v1.9, `owner` only)**: added `POST /api/dialogs/pick-paths` (`backend/native_picker.py` uses a dedicated short-lived child process running `tkinter.filedialog`; `files` multi-select / `folder` single-select; validated absolute paths; `CREATE_NO_WINDOW`, ASCII-safe JSON, 180s timeout, concurrency lock `409 PICKER_BUSY`); API contract upgraded to v1.9 with 31 HTTP + 1 WS = 32 routes.
- **Composer `+` drawer and reference chips**: circular `+` button at the top-left of the message editor opens a frosted-glass drawer (only "Reference Files" / "Reference Folder", invoking native Windows Explorer); selected paths render as removable chips, with file chips opening read-only preview and folder chips copying the path.
- **All-mode read-only preview relaxation (v1.8 addendum)**: `read_only` / `workspace_rw` / `full_rw` all allow read-only preview of non-sensitive text and raster images across the room `workspace`, `hub` source tree, `project` root, and arbitrary `local` folders/drives (`root_kind` extended with `project` / `local`); sensitive files, databases, diaries, and runtime directories remain hard-blocked with 403; frontend badges add "Project docs" and "Local file".
- **Windows non-system-drive workspace ACL troubleshooting docs**: bilingual README / USER_GUIDE now cover `SetNamedSecurityInfoW failed (Win32 5)` / `WRITE_OWNER` (root-cause fix granting the current user inheritable FullControl on `rooms/` plus rollback commands, or migrating `CORAL_HUB_ROOMS_DIR` via Settings).

### Changed
- **Minimal message composer**: removed the redundant "Send as 👑 Owner" label and the manual `refs` input / `draftRefs` comma-splitting logic (references now come solely from `+` drawer chips, so paths containing commas are no longer split); `reply_to` appears only for `approved_done` / `approve_parallel` or when a value exists (auto-fill preserved); message `kind` collapsed into a `Tag` icon menu.
- Sidebar version label and guide/frontend-doc applicable versions updated to `v0.5`; bilingual README / USER_GUIDE / frontend README / API contract synchronized to v1.9.
- Sanitized public edition synchronized with v0.5.0 features, tests, and bilingual docs while continuing to remove local paths, personal data, and internal document references.

### Verification
- Full backend `pytest backend/tests xiaoqi_adapter/tests -q`: **186 passed, 1 skipped**; frontend `node --test` 12 pass and `npm run build` passed; native-picker tests mock the subprocess boundary and never open a real GUI.

## [v0.4.0] - 2026-12-28

### Added
- **Bilingual documentation**: `README.md` / `README.en.md`, `hub/API_CONTRACT.md` / `API_CONTRACT.en.md`, `hub/USER_GUIDE.md` / `USER_GUIDE.en.md`, `hub/backend/README.md` / `README.en.md`, `hub/frontend/README.md` / `README.en.md`, and `CHANGELOG.md` / `CHANGELOG.en.md`; each document has a `中文 | English` switcher at the top.
- **Pure-AI and adaptation statement**: both Chinese and English READMEs prominently include the author's statement verbatim (this project is purely AI-generated; the author only supervised and tested it; only Antigravity and DeepSeek Harness are currently adapted; adapt it yourself for other agents—the author cannot afford a third agent).
- **Open-source license**: added `LICENSE` (MIT License, Copyright (c) 2026 QiMuyv).
- **Independent sanitized public edition**: keeps only generic source code, bilingual docs, and config templates; removes internal documents, local absolute paths, personal research data and research-topic demo content, and scrubs local paths/personal references from test fixtures.

### Fixed
- **Settings storage save notice (P3)**: `App.jsx` now distinguishes three states based on actual changed fields—"saved, restart required / saved, effective value unchanged, no restart needed / no actual change, nothing written"—eliminating false messages in edge cases.

### Changed
- Sidebar version label and guide applicable-version references updated to `v0.4`; API contract remains v1.8 (no API changes in this release).
- Persona/diary loading is disabled by default: paths must be explicitly configured through environment variables, and missing files safely return empty.

## [v0.3.0] - 2026-12-28

### Added
- **Settings center (3 tabs)**: Token Login / Appearance / Storage; identity switching moved into Settings, and the bottom-left identity chip becomes a static display of the current identity; settings entry changed to a gear icon (in the sidebar brand/connection-status area).
- **Storage-paths config API (API contract v1.8, `owner` only)**: added `GET /api/config/paths` and `PUT /api/config/paths`: six-path allow-list (`data_dir` / `tasks_dir` / `rooms_dir` / `archive_dir` / `dsh_home` / `context_cache_dir`), source tracking (`env` / `config_file` / `default`), `locked_by_env` rejection, `confirm` gate, no-op semantics when nothing changes, `pending_restart`, and running-room warnings; writes config only + takes effect after restarting `start_hub.ps1`, never hot-switches, never auto-migrates, and does not expose `CORAL_HUB_DIR`.
- **Targeted atomic config rewrite**: only updates lines/value-lines for whitelisted keys, preserving comments, BOM, CRLF/LF line endings, `KEY：` newline format, and the `CORAL_DSH_COMMAND` JSON line; `reset` removes the key from all candidate files; same-directory temp file + parse verification + `os.replace` atomic swap; zero secrets in responses/logs.

### Changed
- **Sidebar slimming**: removed the flat role buttons and theme/reduced-transparency quick icons; bottom-left now has two parallel columns: a static single-identity chip + Archive Manager; room delete buttons stay visible at low opacity and are focusable.
- **Header polish**: removed the duplicate delete-room button from the header; "stop criteria" became a rounded glass goal bar (icon + goal badge + 1–2 line clamp/hover expand + metadata pills; chat rooms show unlimited turns / per-wave count / timeout).
- **Settings interaction**: appearance controls (theme / glass intensity / reduced transparency) all moved into the Settings Appearance tab; Token Login tab provides a 3-role identity switcher at the top; Storage tab shows 6 path fields, source badges, locked state, confirmation modal, and pending-restart indicators; Demo mode is a read-only sample with saving disabled.

### Deferred / Not Included
- The optional "empty when persona/diary file is missing" switch remains deferred (nothing is loaded by default; env vars are required to enable it).
- Ports/CORS/Vite proxy remain fixed local defaults; the first version of storage paths does not auto-migrate.

## [v0.2.0] - 2026-12-28

### Added
- **Repository baseline and config template**: repository homepage, strict `.gitignore` (excludes `.env`, `data/`, tokens, databases, runtime directories, dependencies, logs, personas), complete `.env.example` variable template and loading precedence; `hub/API_CONTRACT.md` completed parallel/gate contracts; `hub/USER_GUIDE.md` and `hub/frontend/README.md` aligned with rich chat bubbles, read-only file preview, room-scoped persistent sessions, multi-stage and sync/parallel loop, and three permission modes.
- **`GET /api/health.paths` (API contract v1.7)**: added read-only public absolute-path fields `project_root` / `hub_root` / `data_dir` / `tasks_dir` / `rooms_dir` / `archive_root` for dynamic path display; existing fields and auth unchanged.

### Changed
- **Plan B config unification**:
  - `hub/backend/config.py`: fixed in-config `CORAL_HUB_DIR` redirection (after the first load round, switch to the target hub and load its `.env` candidates once, while external env vars keep highest precedence).
  - `hub/start_hub.ps1`: supports all three config sources (`hub/.env` / `hub/.env/config.txt` / `hub/backend/.env`), parses `CORAL_HUB_DATA_DIR` and `CORAL_HUB_DIR`, preserves UTF-8 BOM and PowerShell 5.1/7 compatibility, and never prints secrets.
  - `hub/xiaoqi_adapter/sync_q1_bridge.py` / `hook_sync_q1.py` / `live_q1_smoke.py`: bridge file and diagnostic log paths now resolve through `Settings.from_env().data_dir` and follow `CORAL_HUB_DATA_DIR`.
  - Frontend `App.jsx` / `api.js`: removed hardcoded drive-letter paths; path display and archive-root fallback now consume `health.paths`; DEMO data uses neutral placeholder paths.
  - Tests: added config precedence, `health.paths`, launcher-config parsing, and Q1 path isolation tests; full backend/frontend regression verified during joint acceptance.

### Security & Repository
- Runtime boundary and redaction unchanged: loopback-only listeners, three-role token auth, end-to-end key/CSRF/token redaction, three permission modes (`read_only` / `workspace_rw` / `full_rw`); sensitive files and runtime data are never committed.

### Deferred / Not Included
- The optional "empty when persona/diary file is missing" switch: remains disabled by default and only enabled with explicit env-var configuration.
- Ports/CORS/Vite proxy remain fixed local defaults (`8765`/`5173`); not made env-configurable.
