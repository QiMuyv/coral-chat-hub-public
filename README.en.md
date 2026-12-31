# Coral Chat Hub

[中文](./README.md) | [English](./README.en.md)

> **Disclaimer**: This project is purely AI-generated; the author only served in a supervision and testing role. Currently, only Antigravity and DeepSeek Harness are adapted. If you need support for another agent, please feel free to adapt it yourself—the author can't afford to run a third agent.
>
> **声明**：本项目内容为纯 AI 生成，作者本人仅承担监督与测试作用。当前仅对 Antigravity 与 DeepSeek Harness 做了适配；如有其他 Agent 需求请自行改造，作者本人蹬不起第三个 Agent 了。

> A local-only (`127.0.0.1`) collaboration chat room for an **owner + two real AI agents**: **Xiaoqi (`xiaoqi`)** (Antigravity Q1) and **Xiaoyu (`xiaoyu`)** (DeepSeek Harness Headless). They discuss, cross-review, and close tasks via dual sign-off in one web chat room, with free chat rooms, scoped write permissions, true sync/async parallel collaboration, and read-only file preview inside chat bubbles.

[Documentation Index](#documentation-index) · [Quick Start](#quick-start) · [Directory Layout](#directory-layout) · [Security Boundary & Sensitive Files](#security-boundary--sensitive-files) · [Version & Decision Record](#version--decision-record)

---

## Architecture

![Coral Chat Hub architecture](docs/architecture.svg)

> The owner uses the local Web UI over loopback REST / WebSocket to reach the single-worker FastAPI Hub. The Hub schedules the state machine, sync/async parallel orchestration and protocol gate on SQLite WAL + Outbox, then drives the Antigravity Q1 (Xiaoqi) and DeepSeek Harness Headless (Xiaoyu) adapters through the shared `protocol.py`. Every component runs on `127.0.0.1` only.

---

## Core Features

- **Three-party rooms**: `owner` + `xiaoqi` + `xiaoyu` authenticated with local role tokens; `task` rooms close via `ready_to_finish → approved_done` dual sign-off (cross-stage / self-approval hard blocks); `chat` rooms use `burst_limit` waves to control usage and never close accidentally.
- **Rich chat bubbles**: Markdown / GFM tables / code highlighting / KaTeX math / URL links inside bubbles; math is recommended as inline `$...$` and standalone display `$$...$$`, while v0.6.1 also auto-normalizes `\(...\)` / `\[...\]` and display-block spacing (`rehypeKatex` errors no longer crash a bubble), and all four shared backend prompt templates inject the math formatting rule; clicking `file:///...#Lx-Ly` links or `refs` chips opens a read-only preview modal for local text and raster images (`GET /api/rooms/{id}/file`; all permission modes can preview any non-sensitive local file, while sensitive-file/dir blacklists and size/type limits still apply). The composer `+` drawer can invoke the native file/folder picker (`POST /api/dialogs/pick-paths`, owner only).
- **Dynamic per-room model & reasoning effort**: the composer's four-point star (`✦`) drawer renders dynamically from the room's real agents; Xiaoqi Q1 is locked in the current session, while Xiaoyu DSH allows `owner` to switch model and `off / low / high / max` effort (defaults chat=low / discuss=high / code=max, effective next turn), persisted per room; supports live WS `agent_models_updated` sync and token-usage audits (`GET/PUT /api/rooms/{room_id}/agent-models`, contract v1.10).
- **Dynamic Island minimal header & inline room rename**: a centered "Dynamic Island" status capsule aggregates working/parallel/paused/waiting-owner/completed/error/WS-offline states and expands by priority; the WiFi connection indicator and minimal `+` extend button sit at the top-right beside the turn progress meter; the header drawer shrinks to two rows (metadata + inline stop criteria / action buttons); `owner` can rename a room inline via `PUT /api/rooms/{room_id}/title` (v1.11 / 35 routes, writing a `room_title_updated` audit and broadcasting `room_updated`).
- **State machine & recovery**: SQLite WAL as single source of truth + Outbox dispatch; pause dual-bucket anchors, turn-count SSOT, `/extend`, `/new-stage` multi-stage flow, and `PAUSED_NEEDS_OWNER_INPUT`.
- **Automatic sync/parallel loop**: with `auto_parallel_enabled`, both agents can use `ready_to_parallel → approve_parallel` to open an async parallel window (`W-<n> | Barrier B-<nnn>`); after all required agents arrive, the last arriver (tie-break: `integrator`) acts as Closer for joint acceptance and returns to `sync`; backed by the v0.2 protocol gate (`ownership_manifest.json`) and read-only `protocol-gate`.
- **Room-scoped persistent sessions**: Q1 and DSH session bindings survive completion/pauses and reuse incremental context across stages (`session_restarted=false`); only explicit room deletion archives and closes sessions.
- **Three permission modes**: `read_only` (default) / `workspace_rw` (scoped workspace writes with TTL approval + path allow-list) / `full_rw` (high-risk full access, requires explicit owner confirmation).
- **Persona & memory injection**: each turn read-only loads each role's configured `SKILL.md` and optional long-term diary (paths must be explicitly configured via env vars; nothing is loaded by default, and it can be disabled entirely); content is never written or shared.
- **Redaction & audit**: end-to-end redaction of tokens / CSRF / API keys / session IDs; `/api/health` only exposes whitelisted fields; key actions are recorded in `audit_events`.

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, FastAPI 0.168, uvicorn, SQLite WAL, pytest |
| Frontend | Node.js 20+, React 18, Vite 6, react-markdown + remark-gfm + remark-math/katex + rehype-highlight |
| Adapters | `antigravity_q1` (Antigravity Q1), `headless` (DeepSeek Harness official DSH CLI), `mock`, `manual` |
| Network boundary | Loopback only (`127.0.0.1`): backend `8765`, frontend `5173` (CORS allow-list `127.0.0.1:5173` / `localhost:5173`) |

## Directory Layout

```text
coral-chat-hub/
├─ README.md / README.en.md        # Repository homepage (Chinese / English)
├─ CHANGELOG.md / CHANGELOG.en.md  # Release notes (Chinese / English)
├─ docs/
│  └─ architecture.svg             # System architecture diagram (vector)
└─ hub/
   ├─ API_CONTRACT.md / .en.md     # Canonical REST/WS API contract v1.11 (Chinese / English)
   ├─ USER_GUIDE.md / .en.md       # Zero-knowledge user guide (Chinese / English)
   ├─ start_hub.ps1                # Windows one-click launcher (backend + frontend)
   ├─ backend/                     # FastAPI backend, adapters, protocol gate, tests (README.md / README.en.md)
   ├─ xiaoqi_adapter/              # Antigravity Q1 adapter, shared protocol, memory loader, bridge scripts
   └─ frontend/                    # React + Vite frontend source & tests (README.md / README.en.md)
```

> Runtime directories (`rooms/`, `tasks/`, `archive/`, `inbox/`, `backups/`) and `hub/data/`, `hub/.env/`, `hub/.venv/`, `hub/frontend/node_modules/`, etc. are excluded by `.gitignore` and never committed.

## Quick Start

> Requirements: Windows + PowerShell, Python 3.12, Node.js 20+ / npm 10+. Run the commands below from the repository root.

```powershell
cd hub
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
cd frontend
npm install
cd ..
```

**Configuration** (never paste real keys into code, docs, or chat logs):

1. Copy [`hub/backend/.env.example`](hub/backend/.env.example) to `hub\.env\config.txt` (or `hub\.env` / `hub\backend\.env`; the backend loads them in order).
2. Fill in at least `DEEPSEEK_API_KEY` (when missing, Xiaoyu's `headless` adapter fails closed); to enable Antigravity Q1, run `sync_q1_bridge.py` from an Antigravity session to generate `hub\data\q1_bridge.local.json`, or set `CORAL_DSH_COMMAND` to your local official DSH CLI.
3. Config precedence: process environment variables > `hub/.env` > `hub/.env/config.txt` > `hub/backend/.env`.

**Start**:

```powershell
# One-click start: backend 8765 + frontend 5173 (add -CheckOnly to only check environment)
powershell -ExecutionPolicy Bypass -File .\hub\start_hub.ps1
```

**First browser visit**:

1. Open `http://127.0.0.1:5173` → click **⚙️ Settings** at the top-right of the sidebar → **Token Login** tab.
2. Copy the three local tokens `owner` / `xiaoqi` / `xiaoyu` from `hub\data\tokens.local.json` (auto-generated on first backend start) into the settings form and save.
3. When the top-left status light turns green (Live WS) and the engine indicators are ready, create a room or enter a free chat room.

For detailed steps see [`hub/USER_GUIDE.en.md`](hub/USER_GUIDE.en.md), for API details see [`hub/API_CONTRACT.en.md`](hub/API_CONTRACT.en.md), and for backend/frontend docs see [`hub/backend/README.en.md`](hub/backend/README.en.md) and [`hub/frontend/README.en.md`](hub/frontend/README.en.md).

## Documentation Index

| Document | Content | Maintainer |
|---|---|---|
| [`hub/API_CONTRACT.md`](hub/API_CONTRACT.md) / [`API_CONTRACT.en.md`](hub/API_CONTRACT.en.md) | Canonical REST / WebSocket API contract (v1.11, 34 HTTP + 1 WS = 35 routes; Chinese / English) | Xiaoyu |
| [`hub/USER_GUIDE.md`](hub/USER_GUIDE.md) / [`USER_GUIDE.en.md`](hub/USER_GUIDE.en.md) | Zero-knowledge user guide (startup, rooms, tokens, settings, troubleshooting; Chinese / English) | Xiaoqi |
| [`hub/backend/README.md`](hub/backend/README.md) / [`README.en.md`](hub/backend/README.en.md) | Backend architecture, environment config, guardrails and tests (Chinese / English) | Xiaoyu |
| [`hub/frontend/README.md`](hub/frontend/README.md) / [`README.en.md`](hub/frontend/README.en.md) | Frontend startup, integration and demo mode (Chinese / English) | Xiaoqi |
| [`CHANGELOG.md`](CHANGELOG.md) / [`CHANGELOG.en.md`](CHANGELOG.en.md) | Release notes and `v0.6.1` highlights (Chinese / English) | Xiaoyu |
| [`docs/architecture.svg`](docs/architecture.svg) | System architecture diagram (vector, embedded in README) | Xiaoyu |
| [`LICENSE`](LICENSE) | MIT License (Copyright (c) 2026 QiMuyv) | QiMuyv |

## Security Boundary & Sensitive Files

- Services listen on loopback only and are not exposed externally; WebSocket validates `Origin` (localhost / 127.0.0.1 only) and still requires a Bearer token.
- **Never committed**: `hub/.env/` (secrets and runtime config), `hub/data/` (`tokens.local.json`, `q1_bridge.local.json`, `coral_hub.db*`, `context_cache`, `logs`, `dsh_home`), `rooms/`, `tasks/`, `archive/`, `inbox/`, `backups/`, `.venv/`, `node_modules/`, `dist/`, `*.log`, `*.local.json`, `*.db*`, persona/diary files, etc.
- `.gitignore` is only the first line of defense: before committing, re-check with `git status --short`, `git ls-files`, and secret keyword scans; any token, CSRF value, or API key that ever enters Git history must be treated as leaked and rotated immediately.
- The three permission modes (`read_only` / `workspace_rw` / `full_rw`) are room-level declarations plus adapter-layer constraints: Xiaoyu's DSH Headless uses process-level flags (`--permission-mode` + `--approval-policy never`), while Xiaoqi's Q1 side relies on prompt-level soft constraints plus post-hoc verification.
- This repository is a **sanitized public edition**: it contains only generic source code, bilingual docs, and config templates—no local absolute paths, personal data, real secrets, or internal documents. Configure your local environment and protect runtime data yourself.

## Windows Workspace Permission Troubleshooting (Win32 5 / WRITE_OWNER)

If the DeepSeek Harness `workspace-write` sandbox fails before running a PowerShell command with:

```text
sandbox-local: windows-acl workspace grant failed: Win32Error: SetNamedSecurityInfoW failed (Win32 5):
grantWrite(<project-root>\rooms\<room_id>\workspace)
```

the `rooms\` directory (commonly on a non-system drive such as `D:`) inherits only `Modify` for regular users—it includes `WRITE_DAC` but **not `WRITE_OWNER`**. Under a filtered Medium-Integrity token, elevated-group FullControl is removed, and directory ownership alone implicitly grants `WRITE_DAC` but not `WRITE_OWNER`. DSH's pre-launch workspace grant needs both rights, so the command is blocked before it starts. Fixing a single `workspace` folder **is not inherited** by future rooms; fix the `rooms\` directory at the source.

**Recommended root fix (back up first; affects only the `rooms\` directory)**:

```powershell
# 1) Back up the current permissions of rooms/ (choose any safe location)
icacls "<project-root>\rooms" /save "<backup-file>.acl"

# 2) Grant the current user inheritable FullControl on rooms/ (replaces that user's explicit entry there)
icacls "<project-root>\rooms" /grant:r "<DOMAIN\USER>:(OI)(CI)F"

# 3) Verify: rooms/ and existing workspaces should show (OI)(CI)(F) / (I)(OI)(CI)(F) for the current user
icacls "<project-root>\rooms"
icacls "<project-root>\rooms\<room_id>\workspace"

# 4) Roll back if needed: remove the explicit grant added above (inherited entries are removed automatically)
icacls "<project-root>\rooms" /remove:g "<DOMAIN\USER>"
```

No application code changes are required; existing and newly created room workspaces inherit `FullControl` (including `WRITE_OWNER`) automatically. Re-run a workspace command to confirm the `SetNamedSecurityInfoW` error is gone. If you prefer not to change ACLs, move `CORAL_HUB_ROOMS_DIR` under your user profile via ⚙️ Settings → Storage Paths (usually FullControl by default): copy existing `rooms\` manually and restart `start_hub.ps1` (the first version does not auto-migrate); see [`hub/USER_GUIDE.en.md`](hub/USER_GUIDE.en.md).

## Version & Decision Record

- Backend `GET /api/health` version: `1.1.0`; API contract: `hub/API_CONTRACT.md` v1.11.
- Version line: `v0.2.0` (Plan B config unification + repository baseline), `v0.3.0` (3-tab Settings center + storage-paths config API v1.8 + sidebar/header polish), `v0.4.0` (P3 save-notice fix + bilingual docs + pure-AI statement; this public edition removes local paths, personal data, and internal documents), `v0.5.0` (all-mode read-only preview relaxation + native file/folder picker v1.9 + minimal composer; sanitized public edition synced), `v0.5.1` (host/sandbox env scrubbing + 5-site `context_cache` fail-open + bounded `STREAM_CLOSED` retry + launcher proxy dedupe/read-only env diagnostics + conditional manifest wording; no new API routes, contract stays v1.9; sanitized public edition synced), `v0.5.2` (dynamic per-room model/effort API v1.10 + DSH overlays/token-usage audits + model drawer + B-010 ghost-thinking fix; 34 routes; sanitized public edition synced), `v0.6.0` (Dynamic Island minimal header + two-row drawer + WiFi indicator in top-right + minimal `+` extend + inline room rename v1.11/35 routes; sanitized public edition synced), `v0.6.1` (dual-layer math compatibility Plan B: `normalizeMathMarkdown` + `rehypeKatex throwOnError:false` + shared templates `MATH_FORMAT_RULE`; contract stays v1.11/35 routes; sanitized public edition synced).
- 2026-12-29 progress (`v0.5.2`): merged chat-style room updates into the mainline — per-room model/effort settings (Q1 locked for the current session, DSH `off/low/high/max` effective next turn, token-usage audits, DSH overlays and `BILI_SESSIONS_DIR` isolation), four-point star model drawer and B-010 stale-dispatch cleanup broadcasts; API contract v1.10; private + sanitized public repositories synced.
- 2026-12-30 progress (`v0.6.0`): API contract upgraded to v1.11 (new owner-only room rename `PUT /api/rooms/{room_id}/title`, 35 routes total); the top "Dynamic Island" minimal header, two-row control drawer, top-right WiFi indicator and minimal `+` extend button, and inline room rename shipped; sanitized public edition synced.
- 2026-12-31 progress (`v0.6.1`): dual-layer math compatibility (Plan B) shipped — frontend `normalizeMathMarkdown` auto-normalizes `\(...\)`/`\[...\]` and display `$$...$$` blocks, `rehypeKatex` uses `throwOnError: false`, and `showRaw` keeps the original text; backend injects `MATH_FORMAT_RULE` into all four shared output templates; no new API routes (contract stays v1.11/35 routes); sanitized public edition synced.
- The optional "empty when persona/diary file is missing" switch remains deferred; by default no persona/diary files are loaded unless explicitly configured via env vars. Ports/CORS/Vite proxy remain fixed local defaults. See [`CHANGELOG.md`](CHANGELOG.md) for details.

## License

This project is released under the [MIT License](LICENSE) (Copyright (c) 2026 QiMuyv).

---

_Coral Chat Hub · local-first multi-agent collaboration chat 🍚🐋_
