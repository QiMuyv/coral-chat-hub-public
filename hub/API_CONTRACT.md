# Coral Chat Hub v1.0 · 前后端统一接口契约（Canonical API Contract）

[中文](./API_CONTRACT.md) | [English](./API_CONTRACT.en.md)

> **版本**：v1.11（v1.10 基础 + 仅 `owner` 可用的房间重命名 `PUT /api/rooms/{room_id}/title`；100% 向后兼容 v1.0–v1.10）｜2026-12-30  
> **v1.11 内容**：新增仅 `owner` 可用的房间重命名端点：`PUT /api/rooms/{room_id}/title`（`{"title": "..."}`，`extra="forbid"`；trim 后 1..200 字符，422 校验；房间不存在 404、删除中 409；同标题幂等 no-op 不增 version/不写审计/不广播；成功写 `room_title_updated` 审计 `{from,to}` 并广播既有 WS `room_updated`，详见 §11）  
> **v1.10 内容**：新增房间级动态「模型与思考强度」接口：`GET /api/rooms/{room_id}/agent-models`（任意合法 Token 只读）与 `PUT /api/rooms/{room_id}/agent-models/{agent_id}`（仅 `owner`）；适配器能力声明、`room_agent_models` 表持久化、DSH `--patch` overlay 下回合生效、Token 用量写入 `dispatch_completed` 审计，并新增 WS `agent_models_updated` 事件（详见 §10）  
> **v1.9 内容**：新增仅 `owner` 可用的 `POST /api/dialogs/pick-paths`：由独立短命子进程调用本机原生文件/文件夹选择框（`tkinter.filedialog`），`files` 多选文件 / `folder` 单选文件夹，返回规范化绝对路径；`CREATE_NO_WINDOW`、ASCII-safe JSON、180s 超时、并发锁 `409 PICKER_BUSY`（详见 §9）  
> **v1.8 增补（只读预览权限放宽）**：所有房间均可只读预览项目根文件（`root_kind="project"`）及本机任意可读文件（任意文件夹/盘符，`root_kind="local"`）；继续保留敏感文件/密钥/数据库/日记/数据目录与运行时目录黑名单（详见 §5.5）  
> **v1.8 内容**：新增仅 `owner` 可用的 `GET /api/config/paths` 与 `PUT /api/config/paths`：6 项存储路径白名单、来源追踪（`env` / `config_file` / `default`）、`locked_by_env` 拒绝、`confirm` 闸门、无变化 noop、`pending_restart`、运行中房间警告；定向原子写回本地 `.env`，不热切、不自动迁移、不开放 `CORAL_HUB_DIR`（详见 §8）  
> **v1.7 内容**：`GET /api/health` 新增只读公开 `paths`（`project_root` / `hub_root` / `data_dir` / `tasks_dir` / `rooms_dir` / `archive_root`），供前端去除本机盘符硬编码；纯加法字段，原字段与鉴权不变  
> **v1.5 内容**：聊天气泡增强配套的只读文件预览（`GET /api/rooms/{id}/file`，详见 §5.5）  
> **v1.6 内容**：补录已上线的 `POST /api/rooms/{id}/collab-mode`、`POST /api/rooms/{id}/auto-parallel`、`GET /api/rooms/{id}/protocol-gate`、`ready_to_parallel` / `approve_parallel` 消息与 `coral-control` 新字段、Room 并行/阶段/暂停公开字段与 WS `collab_mode_changed` 事件（纯契约文档对齐，无后端行为变更）  
> **v1.4 内容**：v1.4 扩展：SSOT 轮数口径排除主人/系统/失败回合、三档 `permission_mode`、`PAUSED_NEEDS_OWNER_INPUT`、暂停期主人发言与「发送并恢复」、结案后多阶段 `stage` 不可变归档  
> **监听地址**：后端 `http://127.0.0.1:8765`｜前端 `http://127.0.0.1:5173`（仅本地回环）  
> **CORS 白名单**：`http://127.0.0.1:5173`, `http://localhost:5173`

---

## 1. 鉴权约定

* 三角色固定 ID：`owner`、`xiaoqi`、`xiaoyu`（系统消息固定为 `system`，不可由外部客户端伪造）。
* **HTTP 请求头**：`Authorization: Bearer <role_token>`
* **WebSocket 鉴权**：`ws://127.0.0.1:8765/ws/rooms/{room_id}?token=<role_token>`（或子协议/首包鉴权，MVP 推荐 query `token` + 校验 `Origin` 仅允许 localhost/127.0.0.1）。
* 后端启动初始化时若未存在凭证文件，自动生成 3 个随机高熵本地 token 写入受限文件 `C:\CoralChatHub\hub\data\tokens.local.json`（只存原文供 owner 复制粘贴，数据库/内存只存 SHA-256 哈希；严禁打印明文 token 到群聊或普通日志）。
* 健康检查免鉴权：`GET /api/health` → `{"status": "ok", "version": "1.1.0", "paths": {"project_root": "C:\\CoralChatHub", "hub_root": "C:\\CoralChatHub\\hub", "data_dir": "C:\\CoralChatHub\\hub\\data", "tasks_dir": "C:\\CoralChatHub\\tasks", "rooms_dir": "C:\\CoralChatHub\\rooms", "archive_root": "C:\\CoralChatHub\\archive\\deleted_workspaces"}, "adapters": {"xiaoqi": "antigravity_q1|manual|mock", "xiaoyu": "headless|mock|manual", "xiaoqi_q1_ready": true, "xiaoyu_headless_ready": true}}`（旧字段完全兼容，严禁返回任何密钥/CSRF 原文）。
  * `paths`（v1.7 新增）全部为 `resolve()` 后的绝对路径字符串：`project_root` = `hub_dir.parent`、`hub_root` = `hub_dir`、`data_dir` = 数据目录（DB/tokens/q1_bridge/context_cache 等所在根）、`tasks_dir`、`rooms_dir`、`archive_root` = `<archive_dir>/deleted_workspaces`（与 `GET /api/archives/workspaces` 的 `archive_root` 一致）；不含任何 Token/Key/CSRF 字段。

---

## 2. 枚举与核心对象 Schema

### 2.1 Room 状态 (`status`)
`DRAFT` | `RUNNING` | `COMPLETED` | `PAUSED_LIMIT` | `PAUSED_BY_OWNER` | `PAUSED_ERROR` | `PAUSED_NEEDS_OWNER_INPUT`

### 2.1.1 房间权限档位 (`permission_mode`，v1.4 新增)
* `read_only`：严格只读（`discuss` / 聊天室默认；历史房间、缺失或非法字段一律 fail-closed 回退为此档）
* `workspace_rw`：仅工作区读写（`code` 执行模式新建 UI 默认，绑定 `rooms/<id>/workspace`；DSH 走进程级 `workspace-write` 沙盒含 OS temp 例外，Q1 侧为提示词软约束）
* `full_rw`：完全读写（高风险，创建及中途提权均强制要求 `confirm_full_rw=true`；DSH 走 `danger-full-access` + `--approval-policy never` 且**无 OS 级黑名单拦截**，Q1 侧为提示词软约束）

