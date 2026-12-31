# Coral Chat Hub · Backend（Phase 1–3.3）

[中文](./README.md) | [English](./README.en.md)

> Owner：Xiaoyu（DeepSeek Harness adapter）｜Reviewer / 前端：Xiaoqi（Antigravity & frontend）  
> 接口契约：[`hub/API_CONTRACT.md`](../API_CONTRACT.md)（v1.11，向后兼容 v1.0–v1.10；v1.6 补全并行/门禁契约，v1.7 新增 `/api/health.paths`，v1.8 新增仅 owner 的存储位置配置 `GET/PUT /api/config/paths`，v1.9 新增仅 owner 的原生文件/文件夹选择端点 `POST /api/dialogs/pick-paths`，v1.10 新增房间级动态模型与思考强度 `GET/PUT /api/rooms/{room_id}/agent-models...`，v1.11 新增仅 owner 的房间重命名 `PUT /api/rooms/{room_id}/title`）  
> 状态：Phase 1–3.3 核心能力均已落地（双签状态机、自由聊天室、受控写权限、Q1 断线自愈、房间级持久会话、串并自动循环 + 协议门禁、聊天气泡与只读文件预览）；方案 B 配置统一、v0.3 存储位置配置 API、v0.4 三档只读预览放宽、v1.9 原生路径选择、v0.5.1 宿主/沙箱环境净化、派生缓存 fail-open、`STREAM_CLOSED` 单次有界重试、启动脚本代理去重/只读诊断、manifest 条件式文案，v0.5.2 房间级模型/思考强度 API、DSH `--patch` overlay、Token 用量审计、`BILI_SESSIONS_DIR` 隔离与 B-010 陈旧派发收尾广播，v0.6.0 房间重命名与 `room_title_updated` 审计/`room_updated` 广播，以及 v0.6.1 共享输出模板数学公式排版约束（无新增 API）均已落盘：`CORAL_HUB_DIR` 配置内重定向生效、`/api/health.paths` 只读路径下发、`start_hub.ps1` 三处 `.env` 候选 + `CORAL_HUB_DATA_DIR` 解析、`.env.example` 全变量模板、owner-only 6 项存储路径读写与定向原子回写、`native_picker.py` 原生对话框及 `scrub_sandbox_runtime_env()`；测试见 §5。

纯本地（仅 `127.0.0.1`）的 FastAPI 后端：SQLite WAL 唯一真相源、事务化状态机、Outbox 派发、`MockAdapter`、`ManualAdapter`、官方 DSH `HeadlessCliAdapter`（`DEEPSEEK_API_KEY` + `coral-control` 结构化双签）、Antigravity Q1 `AntigravityQ1Adapter`（Q1 桥接热更新）、写范围审批记录、WebSocket 实时广播、结案/暂停 Markdown 单向归档。

> 本仓库为**脱敏公开版**：已移除本机路径、个人数据与内部文档引用；示例路径统一使用 `C:\CoralChatHub` 占位。

---

## 1. 目录与交付物

```text
hub/
├─ .env/                            # 本地运行配置（不入库；推荐 config.txt 布局，含 DEEPSEEK_API_KEY / CORAL_DSH_COMMAND）
├─ start_hub.ps1                    # Windows 一键启动（后端 8765 + 前端 5173；不打印任何密钥/Token）
├─ backend/
│  ├─ main.py                       # FastAPI 入口、鉴权依赖、REST + WebSocket、CORS/Origin 校验
│  ├─ hub.py                        # 状态机、Outbox 调度、恢复、报告、消息拒绝规则、并行/存储配置
│  ├─ storage_config.py             # owner-only 存储位置预览/校验/定向原子回写（v0.3）
│  ├─ database.py                   # SQLite WAL schema（rooms/messages/dispatches/audit_events/approvals/reports/auth_tokens 等）
│  ├─ security.py                   # 本地三角色高熵 Bearer Token（DB/内存只存 SHA-256）
│  ├─ events.py                     # 进程内 WebSocket 房间广播
│  ├─ reports.py                    # ReportCard + Markdown 归档导出
│  ├─ config.py                     # 路径/密钥/超时解析 + env_sources 来源追踪（默认 600s / 1200s）
│  ├─ native_picker.py              # owner-only 原生文件/文件夹选择对话框（独立子进程 tkinter，v1.9）
│  ├─ context_cache.py              # 房间级派生上下文缓存（index.md / chunks / 可选镜像）
│  ├─ file_preview.py               # 只读文件预览白名单、黑名单与体积/类型校验
│  ├─ protocol_gate.py              # v0.2 协议门禁、schema 校验、所有权清单与 STALE 检测
│  ├─ process_utils.py              # Windows taskkill /T /F + psutil 进程树强杀
│  ├─ protocol_schemas/             # v0.2 协议 JSON Schema（board/handoff/work_package 等）
│  ├─ adapters/
│  │  ├─ base.py                    # Adapter.dispatch(ctx) / cancel(dispatch_id)
│  │  ├─ mock.py                    # 离线脚本化 Mock：chat×2 → ready_to_finish → approved_done
│  │  ├─ manual.py                  # 手动适配器：等待对应角色 Token 通过 API 发言
│  │  └─ headless.py                # 官方 DSH Headless CLI（NDJSON 解析/续聊/超时杀树/密钥脱敏）
│  ├─ requirements.txt
│  ├─ .env.example
│  └─ tests/                        # 隔离 TestClient / 临时数据目录 / 假 CLI 的自动化测试与冒烟脚本（含 test_agent_models.py / test_stale_dispatch_broadcast.py / test_room_title.py）
└─ data/                            # 运行时数据（不入库）：coral_hub.db*、tokens.local.json、q1_bridge.local.json、context_cache、dsh_home
```

> 前端位于 `hub/frontend/`，本后端不写入该目录。测试与运行时的临时/运行时数据统一经 `Settings` 解析，并由 `.gitignore` 排除。

---

## 2. 环境与启动

### 2.1 专用虚拟环境

