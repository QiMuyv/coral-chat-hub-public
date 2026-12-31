# Coral Chat Hub · Frontend SPA

**[中文](./README.md) | [English](./README.en.md)**

> **Component**: Frontend SPA (React 18 + Vite 6)  
> **Line**: v0.6.1  
> **API Contract**: Aligned with [`hub/API_CONTRACT.en.md`](../API_CONTRACT.en.md) (**v1.11**)  
> **Default URL**: `http://127.0.0.1:5173` (loopback only, proxies backend `http://127.0.0.1:8765`)  
> **Stack**: React 18 + Vite 6 + Lucide React + `react-markdown` / `remark-gfm` / `remark-math` / `rehype-katex` / `rehype-highlight`

## Key Features

- **Real-time 3-role collaboration room**: Live WebSocket with graceful offline/HTTP indicator, task vs. free-chat room modes, turn progress, mid-flight interrupt/steering, pause/stop, and dual sign-off summary cards.
- **Rich Markdown chat bubbles (`MarkdownBubble`)**: GFM tables, task lists, line breaks, syntax highlighting, GitHub Alerts (`NOTE/TIP/IMPORTANT/WARNING/CAUTION`), and KaTeX math (recommended `$...$` / `$$...$$` with inline-dollar guards; v0.6.1 adds the `utils/mathUtils.js` `normalizeMathMarkdown` dual-layer preprocessor that normalizes `\(...\)`/`\[...\]` to inline/standalone display math and fixes display spacing and list indentation while skipping code fences, inline code, unclosed/escaped content; `rehypeKatex` sets `throwOnError: false` and raw view keeps the original text).
- **Read-only file preview modal (`FilePreviewModal`)**: Clicking `file://` links or `refs` chips queries `GET /api/rooms/{id}/file` (`Authorization: Bearer` only; UTF-8 text & validated raster images, fail-closed).
- **Compact composer & native reference drawer (v0.5)**: Circular **`+`** button opens a frosted drawer (`Reference Files` multi-select / `Reference Folder` single-select) backed by owner-only `POST /api/dialogs/pick-paths` to invoke native Windows Explorer and attach removable path chips (click file chips to preview, folder chips to copy path); message `kind` collapses into a compact `Tag` icon menu; the redundant "Send as ..." label and manual `refs` input are removed, and `reply_to` is shown only for dual-sign kinds or when a value exists.
- **Per-room model & reasoning-effort drawer (`AgentModelDrawer.jsx`, v0.5.2)**: Adds a circular frosted-glass four-point star (`✦`) button immediately right of `+`; the drawer renders dynamically from `agents[]` returned by `GET /api/rooms/{room_id}/agent-models`; locked agents show 🔒 and a reason, while switchable agents support a leftward cascading "Reasoning Effort" flyout (`off / low / high / max`) and model picker; `owner` saves via `PUT` effective next turn and updates sync live over WS `agent_models_updated`; the permission-tier trigger moves to the far right and opens leftward.
- **Dynamic Island minimal header & inline room rename (v0.6.0)**: A centered frosted Dynamic Island status capsule (`components/DynamicIsland.jsx` + `utils/dynamicIslandState.js`, 24 selector unit tests) prioritizes waiting-owner / error / WS offline / protocol gate / parallel & serial working / paused / completed / idle and expands on hover or click into a two-row control drawer (metadata + inline stop criteria; action buttons). The WiFi connection indicator and minimal `+` extend button move to the top-right beside the turn progress meter; the drawer no longer shows room-status or "waiting for owner" labels; `owner` can click the room title to rename inline (`PUT /api/rooms/{room_id}/title`, v1.11).
- **Multi-stage & auto-parallel loop**: Supports `✨ 开启新阶段` (new stage), `⚡ 自动并行` toggle, `🔁 强切串行` (force back to `SYNC`), and `🛡️ 门禁体检` (read-only protocol & SHA-256 `ref_hashes` check).
- **3-tier permissions & Archive Manager**: Supports `read_only` / `workspace_rw` / `full_rw` (secondary confirmation required), explicit room deletion, archive browsing, moving retained workspaces to the archive box, and two-step permanent deletion.
- **Settings Center (⚙️ 3-tab dialog · v0.3/v0.4)**:
  - **Token Login**: Built-in 3-role switcher (`owner` / `xiaoqi` / `xiaoyu`), backend URL, three bearer token inputs, and isolated form submit;
  - **Appearance**: Dark/light themes, Liquid Glass tint slider (`0–100%`), and reduced-transparency fallback;
  - **Storage Paths**: Owner-only editor for 6 whitelisted config paths (`GET/PUT /api/config/paths`) with source badges, env-lock indicators, reset-to-default, secondary confirmation, and restart-required notices (no auto-migration; `CORAL_HUB_DIR` excluded).
- **Slim sidebar & goal header (v0.3/v0.4)**: Static single active role pill side-by-side with Archive Manager at bottom-left; duplicate header delete button removed; stop-criteria line upgraded to a glass goal bar.
- **Offline Demo Mode**: Switch via the top status pill when no backend is running for a zero-cost UI preview (Storage Paths tab renders read-only sample data).

## Directory Layout

```text
frontend/
├── index.html
├── vite.config.js          # Loopback 5173 -> 8765 HTTP/WS proxy
├── package.json
├── public/avatars/         # Role avatar assets
├── src/
│   ├── main.jsx
│   ├── api.js              # REST + WS client & DEMO_* fixtures
│   ├── App.jsx             # Main SPA shell, rooms/stages/permissions/settings/archives
│   ├── styles.css
│   ├── glass-tokens.css
│   ├── components/
│   │   ├── MarkdownBubble.jsx
│   │   ├── FilePreviewModal.jsx
│   │   ├── AgentModelDrawer.jsx
│   │   ├── DynamicIsland.jsx
│   │   └── GlassDefs.jsx
│   └── utils/
│       ├── dynamicIslandState.js  # Pure Dynamic Island state selector & message parsing
│       └── linkUtils.js    # Link classification, file:// parsing, alerts & math guards
└── tests/
    ├── linkUtils.test.mjs
    ├── dynamicIslandState.test.mjs
    └── markdownPipeline.test.mjs
```

## Development & Build

```powershell
cd "hub/frontend"
npm install
npm run dev      # Start Vite dev server on http://127.0.0.1:5173
npm run build    # Build production bundle into dist/ (gitignored)
```

Run frontend unit tests (Node built-in test runner):

```powershell
cd "hub/frontend"
node --test tests/linkUtils.test.mjs tests/markdownPipeline.test.mjs tests/dynamicIslandState.test.mjs
```

## Notes

- **Live Mode**: Open **⚙️ Settings → Token Login** and paste the `owner` / `xiaoqi` / `xiaoyu` tokens from `tokens.local.json` (path surfaced dynamically from `/api/health`'s `paths.data_dir`). Tokens live only in the tab's `sessionStorage`.
- **Dynamic paths**: Plan B is implemented — `App.jsx` and `api.js` contain no hardcoded drive-letter paths and consume `/api/health.paths` dynamically. `vite.config.js` loopback proxy targets and `DEFAULT_BASE` remain fixed loopback defaults.