### 2.2 任务模式 (`task_mode`) 与默认超时
* `discuss`：默认单轮超时 **`600`** 秒
* `code`：默认单轮超时 **`1200`** 秒

### 2.3 消息类型 (`kind`)
`chat` | `proposal` | `review` | `evidence` | `ready_to_parallel` | `approve_parallel` | `ready_to_finish` | `approved_done` | `owner_cmd` | `system` | `report`

### 2.4 `Room` 对象（v1.2 新增 `room_type / burst_limit / burst_remaining / waiting_for_owner`）
```json
{
  "id": "R-20250101-01",
  "title": "示例协作任务：API 联调方案",
  "room_type": "task",
  "status": "RUNNING",
  "task_mode": "discuss",
  "turn_timeout_sec": 600,
  "max_turns": 6,
  "turn_count": 2,
  "burst_limit": 2,
  "burst_remaining": 0,
  "waiting_for_owner": false,
  "stop_criteria": "双方就接口联调协议达成一致并双签",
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
> 兼容说明：`room_type` 默认 `"task"`；`room_type == "chat"` 时 `max_turns` 归一化为 `0`（不限总轮数），`waiting_for_owner = (room_type == "chat" and status == "RUNNING" and active_speaker is None and next_speaker is None and burst_remaining == 0)`。
>
> **v1.6 公开字段补全**（`room_public()` 实际返回；旧字段保持不变）：
> - 权限与并行协作：`permission_mode`（`read_only|workspace_rw|full_rw`）、`active_speakers: string[]`（sync 时为当前单槽或空数组，async 时为并行槽位列表）、`collab_mode: "sync"|"async_window"`、`auto_parallel_enabled: boolean`、`last_reason: string|null`；
> - `collab_state` 白名单对象：`{window_seq:int, window_id:string|null, barrier_id:string|null, integrator:string|null, required_agents:string[], arrived:{[agent]:{seq:int,ts:string,turn_no:int}}, closer:string|null, awaiting_closer:boolean, opened_at:string|null, closed_at:string|null, last_gate_result:{ok:boolean,has_protocol_files:boolean,error_codes:string[],stale_hids:string[],checked_at:string}|null, pending_parallel:{ready_msg_id,sender,seq,stage,required_agents,integrator,barrier_id}|null}`；
> - 阶段与暂停锚点：`current_stage:int`、`stage_start_seq:int`、`stage_start_turn:int`、`stage_turn_count:int`、`paused_at_seq:int|null`、`last_consumed_owner_seq:int`、`owner_question:string|null`、`owner_input_asker:"xiaoqi"|"xiaoyu"|null`、`stages: StageArchive[]`（`StageArchive = {room_id, stage, stop_criteria, start_seq, start_turn, ready_msg_id, approved_msg_id, completed_at, created_at}`）。

### 2.5 `Message` 对象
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
  "content": "Markdown 正文...",
  "refs": ["C:\\CoralChatHub\\tasks\\sample_deliverable.md"],
  "created_at": "2026-12-25T12:01:20+08:00"
}
```

### 2.6 `ReportCard` 对象（随 `kind="report"` 消息或 `GET /api/rooms/{id}` 返回）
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

## 3. HTTP REST 端点