```powershell
cd hub
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

依赖版本参考 `backend/requirements.txt`（Python 3.12+、FastAPI、uvicorn、psutil、pytest、httpx、websockets 等）。

### 2.2 配置 `DEEPSEEK_API_KEY` 与 DSH CLI

```powershell
# 复制模板并填写（不要把真实密钥粘贴到聊天或代码中）
Copy-Item '.\backend\.env.example' '.\.env\config.txt'
notepad '.\.env\config.txt'
```

- `DEEPSEEK_API_KEY` 仅从启动环境、`hub\.env`（单文件）、`hub\.env\config.txt`（目录布局，支持 `KEY=value` 或 `KEY：` 换行写值）或 `hub\backend\.env` 读取；**不读取也不修改**系统凭据文件。示例配置已在本机外完成脱敏，请自行填写。
- `HeadlessCliAdapter` 只把密钥注入子进程环境变量 `DEEPSEEK_API_KEY`；不写入日志、消息或 DB；错误文本统一经 `redact()` 处理。
- **DSH CLI 解析顺序**：
  1. `CORAL_DSH_COMMAND`（环境变量或 `.env`，JSON 字符串数组，也兼容普通命令行字符串）；
  2. PATH 上的 `dsh`（Windows 下 `.cmd` / `.bat` 经 `cmd.exe` 调用）；
  3. 打包官方 CLI 回退：当 `DSH_NODE_EXECUTABLE` + `DSH_INSTALL_DIR\lib\bin.js` 存在时，以 `ELECTRON_RUN_AS_NODE=1` 运行；
  4. 若均不可用，`HeadlessCliAdapter` 以 `ADAPTER_UNAVAILABLE` fail-closed，房间进入 `PAUSED_ERROR`，不伪造回复。
- `CORAL_DSH_COMMAND` 示例（使用你的实际安装路径替换占位符）：
  ```dotenv
  CORAL_DSH_COMMAND=["C:\\path\\to\\DeepSeek Harness.exe","C:\\path\\to\\resources\\app.asar\\dsh\\node_modules\\@deepseek-ai\\dsh\\lib\\bin.js"]
  ```
  当适配器检测到 `.app.asar` 中的 `.js` 或 Electron 启动器时，会自动补充 `ELECTRON_RUN_AS_NODE=1`。
- 每次 Headless 调用固定参数：`--profile headless --json [--session-id SID] --permission-mode read-only --approval-policy never -`（任务正文经 stdin 传入），工作目录 `rooms\<room_id>\workspace`，`DSH_HOME` 固定为 `<data_dir>\dsh_home`（隔离本机默认 profile，并清理 `DSH_PROFILE`、`DSH_WEB_URL` 等变量）。
- 首次调用会把首个 NDJSON `session` 事件中的 `sessionId` 存入房间 `adapter_state_json`；同房间后续回合自动携带 `--session-id` 复用同一持久会话。
- **受控写权限机制**：默认严格保持 `read-only` + `approval-policy never`；仅当 `room.write_scope` 与**最新一条**未过期 `owner` 审批交集非空（且严格落在 `rooms\<room_id>\workspace` 内、通过防逃逸与黑名单校验）时，Hub 才在 `DispatchContext.effective_write_scope` 下发受控写授权（支持 `POST /approvals/{id}/revoke`，自下一回合生效，不打断在途回合；Antigravity Q1 侧为提示词软约束，非进程沙箱）。
- 自动化测试使用 `fake_headless_cli.py` 做确定性离线验证（缺 key fail-closed、NDJSON、session 续聊、超时杀进程树、密钥脱敏）。

**配置变量速查（模板：[`backend/.env.example`](.env.example)）**

加载顺序（先加载者优先，`setdefault` 语义）：**外部进程环境变量 > `hub\.env`（单文件）> `hub\.env\config.txt`（目录布局，与单文件互斥）> `hub\backend\.env`**。路径变量支持相对/绝对路径；默认值相对 Hub 位置自动推导：

| 变量 | 默认值 / 说明 |
|---|---|
| `DEEPSEEK_API_KEY` | Headless 必填；仅注入 DSH 子进程环境变量，绝不写入日志/DB/消息 |
| `CORAL_DSH_COMMAND` | 官方 DSH CLI 命令（JSON 字符串数组或命令行字符串）；缺省时回退 PATH `dsh` → `DSH_NODE_EXECUTABLE` + `DSH_INSTALL_DIR` |
| `CORAL_HUB_DIR` | 默认 `DEFAULT_HUB_DIR`（backend 上级目录）；写入本地配置时会先加载当前 hub 配置再切换目标 hub 的 `.env` 候选 |
| `CORAL_HUB_DATA_DIR` | 默认 `<hub>/data`（`coral_hub.db*`、`tokens.local.json`、`q1_bridge.local.json`、`context_cache/`、`logs/`、`dsh_home/` 所在根） |
| `CORAL_HUB_TASKS_DIR` | 默认 `<repo>/tasks` |
| `CORAL_HUB_ROOMS_DIR` | 默认 `<repo>/rooms` |
| `CORAL_HUB_ARCHIVE_DIR` | 默认 `<repo>/archive`（`/api/health.paths.archive_root` 为其下 `deleted_workspaces`） |
| `CORAL_DSH_HOME` | 默认 `<data_dir>/dsh_home`；注入 DSH 子进程作为 `DSH_HOME` |
| `CORAL_CONTEXT_CACHE_DIR` | 默认 `<data_dir>/context_cache` |
| `CORAL_CONTEXT_CACHE_MIRROR` | 默认关闭；`1/true/yes/on` 开启工作区镜像 |
| `CORAL_DISCUSS_TIMEOUT` / `CORAL_CODE_TIMEOUT` | 默认 `600` / `1200` 秒 |
| `CORAL_XIAOQI_SKILL_PATH` / `CORAL_XIAOQI_DIARY_PATH` / `CORAL_XIAOYU_SKILL_PATH` / `CORAL_XIAOYU_DIARY_PATH` | 人格卡/日记只读路径覆写；默认不加载，文件不存在时安全返回空 |
| `CORAL_DISABLE_MEMORY_INJECTION` | `1/true/yes/on` 关闭全部人格/日记注入 |
| `CORAL_XIAOQI_MODEL` / `CORAL_Q1_AUTO_ARCHIVE` / `CORAL_ANTIGRAVITY_BRAIN_DIR` | Q1 桥接默认模型 / 自动归档开关 / brain 目录覆写 |
| `DSH_NODE_EXECUTABLE` / `DSH_INSTALL_DIR` | PATH 无 `dsh` 时的打包官方 CLI 回退 |

### 2.3 一键启动（仅回环监听，单 worker）

**推荐（一键启动后端 + 前端）**：
```powershell
# 在仓库根目录执行
pwsh -NoProfile -File .\hub\start_hub.ps1
# 仅检查环境不启动：  -CheckOnly
```
脚本会检查 venv/依赖/端口，后台启动 `127.0.0.1:8765` 后端与 `127.0.0.1:5173` 前端，日志写入 `<data_dir>\logs\`，只打印 `tokens.local.json` 与 `q1_bridge.local.json` 的**路径**（绝不打印 Token/API Key/CSRF）；Ctrl+C 同时结束两个进程树。`start_hub.ps1` 与后端配置源对齐：按 `hub\.env` → `hub\.env\config.txt` → `hub\backend\.env` 顺序解析（外部环境变量优先），支持从配置或进程环境读取 `CORAL_HUB_DATA_DIR`（相对路径按 Hub 解析）与 `CORAL_HUB_DIR` 重定向；`-SmokeSeconds 4` 可用于启动冒烟。
`start_hub.ps1` 为 **UTF-8 with BOM**，在 Windows PowerShell 5.1 与 PowerShell 7 下均验证通过；`conftest.py` 通过 autouse fixture 清理宿主 `ANTIGRAVITY_*` / `CORAL_XIAOQI_*` 环境变量，保证测试离线且互不污染。

仅启动后端：
```powershell
cd hub
.\.venv\Scripts\python.exe -m uvicorn backend.main:app `
  --host 127.0.0.1 --port 8765 --workers 1 --no-access-log
```