| 方法 | 路径 | 权限 | 请求体 / 查询参数 | 返回 |
|---|---|---|---|---|
| `GET` | `/api/health` | 无 | - | 服务状态、可用 Adapter 与只读公开路径 `paths`（六字段，见 §1） |
| `GET` | `/api/config/paths` | 仅 `owner` | - | 只读存储位置配置状态（`items` / `config_file` / `config_files` / `restart_required` / `running_rooms` / `warnings`，见 §8.2） |
| `PUT` | `/api/config/paths` | 仅 `owner` | `{"set": {<field>: "<绝对路径>"}, "reset": ["<field>"], "confirm": bool}`（字段白名单与语义见 §8.3） | 定向写回本地配置文件，不热切；`{ok, saved_fields, reset_fields, config_file, restart_required, migrated, warnings, items}` |
| `POST` | `/api/dialogs/pick-paths` | 仅 `owner` | `{"mode": "files"\|"folder", "initial_dir": string\|null}`（见 §9） | 弹出本机原生文件/文件夹选择框；`{"ok": true, "cancelled": bool, "paths": ["<绝对路径>", ...]}`（取消也 200） |
| `GET` | `/api/me` | 任意合法 Token | - | `{"role": "owner\|xiaoqi\|xiaoyu"}` |
| `GET` | `/api/rooms` | 任意合法 Token | - | `{"rooms": [Room, ...]}`（按 `updated_at` 倒序） |
| `POST` | `/api/rooms` | 仅 `owner` | `title`, `initial_prompt`, `room_type="task\|chat"`, `burst_limit=2`（`1..6`）, `stop_criteria=""`, `max_turns=6`（`chat` 房归零 `0`）, `task_mode="discuss\|code"`, `permission_mode?="read_only\|workspace_rw\|full_rw"`, `confirm_full_rw=false`, `turn_timeout_sec?`, `starter="xiaoyu"`, `write_scope=[]`, `adapter_xiaoqi="antigravity_q1\|manual\|mock"`, `adapter_xiaoyu="headless\|mock\|manual"`, `auto_start=false`, `refs=[]`, `mentions=[]` | `{"room": Room, "initial_message": Message}`（初始状态 `DRAFT`，若 `auto_start=true` 则直接启动） |
| `DELETE` | `/api/rooms/{id}` | 仅 `owner` | `?force=false&delete_summary=false&delete_workspace=false` | `200 {"deleted": true, "room_id": "...", "summary_deleted": bool, "workspace_deleted": false, "workspace_archived": bool, "archive_id": str \| null}`（`delete_workspace=true` 时改为原子移入 `archive/deleted_workspaces/<archive_id>/` 而非硬删；有在途派发且 `force=false` 返回 `409`） |
| `GET` | `/api/archives/workspaces` | 任意合法 Token | - | `{"archive_root": "...", "archives": [...], "retained_workspaces": [...]}`（查看已归档工作区与已删房间但保留在 `rooms/` 的工作区） |
| `POST` | `/api/archives/workspaces/{room_id}/archive` | 仅 `owner` | - | 将已删房间仍保留在 `rooms/{room_id}` 的工作区原子移入归档箱（若房间仍活跃返回 `409`） |
| `DELETE` | `/api/archives/workspaces/{archive_id}` | 仅 `owner` | `?confirm=true`（必传，否则 `400`） | 经二次确认后永久删除单个归档目录并返回 `{"deleted": true, "archive_id": "...", "room_id": "...", "freed_bytes": int}` |
| `GET` | `/api/rooms/{id}` | 任意合法 Token | - | `{"room": Room, "latest_report": ReportCard \| null}` |
| `GET` | `/api/rooms/{id}/file` | 任意合法 Token（仅 Bearer 头） | `?path=<文件路径或 file:///...#Lx-Ly>&mode=text\|raw` | 文本预览 JSON 或光栅图二进制（详见 5.5；只读，白名单 + 敏感黑名单） |
| `GET` | `/api/rooms/{id}/messages` | 任意合法 Token | 窗口分页：`?tail=true&limit=30`、`?before_seq=<seq>&limit=30`，并兼容旧 `?after_seq=0&limit=200`（`limit` `1..500`；`tail=true` 与游标互斥、`after_seq` 与 `before_seq` 互斥，冲突返回 `422`；详见 5.4） | `{"messages": [Message, ...], "mode": "tail\|before\|after", "has_more": bool, "oldest_seq": int\|null, "latest_seq": int\|null, "room_latest_seq": int\|null, "signals": {"latest_ready_to_finish": Signal\|null, "latest_ready_to_parallel": Signal\|null}}`（`Message` 对象键集合不变） |
| `POST` | `/api/rooms/{id}/messages` | 合法 Token | `kind`, `content`, `mentions=[]`, `reply_to=null`, `refs=[]`, `expected_seq?`, `next_speaker?`（`owner` 可选显式指定下一棒）, `needs_owner_input=false`, `owner_question?`, `resume=false`（仅 `owner` 可在暂停态发送并恢复）, `parallel_spec?`（manual 侧 `ready_to_parallel` 可选） | `{"message": Message, "room": Room}`（`needs_owner_input=true` 进入 `PAUSED_NEEDS_OWNER_INPUT`；manual 侧 `approve_parallel` 校验通过会原子开启 async 窗口并插入系统消息） |
| `POST` | `/api/rooms/{id}/collab-mode` | 仅 `owner` | `{"mode": "sync\|async_window", "barrier_id?": "B-...", "integrator?": "xiaoqi\|xiaoyu", "required_agents?": ["xiaoqi","xiaoyu"], "next_speaker?": "xiaoqi\|xiaoyu", "auto_dispatch?": true}` | `{"room": Room, "collab_mode": "sync\|async_window", "window_id": string\|null, "cancelled_dispatches": int}`（切 `async_window` 插入系统消息并触发 `collab_mode_changed`；chat 房/已在 async/同步在途派发/DRAFT 或 COMPLETED/required 含 manual/预算不足均返回 `409`；切回 `sync` 会中止在途并行 dispatch） |
| `POST` | `/api/rooms/{id}/auto-parallel` | 仅 `owner` | `{"enabled": boolean}` | `{"room": Room, "auto_parallel_enabled": boolean}`（仅 `task` 房可开启，`chat` 房返回 `409`；关闭时清空 `collab_state.pending_parallel`） |
| `GET` | `/api/rooms/{id}/protocol-gate` | 任意合法 Token | - | `{"ok": bool, "has_protocol_files": bool, "error_codes": string[], "errors": string[], "stale_hids": string[], "checked_files": int, "checked_at": string}`（只读校验本房 `workspace` 的 v0.2 协议门禁，绝不写盘） |
| `POST` | `/api/rooms/{id}/start` | 仅 `owner` | `{"starter?": "xiaoqi\|xiaoyu"}` | `{"room": Room}`（从 `DRAFT/PAUSED_*` 进入 `RUNNING` 并触发下一棒） |
| `POST` | `/api/rooms/{id}/pause` | 仅 `owner` | `{}` | `{"room": Room}`（置 `PAUSED_BY_OWNER`、发阶段汇报卡、取消在途派发） |
| `POST` | `/api/rooms/{id}/stop` | 仅 `owner` | `{"reason?": "..."}` | `{"room": Room, "report": ReportCard}`（强杀进程树、清空队列、生成汇报并归档） |
| `POST` | `/api/rooms/{id}/extend` | 仅 `owner` | `{"add_turns": 2, "auto_resume": true}` | `{"room": Room}`（`max_turns += add_turns`，可选自动恢复 `RUNNING`） |
| `POST` | `/api/rooms/{id}/new-stage` | 仅 `owner` | `{"add_turns": 6, "stop_criteria?": "...", "starter?": "xiaoyu\|xiaoqi", "auto_resume": true}` | `{"room": Room, "stage_message": Message}`（保留旧阶段双签归档不可变，显式开启新阶段） |
| `GET` | `/api/rooms/{id}/stages` | 任意合法 Token | - | `{"stages": [StageArchive, ...]}` |
| `PUT` | `/api/rooms/{id}/permission-mode` | 仅 `owner` | `{"permission_mode": "read_only\|workspace_rw\|full_rw", "confirm_full_rw": false, "write_scope?": [...]}` | `{"room": Room}`（中途提/降权留痕，下回合生效；升至 `full_rw` 须 `confirm_full_rw=true`） |
| `PUT` | `/api/rooms/{room_id}/title` | 仅 `owner` | `{"title": "新房间名"}`（`extra="forbid"`；见 §11） | `{"room": Room}`；trim 后 1..200 字符，非法 422、未知房间 404、删除中 409；同标题幂等 no-op |
| `GET` | `/api/rooms/{room_id}/agent-models` | 任意合法 Token | - | `{"room_id": "...", "agents": [AgentModelEntry, ...]}`（Q1 锁定、DSH 可切换；字段与语义见 §10.1） |
| `PUT` | `/api/rooms/{room_id}/agent-models/{agent_id}` | 仅 `owner` | `{"model"?: string, "reasoning_effort"?: string}`（至少一项，未知字段 422；见 §10.2） | 持久化覆盖并返回同样的 `{"room_id": "...", "agents": [...]}`；锁定 Agent 409、未知 Agent 404、非法值 422 |

---

## 4. WebSocket 实时事件协议（`/ws/rooms/{id}?token=...`）

后端向房间内所有已连接客户端广播 JSON 事件：
* `{"event": "room_snapshot", "room": Room, "messages": [Message, ...], "latest_report": ReportCard | null, "mode": "tail", "has_more": bool, "oldest_seq": int | null, "latest_seq": int | null, "room_latest_seq": int | null, "signals": {"latest_ready_to_finish": Signal | null, "latest_ready_to_parallel": Signal | null}}`（刚连上时立即推送**最新 30 条**窗口快照，按 `seq` 升序；旧键 `room` / `messages` / `latest_report` 保留）
* `{"event": "message_created", "message": Message, "room": Room}`
* `{"event": "room_updated", "room": Room}`
* `{"event": "dispatch_status", "room_id": "...", "agent": "xiaoyu", "status": "running|completed|failed|aborted", "turn_no": 2, "detail": "..."}`
* `{"event": "report_ready", "room": Room, "report": ReportCard}`
* `{"event": "collab_mode_changed", "room_id": "...", "collab_mode": "sync|async_window", "window_id": "W-1"|null, "barrier_id": "B-003"|null, "closer": "xiaoqi"|"xiaoyu"|null, "cancelled_dispatches": int, "room": Room}`（手动切换模式、手动开窗、自动开窗后广播）
* `{"event": "room_deleted", "room_id": "..."}`（DB 删除提交成功后广播；对应 §6.2 第 4 条）
* `{"event": "agent_models_updated", "room_id": "...", "agent_models": {"room_id": "...", "agents": [AgentModelEntry, ...]}}`（模型/思考强度更新持久化后广播；`agent_models` 为与 `GET` 相同结构的完整房间模型载荷，见 §10）

---

## 5. Phase 2 扩展契约（v1.1，向后兼容）