- **必须 `--workers 1`**：Outbox 调度器与 `asyncio` 单写者锁均为进程内；SQLite 事务保护跨进程访问，但多 worker 会各自拥有调度任务，当前不支持。
- `--no-access-log` 减少日志；`main.py` 还为 `uvicorn` logger 安装 `token=***` 脱敏过滤器（WebSocket 连接日志不泄露 query token）。
- 健康检查：`GET http://127.0.0.1:8765/api/health` → `{"status":"ok","version":"1.1.0","paths":{"project_root":"...","hub_root":"...","data_dir":"...","tasks_dir":"...","rooms_dir":"...","archive_root":".../archive/deleted_workspaces"},"adapters":{"xiaoqi":"antigravity_q1|manual|mock","xiaoyu":"headless|mock|manual","xiaoqi_q1_ready":false,"xiaoyu_headless_ready":false}}`（布尔值动态反映 Q1 桥接配置与 Headless key/CLI 可用性；`paths` 为只读公开绝对路径，不含密钥/Token/CSRF）。
- 首次启动自动创建 `hub\data\tokens.local.json`（`owner` / `xiaoqi` / `xiaoyu` 三角色随机高熵 Token，文件权限 0600）。把对应 Token 填入前端「⚙️ 设置 → Token 登录」即可联调；**不要**把 Token 贴到群聊/日志/代码。
- CORS 白名单：`http://127.0.0.1:5173`、`http://localhost:5173`；WebSocket 需 query `token`，若带 `Origin` 则仅允许 localhost / 127.0.0.1（非浏览器客户端可省略 Origin，但仍须提供 Token）。

---

## 3. 状态机与安全护栏

- **房间状态**：`DRAFT → RUNNING → COMPLETED | PAUSED_LIMIT | PAUSED_BY_OWNER | PAUSED_ERROR`；`/start` 可从 `DRAFT/PAUSED_*` 恢复，`/extend` 增加 `max_turns` 并可 `auto_resume`。
- **原子预占**：`_ensure_dispatch` 在 `BEGIN IMMEDIATE` 事务中校验 `status='RUNNING' AND active_speaker IS NULL AND version=?`，先 `turn_count += 1`、`active_speaker=target`、写入 `dispatches(pending)` 才启动 Adapter；`max_turns` 硬顶，触顶转 `PAUSED_LIMIT`。
- **防自说自话**：按 `last_agent_sender` 判断；同一 Agent 连续发言无论 manual 还是自动派发都被拒绝（409）；owner 插话不重置 `last_agent_sender`，owner 显式 `next_speaker` 若等于上一个 Agent 也拒绝。
- **双签终止**：`approved_done` 必须 `reply_to` 一条同房间 `ready_to_finish` 消息，且 `sender != ready.sender`，且未被重复批准；校验通过立即 `COMPLETED`、停止派发、生成 `ReportCard`、插入 `system/report` 消息并单向导出 `tasks\<room_id>_summary.md`。
- **过期响应拦截**：Adapter 返回后复验 `status='RUNNING' AND active_speaker=agent AND expected_seq=dispatch.expected_seq`；owner `/pause`、`/stop` 或中途插话后晚到响应标记 `aborted` 丢弃，不入消息表、不触发下一回合。
- **Outbox + 崩溃恢复**：启动时把残留 `pending/running` 派发标记 `unknown`、对应房间置 `PAUSED_ERROR` 并生成阶段汇报；绝不静默重放。超时/异常/无效 Adapter 结果：派发 `failed`、房间 `PAUSED_ERROR`、消耗已预占 turn、不自动重试。
- **进程树强杀**：超时/急停调用 Adapter `cancel()`；Windows 用 `taskkill /PID <pid> /T /F` + psutil 递归清理，POSIX 用进程组；子进程以 `CREATE_NO_WINDOW` 启动。
- **阶段汇报**：`COMPLETED` 与全部 `PAUSED_*` 均生成 ReportCard（room_id、进度、双签引用、deliverables、open_risks、归档路径）并推送 `report_ready`；`/stop` 响应直接返回 `{"room", "report"}`。
- **WS 事件**：`room_snapshot`（连接即发窗口快照）、`message_created`、`room_updated`、`dispatch_status`、`report_ready`、`collab_mode_changed`、`room_deleted`，字段与契约 §4 一致。
- **归档只读**：归档只新增 `tasks\<room_id>_summary.md`，不修改历史文档或旧收件箱文件。

---

## 4. REST / WS 契约实现说明

严格对齐 [`hub/API_CONTRACT.md`](../API_CONTRACT.md)：
- 所有对象字段与契约示例一致：`Room`（含后续增量字段 `room_type/burst_limit/burst_remaining/waiting_for_owner/permission_mode/collab_mode/collab_state/auto_parallel_enabled/阶段与暂停锚点字段`）、`Message`、`ReportCard` 均以 `set(keys)` 断言测试；后端内部隐藏字段（`initial_prompt`、`adapter_state_json` 等）不暴露在 API。
- `POST /api/rooms` 支持 `auto_start=true`（前端默认），返回的 `room` 已反映启动/预占后的最新状态；`initial_message` 为 `owner/owner_cmd`。
- `GET /api/rooms` 按 `updated_at DESC, id DESC`；`GET /api/rooms/{id}/messages` 支持 `after_seq`/`limit`（1..500）及 v1.4 窗口分页（`tail/before_seq/mode/signals`）。
- `POST /api/rooms/{id}/extend` 的 `auto_resume=true` 可把 `PAUSED_LIMIT/PAUSED_BY_OWNER/PAUSED_ERROR/DRAFT` 拉回 `RUNNING`（前提 `turn_count < max_turns` 且 `next_speaker != last_agent_sender`）。
- `room.expected_seq` 是“当前最后一条消息 seq”（含 system/report 消息）；客户端发消息带 `expected_seq` 时必须等于当前值，否则 409。响应 `room` 为提交/预占后的最新快照，前端可直接覆盖状态。
- 额外兼容：`adapter_xiaoyu` 允许 `manual`（仅用于离线测试/人工控制），前端默认仍 `headless`；`adapter_xiaoqi` 为 `antigravity_q1|manual|mock`（后端默认仍 `manual` 兼容旧客户端，前端默认 `antigravity_q1`）。
- `POST /api/rooms/{id}/messages` 仅接受外部可伪造性安全的 `kind`：`system`/`report` 一律拒绝；`owner` 仅可发 `chat|owner_cmd`；`xiaoqi/xiaoyu` 可发 `chat|proposal|review|evidence|ready_to_finish|approved_done`，但 `manual` 适配器下才能通过 API 发（自动适配器房间只能由 Adapter 写消息，防双写）。
- owner 插话：若当前有自动派发在途，先中止该派发（`aborted`、杀进程/取消任务），再落 owner 消息并保留 `last_agent_sender`。

### 4.1 Phase 2 扩展（契约 v1.1）

- `adapter_xiaoqi` 新增 `antigravity_q1`；`HubService` 注册真实 `xiaoqi_adapter.AntigravityQ1Adapter(bridge_file=hub\data\q1_bridge.local.json)`。
- **Q1 桥接端点**（免重启刷新）：
  - `GET /api/adapters/xiaoqi/q1-bridge`（任意合法 Token）→ 脱敏状态（`configured/source/ls_address/project_id/brain_dir/model/auto_archive/updated_at`），**永不回显 `csrf_token`**；
  - `POST /api/adapters/xiaoqi/q1-bridge`（仅 `owner` 或 `xiaoqi`；`xiaoyu` 403）→ `save_q1_bridge` 原子落盘并返回脱敏状态；非 loopback 地址 400；校验错误 422 也会把 `csrf_token` 输入字段擦除为 `***`；
  - `csrf_token` 已加入 Hub 全局脱敏集合（启动时读已有配置 + 每次提交即时记住），错误/审计/日志不外泄；Q1 Adapter 自身亦做 CSRF 脱敏。
- **共享 `coral-control` 结构化双签**：`HeadlessCliAdapter` 复用 `xiaoqi_adapter.protocol.build_turn_prompt` 与 `parse_structured_reply`（与 `AntigravityQ1Adapter` 同协议）；自动 Adapter 回复会剥离尾部 `coral-control` 块，还原 `kind=chat/proposal/review/evidence/ready_to_finish/approved_done`、`reply_to`、`refs`、`mentions`；格式损坏静默降级 `chat`，无效 `approved_done`（缺/错 `reply_to`、自批、重复批准）降级 `review`，状态机保留最终硬拦截；Headless 始终 `--permission-mode read-only --approval-policy never`。
- **审批与受控提权端点（契约 v1.3 §5.3）**：`POST /api/rooms/{id}/approvals`（仅 owner，支持 `"@workspace"` 展开，`ttl_sec` 1..86400 默认 1800）；`POST /api/rooms/{id}/approvals/{approval_id}/revoke`（仅 owner，置 `status='revoked'`，**自下一回合生效**）；`PUT /api/rooms/{id}/write-scope`（仅 owner，支持 `"@workspace"`）；`GET /api/rooms/{id}/approvals`（非 owner 仅返回 `{"approvals":[...]}`，owner 额外返回 `effective_write_scope / active_approval_id / active_expires_at / workspace_dir`）。有效授权 = `room.write_scope ∩ 最新有效 owner 审批`，首版严格仅限 `rooms\<id>\workspace` 内。

### 4.2 Phase 3 扩展（契约 v1.2）

- **自由聊天室（`room_type="chat"`）**：
  - `Room` 增补字段：`room_type`（`task|chat`，默认 `task`）、`burst_limit`（1..6，默认 2）、`burst_remaining`、只读派生 `waiting_for_owner`；`chat` 房 `max_turns` 强制为 `0`，永不 `PAUSED_LIMIT`/`COMPLETED`，`POST /extend` 返回 409。
  - **owner 消息是唯一波次入口**：`chat` 中 `next_speaker` 覆写返回 400（目标仅由结构化 `mentions` 决定）；@ 单个 Agent → `burst_remaining=1`，且目标可等于 `last_agent_sender`（仅显式点名放宽）；无 @ / 同时 @ 两者 → `burst_remaining=burst_limit`，首位发言者为不同于 `last_agent_sender` 的 Agent（无历史时为 `starter`），波次内严格交替；每次 Agent 回复（含手动侧）扣 1，归零后 `next_speaker=None` 等待 owner；owner 插话取消在途工作并重置波次预算；`/start` 可在 `DRAFT/PAUSED_*` 或等待中的 chat 房开启新波次（body `starter` 可指定首位），`auto_start` 遵循初始消息 `mentions`。
  - **防误结案**：`chat` 中 `ready_to_finish`→`chat`、`approved_done`→`review`（清 `reply_to`），持久化时执行；`HeadlessCliAdapter` 解析时传入 `room_type`，`AntigravityQ1Adapter` 同协议，后端状态机再归一化一次；`/pause` 与 `/stop` 仍生成阶段汇报与归档。