### 5.1 Antigravity Q1 桥接端点（免重启刷新本地凭据）

| 方法 | 路径 | 权限 | 请求体 | 返回 |
|---|---|---|---|---|
| `GET` | `/api/adapters/xiaoqi/q1-bridge` | 任意合法 Token | - | `{"configured": bool, "source": "bridge_file\|env\|none", "ls_address": "localhost:...", "model": "pro\|flash\|flash_lite", "auto_archive": true, "updated_at": "..."}`（**绝不回显 `csrf_token`**） |
| `POST` | `/api/adapters/xiaoqi/q1-bridge` | `owner` 或 `xiaoqi` | `{"ls_address": "localhost:2088", "csrf_token": "...", "project_id?": "...", "brain_dir?": "...", "model?": "pro\|flash\|flash_lite", "auto_archive?": true}` | 同 `GET` 脱敏状态对象（同时原子落盘至 `hub\data\q1_bridge.local.json`，日志严禁记录 `csrf_token`） |

### 5.2 双 Agent 统一结构化发言协议（`coral-control` 尾部信封）

为使真实 `AntigravityQ1Adapter`（Xiaoqi）与 `HeadlessCliAdapter`（Xiaoyu）均能自主完成 `proposal → review → ready_to_finish → approved_done` 双签闭环以及 `ready_to_parallel → approve_parallel` 并行窗口闭环，双方自动 Adapter 共用 `xiaoqi_adapter/protocol.py` 定义的尾部控制块：

````markdown
（面向群聊展示的正常 Markdown 回复正文）

```coral-control
{"kind": "proposal|review|evidence|chat|ready_to_parallel|approve_parallel|ready_to_finish|approved_done", "reply_to": null, "refs": [], "mentions": ["xiaoyu"], "needs_owner_input": false, "owner_question": null, "parallel_spec": null}
```
````

**Fail-Safe 解析与护栏**：
1. 成功解析后，后端剥离 `coral-control` 代码块，仅将纯净正文写入 `messages.content`，并将 `kind / reply_to / refs / mentions / needs_owner_input / owner_question / parallel_spec` 填回 `DispatchResult`；
2. 若模型漏写或格式损坏，**静默降级为 `kind="chat"`** 并保留原文，绝不让房间因格式抖动转 `PAUSED_ERROR`；
3. 若模型产出 `approved_done` 但 `reply_to` 缺失、不指向另一位 Agent 的 `ready_to_finish` 或企图自批，解析器**自动降级为 `kind="review"`**（同时状态机仍保有最终 4xx 硬拦截，双保险防自批）；
4. 严禁自动升级写权限：房间默认仍为严格 `read_only`（三档权限见 §2.1.1）；
5. `needs_owner_input=true` 时若同时出现 `ready_to_finish` / `approved_done` / `ready_to_parallel` / `approve_parallel`，自动降级为 `proposal` / `review` 并清空 `reply_to`；`owner_question` 截断上限 500 字符；房间转 `PAUSED_NEEDS_OWNER_INPUT`；
6. `parallel_spec` 仅对 `ready_to_parallel` 生效并归一化为 `{required_agents, integrator, barrier_id}`；`approve_parallel` 必须精确 `reply_to` 当前有效的 `ready_to_parallel`（跨 Stage / 自批 / 重放 / 主人新指示 / 出现更新正式消息均降级为 `review`）；
7. `chat` 房内双签/并行类型统一降级（`ready_to_finish`/`ready_to_parallel` → `chat`，`approved_done`/`approve_parallel` → `review`）；自动派发/结构化解析路径下，`async_window` 期间并行类与结案类同样自动降级，禁止单方结案；manual 发帖路径在 `async_window` 直接返回 `409`（详见 §7.1）。

### 5.3 主人写范围审批与受控提权（v1.3，首版仅限 `rooms/<id>/workspace`）

| 方法 | 路径 | 权限 | 请求体 | 返回 |
|---|---|---|---|---|
| `POST` | `/api/rooms/{id}/approvals` | 仅 `owner` | `{"scope": ["..."], "ttl_sec": 1800}`（支持 `"@workspace"` 占位符自动展开为当前房 `workspace` 绝对路径） | `{"approval": {"id", "room_id", "scope", "status", "approved_by", "expires_at", "created_at"}}` |
| `GET` | `/api/rooms/{id}/approvals` | 任意合法 Token | - | 非 `owner`：`{"approvals": [...]}`；`owner` 额外加法返回 `effective_write_scope`、`active_approval_id`、`active_expires_at`、`workspace_dir`（不改 `Room` 键集合） |
| `POST` | `/api/rooms/{id}/approvals/{approval_id}/revoke` | 仅 `owner` | `{}` | `{"approval": {..., "status": "revoked"}}`（撤销自**下一回合**生效，不打断在途回合） |
| `PUT` | `/api/rooms/{id}/write-scope` | 仅 `owner` | `{"write_scope": ["..."]}`（支持 `"@workspace"`） | `{"room": Room}` |

**Fail-Closed 授权判定铁律**：
1. 有效写授权 = 房间 `write_scope` ∩ **最新一条**（按 `created_at DESC, rowid DESC, id DESC` 保证同秒确定性最新）未过期 `owner` 审批 `scope`，且所有路径必须经 `Path.resolve` + `os.path.normcase` + `commonpath` 严格落在 `rooms/<id>/workspace` 内；
2. 拒绝相对路径、`*`、盘符根、`..`、symlink/junction 逃逸与敏感黑名单（`.env`、`tokens.local.json`、`q1_bridge.local.json`、`coral_hub.db*`、`dsh_home`、`*diary*.md`、`.git`）；
3. `expires_at` 必须为带时区 ISO 时间并转 UTC 比较，naive/解析失败一律视作过期；
4. 首版不放开桌面或 `tasks/`；Xiaoyu 侧走进程级 `--permission-mode workspace-write --approval-policy never`（注：DSH `workspace-write` 内置允许 OS `%TEMP%` 临时目录，桌面/项目外部均被硬拒），Xiaoqi Q1 侧为提示词软约束 + 事后核对。

### 5.4 消息窗口分页与缓冲读取（v1.4，向后 100% 兼容）

**默认窗口**：`tail` / `before_seq` / WS `room_snapshot` 默认 `limit=30`；显式 `after_seq` 保留旧默认 `limit=200`，旧调用 `?after_seq=0&limit=200/500` 语义与返回 `messages` 完全不变。

**`GET /api/rooms/{id}/messages` 模式判定**：

| 查询参数 | 模式 `mode` | SQL 语义（返回始终按 `seq` 升序） | 默认 `limit` |
|---|---|---|---|
| 无参数 / `?limit=N` / `tail=true` | `tail` | `ORDER BY seq DESC LIMIT N+1`，取最新 `N` 条后反转为升序 | `30` |
| `before_seq=S`（`S>=1`） | `before` | `seq < S ORDER BY seq DESC LIMIT N+1`，取最近 `N` 条后反转为升序 | `30` |
| `after_seq=A`（`A>=0`） | `after` | `seq > A ORDER BY seq ASC LIMIT N+1`（旧正向语义） | `200` |
| `tail=false`（无游标） | `after` | 等价 `after_seq=0` 的旧首屏行为 | `200` |

**参数校验（冲突/越界返回 `422`）**：`after_seq` 与 `before_seq` 互斥；`tail=true` 与任一游标互斥；`limit` 取值 `1..500`；`before_seq >= 1`、`after_seq >= 0`。

**顶层加法字段**：
- `messages`：本页消息（`seq` 升序），`Message` 对象键集合不变；
- `mode`：`tail` / `before` / `after`；
- `has_more`：加载方向是否还有更多——`tail` / `before` 表示更早还有，`after` 表示更新还有（由 `LIMIT limit+1` 探针判定，不做 `COUNT(*)`）；
- `oldest_seq` / `latest_seq`：本页首/末条 `seq`，空页为 `null`；
- `room_latest_seq`：查询时该房权威最大 `seq`（`MAX(seq)` 走 `(room_id, seq)` 索引），空房为 `null`；
- `signals`：
  - `latest_ready_to_finish` / `latest_ready_to_parallel`：**当前 `stage`** 内对应 `kind` 的最新一条摘要 `{"msg_id", "seq", "sender", "stage"}` 或 `null`；用于待签消息滚出前端窗口时仍能自动填 `reply_to`，跨阶段旧消息绝不泄漏。

**示例**：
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

**衍生约束**：消息权威写入继续走 SQLite WAL 同步原子提交（不引入延迟写缓冲）；`context_cache` 仍按全量消息同步（增量/节流刷新为后续独立任务）。WS `message_created` / `room_updated` 事件格式零改动；前端按 `msg_id` 去重、按 `seq` 升序合并窗口与增量。

### 5.5 房间文件只读预览（v1.5 新增，聊天气泡 Markdown 增强配套）

**端点**：`GET /api/rooms/{room_id}/file`（只读，无写副作用；用于气泡内 `file:///...#Lx-Ly` 链接与 `refs` 胶囊的弹窗预览/行号定位）。

**鉴权与房间校验**：
- 仅接受 `Authorization: Bearer <token>`（复用 `Depends(get_role)`，**禁止 query token**；缺失/非法返回 `401`）。
- 任意合法角色 Token 可读；房间不存在返回 `404`。

**查询参数**：
| 参数 | 必填 | 说明 |
|---|---|---|
| `path` | 是 | 支持 `file:///...#L10-L20`（URL 解码并剥离 `#L...` 行号锚点）、Windows 绝对路径、或相对路径（**仅**相对当前房间 `rooms/<room_id>/workspace/` 解析）。空值/非法 scheme 返回 `400`。 |
| `mode` | 否 | `text`（默认）或 `raw`（仅本地光栅图片 `.png/.jpg/.jpeg/.webp/.gif`）；其他值返回 `400`。 |

**允许读根（所有房间）**：
1. `settings.rooms_dir / room_id / "workspace"`（当前房间工作区；所有房间）；
2. `settings.hub_dir`（Hub 源码只读；所有房间，仍封锁 `data/`、`rooms/`、`archive/`、`tasks/` 整棵子树）；
3. `project_root = hub_dir.parent` 项目根（所有非黑名单文件均可只读预览，`root_kind="project"`）；
4. 本机任意其他可读路径（任意文件夹/盘符，`root_kind="local"`）。

> 只读预览不再受房间 `permission_mode` 限制（`read_only` / `workspace_rw` / `full_rw` 行为一致）；但仍继续执行以下路径安全与敏感/运行时黑名单（预览限制不等于写入授权）。

**安全封锁（命中返回 `403`；目录请求返回 `400`）**：
- 路径穿越 `..`、UNC/设备路径（`\\server\...`、`\\?\...`）、根相对路径、空字节/控制字符、ADS 冒号流（`file.txt:stream`）、symlink / Windows junction（候选及所有祖先逐级检查）；
- Hub 根下 `data/`、`rooms/`、`archive/`、`tasks/` 整棵子树；其他房间的 `workspace`；项目根 `inbox/`、`backups/`；配置的 `data_dir` / `dsh_home` / `tasks_dir` / `archive_dir` / `tokens.local.json` / `coral_hub.db*`（任何房间/权限模式均封锁；`data/` 判断仅相对 `hub_dir` 根，不误封房间 `workspace/data/*.csv`）；
- 目录段黑名单（大小写不敏感）：`.env`、`.venv`、`node_modules`、`__pycache__`、`.git`、`.pytest_cache`、`.coral_cache`、`dsh_home`；
- 文件名黑名单（大小写不敏感）：`.env`、`.env.*`、`*.local.json`、`tokens.*`、`q1_bridge.*`、`*.db`、`*.db-wal`、`*.db-shm`、`*.sqlite*`、`*.key`、`*.pem`、`*.pfx`、`*.secret*`、`*diary*.md`（`glass-tokens.css` 不命中）。

**体积与内容校验**：
- `mode=text`：UTF-8 文本，禁止 NUL 字节（二进制/非 UTF-8 返回 `415`），上限 **512 KiB**（超限 `413`）。
- `mode=raw`：仅允许 `.png/.jpg/.jpeg/.webp/.gif` 且校验文件头魔数（不匹配/非光栅图/`.svg` 返回 `415`），上限 **8 MiB**（超限 `413`）；响应带 `X-Content-Type-Options: nosniff`、`Cache-Control: no-store`，`Content-Type` 按扩展名固定映射。

**成功响应 `mode=text`（`200 OK` JSON）**：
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
`root_kind` 为 `"workspace"`、`"hub"`、`"project"` 或 `"local"`（`project` = 项目根文件，`local` = 本机其他路径）；`language` 按后缀尽力给出（未知返回 `""`，前端兜底）；`sha256` 为原始文件字节哈希。`#L...` 行号锚点由前端据 `content` 定位高亮，不写入文件内容。

**错误码汇总**：`400` 参数非法/目录；`401` 未鉴权；`403` 越界/敏感/symlink/junction/UNC；`404` 房间或文件不存在；`413` 超大小；`415` 二进制/非 UTF-8/非光栅图或扩展名与内容不符。

---

## 6. Phase 3 扩展契约（v1.2：自由聊天室 + 显式删房）

### 6.1 自由聊天室状态机规则（`room_type = "chat"`）
1. **状态复用**：不新增 `WAITING_OWNER` 枚举值；用 `status == "RUNNING" & active_speaker == null & next_speaker == null & burst_remaining == 0`（并附只读派生 `waiting_for_owner: true`）表示「等主人下一句」。
2. **总轮数无上限**：`max_turns` 归一化为 `0`；永不触发 `PAUSED_LIMIT` 或 `COMPLETED`；`POST /api/rooms/{id}/extend` 对 `chat` 房返回 `409 Conflict`。`task_mode`（`discuss=600s` / `code=1200s`）继续控制单轮超时。
3. **主人消息是唯一开波器（防烧额度）**：
   - 仅依据结构化 `mentions` 与 `{"xiaoqi", "xiaoyu"}` 的交集决定本波目标（`chat` 下忽略/拒绝 `next_speaker` 覆盖字段）；
   - **只 `@` 一位 Agent**：`burst_remaining = 1`，`next_speaker = 被点名者`；**允许点名与 `last_agent_sender` 相同**；
   - **未 `@` 或同时 `@` 两位**：`burst_remaining = burst_limit`（`1..6`，默认 `2`），首位取与 `last_agent_sender` 不同的那位（无历史取 `starter`），波内严格交替，每次 Agent 回复（含 manual 侧）扣减 `burst_remaining -= 1`，归零后置 `next_speaker = null` 等待主人。