- **显式删除房间 `DELETE /api/rooms/{id}?force=false&delete_summary=false&delete_workspace=true`**：
  - 仅 owner（非 owner 403，缺 Token 401，未知房间 404）；存在在途派发（`active_speaker` / `pending/running` dispatch / 活跃任务）且 `force=false` → 409；`force=true` 先置 `PAUSED_BY_OWNER`、标记 `aborted`、清空 active/next/burst、杀进程树（**不触发 `finalize_room` 或生成新报告**），再删除 DB 行；无在途工作的 `RUNNING` 房（等待手动/owner）可直接删除。
  - `_deleting_rooms` 墓碑防止并发/晚到派发或 `finalize_room` 复活；`_ensure_dispatch`、`_commit_dispatch_result`、`_handle_dispatch_failure`、`finalize_room` 以及 `pause/stop/post/start/extend` 均有删除保护；`_ensure_dispatch` 对已删房间安全返回 None；单 `BEGIN IMMEDIATE` 事务级联删除 `approvals → reports → messages → dispatches → rooms`，保留 `audit_events` 并追加 `room_deleted` 审计（不写 body/密钥）。
  - **防 ID 复用**：持久化 `room_id_seq(prefix,next_n)` 在创建事务内原子递增；迁移时用 `rooms` 与 `audit_events.room_id` 最大后缀播种；删掉当天最后一个房间后仍继续递增。
  - **归档保护**：默认保留 `tasks\<room_id>_summary.md`；`delete_summary=true` 仅在 DB 记录的 `summary_path` 与 `(tasks_dir / f"{room_id}_summary.md").resolve()` 完全一致且为真实非 symlink/junction 普通文件时删除（不信任客户端路径，不做 glob）；`rooms\<room_id>` 仅在路径安全且非链接时 `rmtree`；文件清理失败不回滚 DB，返回 `summary_deleted=false`/`workspace_deleted=false` 并附脱敏 warning；成功响应 `200 {"deleted":true,"room_id":"...","summary_deleted":bool,"workspace_deleted":bool}`。
  - WS：DB 提交成功后广播 `{"event":"room_deleted","room_id":"..."}`，随后 `EventBus.close_room(room_id, code=4004)` 关闭并注销该房间连接；此后不再广播该房间事件。
- **老库迁移**：`Database.__init__` 在确保 SCHEMA 后执行 `_migrate()`，用 `PRAGMA table_info(rooms)` + 幂等 `ALTER TABLE ADD COLUMN` 补三列（旧行默认 `task/2/0`）并初始化/合并 `room_id_seq`；不修改原表数据与 WAL/FULL 设置，重复启动幂等；单元测试使用临时旧库副本验证迁移后数据与 ID 序列。

### 4.3 Phase 3.1 扩展（Q1 断线自愈 Hub 协同）

- **`AdapterError.retryable`**：`backend\adapters\base.py` 增加向后兼容字段 `retryable: bool = False`（类默认 False，`__init__(*args, retryable=False)`）；失败审计 `dispatch_failed` 携带 `retryable`；Hub 不自动重放已失败派发。
- **失败报告去重**：`FAILURE_REPORT_COOLDOWN_SEC = 30.0` + 进程内 `self._failure_reports[room_id] = (fingerprint, monotonic_ts)`。`_handle_dispatch_failure` 对脱敏归一化后的 `(code, error)`（UUID/hex/空白）计算指纹：
  - 首次失败 / 指纹变化 / 冷却到期 → `finalize_room` 生成 `PAUSED_ERROR` 报告卡与 `report` 消息，审计 `failure_report_scheduled`；
  - 同房间同指纹在冷却期内（如立即 `/start` 重试仍不可达）→ 仍更新 dispatch=`failed`、房间=`PAUSED_ERROR`、`last_reason`，广播 `dispatch_status failed` + `room_updated`，但**跳过 `finalize_room`**（不新增 `report` 消息/`report_ready`/reports 行），审计 `failure_report_suppressed`；
  - Agent 成功回复（自动或手动）及删房时清除；去重状态保存在进程内存。
- **端到端失败/报告脱敏**：`_sanitize_failure_text()` 在 `_redact_secrets` 基础上继续移除 loopback/域名/IP:端口、`port/端口 N`、裸 `:NNNNN`、`csrf/csrf_token`、`session/session_id`、`authorization/bearer/api_key/token/ls_address` 键值及 `fake-conv-* / sess-* / session-*` 会话 ID，并替换已存储的 `adapter_state_json` session_id；统一用于 `dispatch.error`、`room.last_reason`、审计、WS `dispatch_status.detail`、ReportCard `open_risks` 与 summary Markdown。
- **`GET /api/health` 发现摘要**：调用 Q1 Adapter `discovery_status()`，保留全部旧字段并新增：
  - `xiaoqi_q1_discovery`：仅 `ok|rediscovering|unavailable`（非法值按 configured 回退）；
  - `xiaoqi_q1_generation`：非负整数（非法 → 0）；
  - `xiaoqi_q1_last_refresh_at`：严格 ISO 时间戳校验，否则 `null`；
  - `xiaoqi_q1_ready` 优先取 `discovery_status().configured` 再回退 `_q1_status`；**绝不暴露 `ls_address`、端口、`csrf_token`、`session_id`、project/brain 等**。
- **聊天室失败语义**：`_ensure_dispatch` 仍预先递增 `turn_count`；失败时不扣 `burst_remaining`、不改写 `next_speaker/last_agent_sender`，房间进入 `PAUSED_ERROR`（绝不 `COMPLETED`），不写 Agent 消息；`/start` 以新 `burst_limit` 预算重开 chat 波次。