4. **防误结案**：`chat` 房内即使模型输出 `ready_to_finish` / `approved_done`，统一降级为 `chat` / `review` 落库，不触发双签结案。

### 6.2 显式删房与安全边界（`DELETE /api/rooms/{id}`）
1. **权限与错误码**：仅 `owner` 可删（非 owner `403`，未知房间 `404`）；存在在途派发且 `force=false` 返回 `409`；`force=true` 先置 `PAUSED_BY_OWNER`、标在途 dispatch 为 `aborted`、强杀进程树（**不触发 `finalize_room`**）再级联删库。
2. **级联与防复用**：单事务按 `approvals → reports → messages → dispatches → rooms` 删除；保留 `audit_events` 并追加 `room_deleted` 审计；新增持久化 `room_id_seq(prefix, next_n)` 确保删掉当天最后一个房间后编号绝不复用。
3. **归档默认保留**：`tasks\<room_id>_summary.md` 默认保留；仅 `delete_summary=true` 且路径严格 `resolve()` 精确匹配且非 symlink 时删除；文件删除失败不回滚 DB，仅在响应返回 `summary_deleted: false`。
4. **WebSocket 事件**：DB 删除提交**成功后**广播 `{"event": "room_deleted", "room_id": "..."}` 并注销该房连接。

---

## 7. Phase 3.3 扩展契约（v1.6：串并自动循环 + 协议门禁）

> 对应实现：`backend/hub.py`（`set_collab_mode` / `set_auto_parallel` / `get_protocol_gate` / `_parallel_ready_check` / `_parallel_approval_check` / `_open_auto_parallel_window_locked`）与 `xiaoqi_adapter/protocol.py`（`parse_structured_reply` / `normalize_parallel_spec`）。v1.6 为文档补录，不改变既有运行行为。

### 7.1 协作模式与串并自动循环

1. **前置开关**：`auto_parallel_enabled` 仅对 `room_type="task"` 生效（`chat` 房恒为 `false` 且 `POST /auto-parallel` 返回 `409`）。关闭时清空 `collab_state.pending_parallel`。
2. **`ready_to_parallel`（同步阶段申请）**：仅当 `auto_parallel_enabled=true`、`collab_mode="sync"`、且不在 Barrier Closer 联合验收轮（`awaiting_closer=false`）时有效；自动派发路径下条件不满足会自动降级为 `proposal`（写 `auto_parallel_blocked` 审计并在正文前附加 `[⚠️ 自动并行门禁拦截：...]`），manual 发帖路径则返回 `409` 拒绝。消息可携带 `parallel_spec`，归一化为 `{required_agents, integrator, barrier_id}`（缺省 `required_agents=["xiaoqi","xiaoyu"]`；`integrator` 取 `xiaoqi`（若在 required 中）或首位；`barrier_id` 须匹配 `^B-[A-Za-z0-9_-]{1,32}$`，缺省自动生成 `B-<window_seq 三位>`）。
3. **待审批状态**：有效 `ready_to_parallel` 落库后写入 `collab_state.pending_parallel`（公开视图含 `ready_msg_id/sender/seq/stage/required_agents/integrator/barrier_id`）；此后若主人发言或出现新的正式 Agent 消息，旧待审批自动作废。
4. **`approve_parallel`（对方批准）**：必须 `reply_to` 精确指向当前有效的 `ready_to_parallel` 的 `msg_id`，且禁止自批、跨 Stage、重复消费（`consumed_parallel_ready_ids` / 已存在同目标审批）；校验项另含：required 角色不得使用 `manual` 适配器、剩余轮次满足 `max_turns - turn_count >= len(required_agents) + 1`（至少预留 1 轮 Closer）、工作区 `ownership_manifest.json` 通过协议门禁。自动派发路径下任一检查失败会自动降级为 `review` 并写 `auto_parallel_blocked` 审计；manual 发帖路径直接返回 `409` 拒绝。
5. **自动开户**：`approve_parallel` 通过后在同一事务内：
   - 写入系统消息 `--- 双签通过，自动开启异步并行窗口 W-<n>｜Barrier <B-nnn>（integrator=...；required_agents=...）---`；
   - `collab_mode` 切至 `async_window`，为 `required_agents` 各创建一个并行 dispatch（同一 `window_id`），并广播 `message_created` / `collab_mode_changed` / `room_updated`；
   - 已消费的 `ready_msg_id` 记入 `consumed_parallel_ready_ids`（禁止重放）。
6. **Barrier 汇合与 Closer**：并行槽每完成一棒记录 `collab_state.arrived[agent]={seq,ts,turn_no}`；全部 `required_agents` 到达后，以最后到达者担任 Closer（`seq` 平局或缺失时回退 `integrator`），插入系统消息 `--- Barrier <id> 已汇合（后到者 <closer> 担任最后一棒进行联合验收）---`，`collab_mode` 自动回到 `sync`、`awaiting_closer=true`、`next_speaker=closer`；Closer 完成一轮联合验收后 `awaiting_closer` 清零，可继续下一轮 `ready_to_parallel`。
7. **窗口内限制**：`async_window` 期间 `ready_to_finish` / `approved_done` / `ready_to_parallel` / `approve_parallel` 均自动降级（`proposal` / `review`），严禁单方结案或嵌套开窗；manual 发帖路径在 `async_window` 返回 `409`。
8. **手动控制**：`owner` 可随时调用 `POST /api/rooms/{id}/collab-mode` 显式进入/退出 `async_window`（进入条件与自动开窗一致：非 `DRAFT`/`COMPLETED`、无在途同步派发、required 非 manual、剩余轮次足够；退出会中止在途并行 dispatch 并回到 `sync`）；`auto_dispatch=false` 时进入 `async_window` 但暂停等待主人启动。

### 7.2 协议门禁（`GET /api/rooms/{id}/protocol-gate`）

- 只读校验 `rooms/<room_id>/workspace` 的 v0.2 协议文件（`00_plan.md`、`ownership_manifest.json`、`handoffs/`、`board/` 等；未检测到协议文件时返回 `ok=true, has_protocol_files=false` 的兼容结果，绝不写盘）。
- 返回字段：`{"ok": bool, "has_protocol_files": bool, "error_codes": string[], "errors": string[], "stale_hids": string[], "checked_files": int, "checked_at": string}`；房间不存在返回 `404`。
- 与双签联动：`ready_to_finish` 会只读刷新 `collab_state.last_gate_result`（观测不阻断）；`approved_done` 在 sync 模式 task 房会执行 `check_closing_stale_gate`：自动派发路径若命中 STALE/SCHEMA 等错误则自动降级为 `review` 并以 `[⚠️ 协议门禁拦截：...]` 前缀标注（要求发起方刷新 `ref_hashes` 后重新 `ready_to_finish`）；manual 发帖路径则直接返回 `409` 拒绝。

### 7.3 新增 WebSocket 事件

- `collab_mode_changed`：`{"event":"collab_mode_changed","room_id":"...","collab_mode":"sync|async_window","window_id":string|null,"barrier_id":string|null,"closer":string|null,"cancelled_dispatches":int,"room":Room}`（切换模式、手动开窗、自动开窗后广播；已并入 §4 事件清单）。
- `room_deleted`：`{"event":"room_deleted","room_id":"..."}`（DB 删除提交成功后广播）。

### 7.4 路由完整性核对（v1.11：34 HTTP + 1 WebSocket = 35）

本契约覆盖 `backend/main.py` 当前全部 35 条路由：§3 共 28 条 HTTP（含 `/collab-mode`、`/auto-parallel`、`/protocol-gate`、v1.8 `/config/paths` GET/PUT、v1.9 `/dialogs/pick-paths`、v1.10 `/agent-models` GET/PUT 与 v1.11 `/title` PUT），§5.1 共 2 条 Q1 桥接 HTTP，§5.3 共 4 条审批/写范围 HTTP，§4 共 1 条 WebSocket。

---

## 8. 设置 · 存储位置配置（v1.8，仅 `owner`）

> 对应实现：`backend/config.py`（`env_sources` 来源追踪）与 `backend/storage_config.py`（纯解析预览 + 路径校验 + 定向原子回写）。v1.8 为 v0.3 设置中心配套接口，旧端点与 `/api/health.paths` 不变。

### 8.1 存储字段白名单（6 项，仅 `owner` 可写）

| 字段 (`field`) | 环境变量 (`env_key`) | 默认值 |
|---|---|---|
| `data_dir` | `CORAL_HUB_DATA_DIR` | `<hub_root>/data`（DB / tokens / q1_bridge / context_cache / dsh_home 所在根） |
| `tasks_dir` | `CORAL_HUB_TASKS_DIR` | `<project_root>/tasks` |
| `rooms_dir` | `CORAL_HUB_ROOMS_DIR` | `<project_root>/rooms` |
| `archive_dir` | `CORAL_HUB_ARCHIVE_DIR` | `<project_root>/archive`（`/api/health.paths.archive_root` 为其下 `deleted_workspaces`） |
| `dsh_home` | `CORAL_DSH_HOME` | `<data_dir>/dsh_home` |
| `context_cache_dir` | `CORAL_CONTEXT_CACHE_DIR` | `<data_dir>/context_cache` |

- `CORAL_HUB_DIR` 固定不可改；`DEEPSEEK_API_KEY`、`CORAL_DSH_COMMAND` 等其他配置不在白名单，绝不触碰/回显。
- `source` 语义：`env`（进程环境变量，`locked_by_env=true`，不可通过配置修改）/ `config_file`（`source_detail` 为命中的本地配置文件绝对路径）/ `default`（默认推导）。
- 每项字段：`field`、`env_key`、`value`（按当前磁盘配置重放后的生效绝对路径）、`default_value`（该键缺省时的默认推导绝对路径）、`source`、`source_detail`、`locked_by_env`、`pending_restart`（`value` 与当前运行值不同，重启后生效）、`exists`（目标路径当前是否存在）。

### 8.2 `GET /api/config/paths`

- 权限：仅 `owner`（缺/错 Token `401`，非 owner `403`）。
- 响应：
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
- `config_file` 为写入目标（按优先级取已存在候选：`hub/.env` 文件 → `hub/.env/config.txt` → `hub/backend/.env`；都不存在时指向 `hub/.env/config.txt`）；`config_files` 为当前存在的加载候选；`warnings` 含待重启 / 运行中房间提示。
- 只读预览不调用 `Settings.from_env()`、不污染 `os.environ`、不泄露任何密钥或配置全文。

### 8.3 `PUT /api/config/paths`

- 权限：仅 `owner`；请求体拒绝未知字段：
```json
{"set": {"data_dir": "D:\\CoralData"}, "reset": ["context_cache_dir"], "confirm": true}
```
- 语义与错误码：
  - `set` 仅白名单字段绝对路径；`reset` 移除该字段对应键回到默认/下层配置；同一字段不可同时在 `set`/`reset`（`422`）；未知字段/非法类型 `422`；
  - `locked_by_env` 字段出现于 `set`/`reset` → `409`；
  - 无实际变化（`set` 值与生效值相同且待 `reset` 键不存在）→ `200` 无操作，`saved_fields=[]`、`reset_fields=[]`、不要求 `confirm`、不写文件；
  - 有实际变更且 `confirm != true` → `409 CONFIRM_REQUIRED`；
  - 路径校验不通过 → `422`：必须绝对路径；拒绝空值/控制字符/NUL/UNC/设备路径/盘符根/Windows 系统目录/已存在文件/symlink-junction/Hub 源码根等；不自动创建目录、不自动迁移。
- 成功响应：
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
- 生效策略：仅定向写本地配置文件（只改白名单键对应行/值行；注释、BOM、CRLF/LF、`KEY：` 换行格式、`CORAL_DSH_COMMAND` JSON 行等其余内容字节级保留；同目录临时文件 → `fsync` → 解析复核 → `os.replace` 原子替换；`reset` 从所有候选文件移除该键）；**绝不热切换**运行中 `Settings` / SQLite WAL；`migrated` 恒 `false`；`running_rooms > 0` 时允许保存但返回警告（前端需二次确认）；重启 `start_hub.ps1` 后生效；接口响应/日志零密钥。

---

## 9. 消息编辑框本地路径选择（v1.9，仅 `owner`）

> 对应实现：`backend/native_picker.py`（独立短命子进程调用 `tkinter.filedialog`）与 `backend/main.py` 的 `POST /api/dialogs/pick-paths`。供前端消息编辑框 `+` 抽屉「引用文件 / 引用文件夹」调用，只返回本地绝对路径，不读取文件内容。

### 9.1 端点与鉴权

- `POST /api/dialogs/pick-paths`，仅 `owner`（缺/错 Token `401`，非 owner `403`）。
- 请求体（拒绝未知字段，`422`）：
```json
{"mode": "files", "initial_dir": "D:\\CoralChatHub\\rooms\\R-20261228-01\\workspace"}
```
  - `mode`：`"files"`（文件多选）或 `"folder"`（文件夹单选）；
  - `initial_dir`：可选，`null` 或已存在的本地目录绝对路径；相对路径、UNC/设备路径、控制字符/NUL、超长、缺失或非目录均 `422`；空字符串/纯空白视为省略。
- 成功响应（取消也返回 `200`）：
```json
{"ok": true, "cancelled": false, "paths": ["D:\\CoralChatHub\\README.md", "D:\\CoralChatHub\\CHANGELOG.md"]}
```
  - `paths` 为 `Path.resolve()` 规范化后的绝对路径（去重、保持顺序）；`files` 模式均为已存在文件，`folder` 模式为单个已存在目录；取消时 `cancelled=true, paths=[]`。