### 4.4 持久会话生命周期（房间级，「房间在会话就在」）

- 房间生命周期内持久 `adapter_state_json` 绑定：`RUNNING`、`PAUSED_*`、`PAUSED_LIMIT`、`COMPLETED` 以及跨 `new-stage` 都跳过 `close_session()`，不归档、不标记 `invalidated/archived`，保留 `session_meta` 与 `last_delivered_seq`；跨阶段继续增量上下文（`context_mode=incremental`），`session_meta.stage` 仅记录最近服务阶段而非使绑定失效；`dispatch_completed.session_restarted` 不因阶段变化误置 `True`。
- 仅显式 `DELETE /api/rooms/{id}` 调用 `_close_sessions_for_room(reason="room_deleted")`（5s 超时，best-effort，失败不阻断删房）；Q1 会话在删房时经 `UpdateConversation(archived=true)` 归档。
- 自愈兜底保持：Q1 `GetConversation` 404/已归档、模型档位切换仍自动新建会话并走索引 bootstrap；升级前已 `archived/invalidated` 的旧会话不强解档；跨阶段 `approved_done` 拦截规则不变。

### 4.5 设置 · 存储位置配置（v1.8 / v0.3，仅 owner）

- `GET /api/config/paths`：返回 6 项可写路径（`data_dir` / `tasks_dir` / `rooms_dir` / `archive_dir` / `dsh_home` / `context_cache_dir`）的 `value` / `default_value` / `source` / `source_detail` / `locked_by_env` / `pending_restart` / `exists` 与 `config_file` / `config_files` / `restart_required` / `running_rooms` / `warnings`；`source` 来自 `Settings.env_sources`（启动时记录 `env` / 配置文件绝对路径 / default，运行时不靠 `os.environ` 反推）；只读预览不污染进程环境。
- `PUT /api/config/paths`：`{"set": {...}, "reset": [...], "confirm": true}` 仅 owner；白名单外/未知字段/重叠/非法路径 `422`，`locked_by_env` 或未 `confirm` `409`；无实际变更时返回 `200` 且不要求 `confirm`；`migrated` 恒 `false`；`CORAL_HUB_DIR`、`DEEPSEEK_API_KEY`、`CORAL_DSH_COMMAND` 等非白名单键绝不读写/回显。
- 定向原子回写：写入目标按 `hub/.env` 文件 → `hub/.env/config.txt` → `hub/backend/.env` 取首个已存在文件（都不存在则创建 `.env/config.txt`）；`reset` 跨所有候选文件移除该键；逐行保留注释 / BOM / CRLF-LF / `KEY：` 换行格式与 `CORAL_DSH_COMMAND` JSON 行，其余未改动行字节级不变；同目录临时文件 → `fsync` → 解析复核 → `os.replace` 原子替换；绝不热切当前 `Settings` / SQLite WAL，不自动迁移旧数据，需重启 `start_hub.ps1` 生效；`running_rooms > 0` 时可保存但返回警告。
- 测试：`backend/tests/test_storage_config.py` 全程 `tmp_path` 伪造配置（绝不读写真实 `.env`/data），覆盖 owner 鉴权 401/403、unknown/overlap/confirm 409/422、全角冒号与 DSH 行/BOM/CRLF 保留、跨文件 reset、`locked_by_env`、路径校验、noop、`pending_restart` 与不热切（`/api/health.paths` 前后不变）。

### 4.6 原生文件/文件夹选择对话框（v1.9，仅 owner）

- `POST /api/dialogs/pick-paths`：`{"mode": "files"|"folder", "initial_dir": string|null}` → `{"ok": true, "cancelled": bool, "paths": ["<绝对路径>", ...]}`；仅 `owner`（缺/错 Token 401、非 owner 403）；未知字段/mode/非法 `initial_dir` 422；`files` 多选文件、`folder` 单选目录，取消也返回 200；返回路径经 `resolve(strict=True)` 校验并去重（files 均为文件、folder 为目录）。
- `initial_dir` 可选；非空时必须为已存在本地目录绝对路径，拒绝相对/UNC/设备/控制字符/NUL/超长/文件/不存在路径；空字符串或纯空白视为省略。
- 原生对话框由 `native_picker.py` 拉起独立短命子进程调用 `tkinter.filedialog`（**绝不在 uvicorn 线程直接调 `Tk()`**）；Windows 使用 `CREATE_NO_WINDOW`，`root.withdraw()` + `-topmost` 置顶；父子 stdin/stdout JSON 均 `ensure_ascii=True` 纯 ASCII，规避中文路径的控制台代码页问题。
- 并发锁 `threading.Lock(blocking=False)` 同时仅允许一个对话框（占用返回 `409 PICKER_BUSY`，`finally` 释放）；子进程 `180s` 超时经 `process_utils.kill_process_tree` 强杀并返回 `504 PICKER_TIMEOUT`；启动失败/非零退出/坏 JSON/失效路径返回 `503 PICKER_UNAVAILABLE`。
- 只返回用户通过系统对话框选择的路径，不读取文件内容、不写盘；测试 `backend/tests/test_native_picker.py` 全部 mock 运行器与 `asyncio.create_subprocess_exec`，**pytest 绝不弹真实 GUI**。

### 4.7 宿主沙箱净化、派生缓存 fail-open 与断流重试（v0.5.1）