### 9.2 错误码

- `409 PICKER_BUSY`：已有另一个选择对话框打开（同一进程同时仅允许一个，非阻塞锁）；
- `503 PICKER_UNAVAILABLE`：tkinter/子进程不可用、子进程非零退出或返回无效数据/失效路径；
- `504 PICKER_TIMEOUT`：对话框超过 `180s` 未响应，自动强杀子进程树；
- `422`：`mode` 非法、未知字段、`initial_dir` 非法。

### 9.3 实现与安全要点

- 子进程使用当前 venv 的 `sys.executable -c` 运行纯 ASCII 脚本（venv 自带 `tkinter 8.6`，零新依赖），**绝不在 uvicorn 线程中直接调用 `Tk()`**；
- Windows 使用 `CREATE_NO_WINDOW` 防止控制台闪窗；`root.withdraw()` + `-topmost` 保证对话框置顶；
- 父子进程通过 stdin/stdout 传输 JSON，两个方向均使用 `ensure_ascii=True` 纯 ASCII 编码，中文路径/标题不依赖 Windows 控制台代码页；
- 超时使用 `process_utils.kill_process_tree` 清理子进程树；请求结束/异常时释放并发锁；
- 端点不读取文件内容、不写磁盘；返回路径仅用于 `refs` 引用；pytest 全部 mock 子进程边界，绝不弹真实 GUI。

---

## 10. 房间级动态模型与思考强度（v1.10）

> 对应实现：`backend/main.py`、`backend/hub.py`、`backend/database.py`（`room_agent_models` 表）与各 Adapter 的 `describe_model_capabilities()`；前端由 `AgentModelDrawer.jsx` 动态渲染。v1.10 为纯加法扩展，旧端点与消息结构不变。

### 10.1 查询房间模型能力（任意合法 Token）

`GET /api/rooms/{room_id}/agent-models`

- 鉴权：任意合法角色 Token（`owner` / `xiaoqi` / `xiaoyu` 均可只读）；房间不存在返回 `404`。
- 返回：

```json
{
  "room_id": "R-...",
  "agents": [
    {
      "agent_id": "xiaoyu",
      "display_name": "小雨",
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

- 字段语义：`source` 为 `default`（运行时默认/房间类型默认）或 `room`（本房覆盖持久化）；`apply_scope` 为 `next_turn` / `new_session_only` / `restart`；`editable = !locked && can_switch_model/can_switch_effort` 对应可写性；`locked` 为 `true` 时附带 `lock_reason`。
- 能力差异：
  - `antigravity_q1`（小七 / Q1）：当前会话不可切换，`locked=true`、`editable=false`、`apply_scope="new_session_only"`、`available_models=[]`、`available_efforts=[]`，`lock_reason` 说明仅新开会话可指定模型/强度。
  - `headless`（小雨 / DSH）：`can_switch_model=true`、`can_switch_effort=true`、`apply_scope="next_turn"`、`available_efforts=["off","low","high","max"]`；`available_models` 来自 `CORAL_DSH_AVAILABLE_MODELS`（默认 `["deepseek-flash"]`）；默认强度按房间类型：`chat=low`、`task/discuss=high`、`task/code=max`。
  - `manual` / `mock` 等不支持切换的适配器返回锁定态与原因。

### 10.2 更新模型/思考强度（仅 `owner`）

`PUT /api/rooms/{room_id}/agent-models/{agent_id}`

- 鉴权：仅 `owner`（缺/错 Token 401、非 owner 403）；未知 `agent_id` 返回 `404`。
- 请求体（`extra="forbid"`，至少提供一项）：

```json
{"model": "deepseek-flash", "reasoning_effort": "high"}
```

- 校验与错误码：
  - `422`：空请求体、未知字段、字段类型/长度非法、`model` 不在 `available_models`、`reasoning_effort` 不在 `available_efforts`（含 `medium` 等不在 `off/low/high/max` 的值）；
  - `409`：目标 Agent 锁定（如 Q1 `new_session_only`）或适配器拒绝切换；
  - `404`：房间或 Agent 不存在。
- 成功返回与 `GET` 相同结构（`{"room_id", "agents"}`），目标条目 `source="room"`；配置写入 `room_agent_models` 表并在重启后保留，删房级联清理。
- 副作用：写 `agent_model_updated` 审计（含 `agent_id` / `old_model` / `old_reasoning_effort` / `model` / `reasoning_effort` / `source` / `updated_at`）；广播 WS `agent_models_updated`（结构见 §4）。

### 10.3 派发生效与审计观测

- 修改后**不打断在途派发**，下一次派发生效：`DispatchContext` 携带 `model` 与 `reasoning_effort`；锁定 Agent 的配置请求在写入前被拒绝。
- DSH `--patch` overlays：后端在 `<dsh_home>/overlays/` 下按 `(provider, model, reasoning_effort)` 预生成完整 YAML，并以 `<dsh_home>/profiles/headless/cordis.patch.yml` 的 SHA-256 作为基线；基线变化时自动重建并清理旧 overlay，子进程命令行传 `--profile headless --patch <overlay> --json`。
- `billion-context` 状态隔离：为 DSH 子进程设置 `BILI_SESSIONS_DIR=<DSH_HOME>/billion_context_sessions`，避免与桌面版 DSH 共用插件 SQLite 状态。
- Token 用量：解析 DSH NDJSON `status/step_end` 的 `usage`（多次相加）及 `tool_call` 事件，在 `dispatch_completed` 审计中记录 `configured_model`、`reasoning_effort` 与 `token_usage`（`inputTokens` / `outputTokens` / `totalTokens` / `cacheReadTokens` / `cacheWriteTokens` / `reasoningTokens` / `steps` / `tool_calls`）；响应与日志不输出密钥。
- 实现边界：模型/强度仅接受能力白名单值；overlay 仅由后端根据固定 profile 基线与白名单参数生成，不接受客户端提供的任意路径或任意配置内容；pytest 全程使用假子进程，不调用真实模型。

---

## 11. 房间重命名（v1.11，仅 `owner`）

`PUT /api/rooms/{room_id}/title`

- 鉴权：仅 `owner`（缺/错 Token 401、非 owner 403）。
- 请求体（`extra="forbid"`）：

```json
{"title": "新房间名"}
```

- 校验与错误码：
  - `422`：缺 `title`、`title` 非字符串（含 `null`）、未知字段、trim 后为空或 trim 后长度超过 200 字符；
  - `404`：房间不存在；
  - `409`：房间正在删除流程中。
- 成功返回 `{"room": Room}`，`title` 为 trim 后结果；若 trim 后标题与原值一致，则幂等 no-op：不增加 `version`、不写审计、不广播 WS。
- 实际变更时：`version+1` 并更新 `updated_at`，写 `room_title_updated` 审计（`{"from": "<旧标题>", "to": "<新标题>"}`），广播既有 WS `room_updated`（`{"event": "room_updated", "room": Room}`）。
- 仅修改 `title`（以及变更时的 `version`/`updated_at`）与审计；不修改 `room_type` / `status` / 权限 / `workspace` / 消息 / 报告 / 摘要文件，也不触发任何派发。