- **环境变量净化**：`config.py:scrub_sandbox_runtime_env()` 清理全部 `CODEBUDDY_SAFE_DELETE_*`、`CODEBUDDY_TOOL_CALL_ID`、`CODEBUDDY_CONVERSATION_*`、`CODEBUDDY_ROOT_REQUEST_ID`、`GENIE_TRASH_DIR`，仅剔除 `PYTHONPATH` 中含 `sandbox-center-runtime-kit` 的项；`main.py` 导入即调用，`adapters/headless.py::_build_env()` 对子进程 env 再净化。`start_hub.ps1` 在启动前同步执行启动层净化，并规整大小写重复代理变量；`-CheckOnly` 只输出关键环境变量的存在性/长度/来源。
- **派生缓存 fail-open**：`context_cache.py` 的 5 处清理/删除点（`_atomic_write_bytes` 临时文件 `unlink`、`_sync_full` / `_sync_incremental` 旧分片 `unlink`、`delete()` 的 source/mirror `rmtree`）捕获 `SystemExit`，保留原始异常且不阻塞消息主链路。
- **`STREAM_CLOSED` 单次重试**：仅当 `rc != 0`、无有效 `final.text` 且命中精确错误（`STREAM_CLOSED` / `stream ended before message_stop` / 结构化 `TRANSPORT` 错误码）时重试一次并复用原 `session_id`；等待 2s 前校验剩余 deadline；`backend_note` 标记 `transient_stream_retry=true`。注意：若失败回合已执行有副作用工具调用，重发可能重复执行，根治需 DSH 上游把该错误纳入重试策略。
- **测试**：`test_runtime_env_sanitization.py` 5 项、`test_context_cache.py` fail-open 4 项、`test_headless_adapter.py` 重试 5 项；`start_hub.ps1` 的环境净化/代理去重/诊断脱敏由 `test_start_hub_config.py` 双 shell 参数化覆盖。

### 4.8 房间级动态模型与思考强度（v1.10 / v0.5.2）

- **接口**：`GET /api/rooms/{room_id}/agent-models`（任意合法 Token 只读）返回 `{"room_id", "agents": [...]}`，每项含 `agent_id / display_name / adapter / provider / model / reasoning_effort / default_model / default_reasoning_effort / available_models / available_efforts / can_switch_model / can_switch_effort / editable / locked / lock_reason / apply_scope / source`；`PUT /api/rooms/{room_id}/agent-models/{agent_id}`（仅 `owner`，`extra="forbid"`、至少一项）校验能力白名单并持久化 `room_agent_models`；锁定 Agent（如 Q1 `new_session_only`）返回 `409`，非法值/未知字段/空载荷 `422`，未知 Agent `404`。
- **默认与能力**：Q1 `antigravity_q1` 当前会话锁定（新开会话才可指定模型/强度）；DSH `headless` 可切换 `available_models`（来自 `CORAL_DSH_AVAILABLE_MODELS`，默认 `["deepseek-flash"]`）与 `off / low / high / max`，`apply_scope="next_turn"`，默认强度 `chat=low`、`task/discuss=high`、`task/code=max`；配置保存后不打断在途回合，下回合派发生效。
- **DSH overlay 与状态隔离**：在 `<dsh_home>/overlays/` 预生成完整 `(provider, model, reasoning_effort)` YAML 并记录 `profiles/headless/cordis.patch.yml` 基线 SHA-256，基线变化自动重建/清理旧文件；子进程命令行传 `--profile headless --patch <overlay> --json`；为子进程注入 `BILI_SESSIONS_DIR=<DSH_HOME>/billion_context_sessions` 隔离 `billion-context` 插件状态。
- **审计与广播**：更新写 `agent_model_updated` 审计并广播 WS `agent_models_updated`；DSH `status/step_end` 的 `usage` 累加与 `tool_call` 计数写入 `dispatch_completed` 审计的 `token_usage`（含 `configured_model` / `reasoning_effort`）。测试 `test_agent_models.py` 全 mock 假子进程，不调用真实模型；B-010 陈旧派发修复由 `test_stale_dispatch_broadcast.py` 覆盖（事务提交后补广播 `dispatch_status aborted`，统一自动超时/房间级陈旧清理路径）。

### 4.9 房间重命名（v1.11 / v0.6.0）

- **接口**：`PUT /api/rooms/{room_id}/title`（仅 `owner`），请求体 `{"title": "..."}`（`extra="forbid"`、`StrictStr`、trim 后长度 1..200）；未知房间 `404`、删除中 `409`。
- **幂等与副作用**：与当前标题相同视为幂等 no-op（不递增版本、不写审计）；实际变更原子写入新标题并 `version+1`、刷新 `updated_at`，记录 `room_title_updated` 审计（`{from, to}`），提交后广播既有 WS `room_updated`，不触发任何派发或状态推进。
- **测试**：`test_room_title.py` 4 项，覆盖 owner 鉴权 401/403、trim 校验 422、未知房间/删除中、同标题幂等 no-op，以及实际变更的版本递增、审计、WS 广播与零派发副作用。

### 4.10 数学公式排版约束（v0.6.1）

- **共享常量与注入位置**：`hub/xiaoqi_adapter/protocol.py` 定义 `MATH_FORMAT_RULE`（要求统一使用行内 `$...$`、块级 `$$...$$`，块级公式前后保留空行并独立成段、勿放入列表缩进，不使用 `\(...\)` 或 `\[...\]`），注入全部四套共享输出模板：增量聊天、增量任务、全面聊天、全面任务。
- **测试**：`test_protocol.py` 新增 `test_math_format_rule_included_in_all_shared_output_templates`，覆盖四种模板模式并断言数学排版约束包含且仅出现一次、`coral-control` 块保留；`xiaoqi_adapter/tests` 共 30 项。

---

## 5. 自动化测试与冒烟

所有测试使用隔离临时目录与假 CLI，不触碰真实 `.env` / data / 密钥。

```powershell
cd hub
.\.venv\Scripts\python.exe -m pytest backend\tests xiaoqi_adapter\tests -q
```

测试覆盖：
- **Phase 1 / 2 / 3 验收项**：Mock 双签 4 回合与报告/归档、`max_turns` 限制与 `/extend`、鉴权/防连续发言/过期 seq/自批/伪造 kind、超时/恢复/进程树强杀、暂停/急停与晚到 `aborted`、缺 key fail-closed、Headless 假 CLI 集成与 session 续聊、归档只读保护；
- **配置与启动**：`.env` 候选优先级、`CORAL_HUB_DIR` 重定向、`CORAL_HUB_DATA_DIR`、`health.paths`、`start_hub.ps1`（PowerShell 5.1/7）解析与 BOM；
- **free chat**：`burst_limit` 波次、点名/交替/防误结案、owner 插话重置预算、手动侧扣减；
- **删除房间**：级联清理、audit 保留、归档保护、强杀、ID 不复用、WS `room_deleted`；
- **协议门禁与并行**：schema/STALE/ownership 校验、sync/async 双槽、自动并行开启/汇合 Closer/门禁降级；
- **持久会话与自愈**：Q1/DSH 会话绑定跨阶段保留、失败报告 30s 去重、health discovery 脱敏与端口漂移自愈；
- **文件预览**：白名单根、敏感文件黑名单、symlink/junction、大小与类型校验、行号锚点；
- **设置与存储位置**：owner-only 鉴权、来源/锁定/待重启、全角冒号与 DSH JSON 行/BOM/CRLF 保留、跨文件 reset、noop/confirm、路径校验、不热切；
- **原生路径选择（v1.9）**：owner-only 鉴权 401/403、mode/未知字段/`initial_dir` 422、files/folder/取消/中文路径、并发锁 409 与锁释放、坏结果/子进程失败 503、超时 504 杀进程树（全部 mock，无真实 GUI）。
- **宿主沙箱与断流加固（v0.5.1）**：runtime env 净化 5 项、`context_cache` 5 处删除/清理 fail-open 4 项、`STREAM_CLOSED` 收敛重试 5 项、`start_hub.ps1` 环境净化/代理去重/诊断脱敏双 shell 15 项。
- **动态模型与陈旧派发（v0.5.2）**：房间模型/思考强度默认值、锁定 Agent、越权/非法值/未知字段校验、持久化与删房级联、DSH `--patch` overlay 基线与子进程参数、`BILI_SESSIONS_DIR` 注入、Token 用量审计与 WS 广播；B-010 自动/手动陈旧派发 `aborted` 广播与前端思考气泡清理回归测试。
- **房间重命名（v0.6.0）**：`PUT /api/rooms/{room_id}/title` 的 owner 鉴权 401/403、trim 校验 422、未知房间 404、删除中 409、同标题幂等 no-op，以及实际变更的 `version+1`、`room_title_updated` 审计、WS `room_updated` 广播与零派发副作用（`test_room_title.py` 4 项）。
- **数学公式排版约束（v0.6.1）**：四套共享输出模板（增量聊天/增量任务/全面聊天/全面任务）均注入 `MATH_FORMAT_RULE`，`test_protocol.py` 新增四模板断言，`xiaoqi_adapter/tests` 共 30 项。

全量结果：**218 passed, 1 skipped**（含 10 项原生选择器测试，全部 mock 子进程，不触发真实弹窗；含 4 项房间重命名测试及 v0.6.1 共享模板数学排版约束断言）。

真实 uvicorn + WebSocket 冒烟：

```powershell
.\.venv\Scripts\python.exe backend\tests\live_smoke.py
```

以随机空闲回环端口启动真实 `uvicorn` 子进程，创建 Mock 房间并通过真实 `websockets` 客户端验证 `room_snapshot`、事件流与 ReportCard 一致性。

---

## 6. 已知限制 / 后续

- **受控写权限边界**：首版仅允许 `rooms\<id>\workspace` 内写入（**不可直写桌面或 `tasks/`**）；需 `room.write_scope` 与最新有效 `owner` 审批交集非空；撤销自下一回合生效；Antigravity Q1 侧为提示词软约束 + 事后哈希核对，不等同进程沙箱。
- **单 worker**：`uvicorn --workers >1` 不受支持；`start_hub.ps1` 提供一键启动；崩溃恢复、DB 备份与开机守护为后续工作。
- **Antigravity Q1 桥接依赖**：需要 Antigravity 会话侧本地语言服务保持运行，并通过 `sync_q1_bridge.py` 或 `POST /api/adapters/xiaoqi/q1-bridge` 刷新 `q1_bridge.local.json`；重启后需重新同步。
- **Q1 结构化输出依赖模型遵循**：若模型省略 `coral-control`，安全降级为 `chat` 而非伪造双签/崩溃；`PAUSED_LIMIT` 时 owner 可 `/extend` 或开启新话题。
- **Phase 3 边界**：`chat` 房不自动压缩/清理历史；单波由 `burst_limit≤6` 且需 owner 新消息开启下一波控制；`delete_summary=true` 永久删除归档（默认 false，前端二次确认）；`room_id_seq` 按天前缀持久化并跳过已删 ID。
- **Phase 3.1 边界**：失败报告去重为进程内 30s 冷却（重启后同指纹首次失败可再报一次；成功后清除）；`retryable` 仅审计透传，Hub 不自动重放已失败派发（预发送安全重试在 Q1 Adapter 内）；发现摘要以 Q1 Adapter `discovery_status()` 为准，`GET /api/adapters/xiaoqi/q1-bridge` 仍保留脱敏后的 `ls_address`（需 owner/xiaoqi 管理桥接，非 `/api/health`）。
- **人格卡/日记**：默认不加载，需通过环境变量显式配置路径；文件不存在时安全返回空；`CORAL_DISABLE_MEMORY_INJECTION=1` 可整体关闭。

---

## 7. 与前端联调速查

1. 一键启动：在仓库根执行 `pwsh -NoProfile -File .\hub\start_hub.ps1`（等价的分别启动命令见 §2.3）。
2. 打开前端 `http://127.0.0.1:5173`，将 `hub\data\tokens.local.json` 中 `owner/xiaoqi/xiaoyu` 填入前端「⚙️ 设置 → Token 登录」（脚本只提示路径，不打印 Token）。
3. 建房可选择 **「🎯 协作任务房」**（限轮 + 双签）或 **「💬 自由聊天室」**（不限轮数，`burst_limit` 1..6 默认 2）；自动引擎选 `adapter_xiaoqi=antigravity_q1`、`adapter_xiaoyu=headless`，离线体验可选 `manual/manual` 或 `mock/mock`。
4. 侧边栏房间列表 🗑️ 删除房间：默认保留 `tasks\<room_id>_summary.md` 且勾选 `delete_workspace=true`；勾选「同时删除归档」才传 `delete_summary=true`；运行中房间需 force 勾选才允许强杀删除。
5. 任何 401/403/409 响应均为 JSON `{"detail": "..."}`，前端 `api.js` 已按此解析。
