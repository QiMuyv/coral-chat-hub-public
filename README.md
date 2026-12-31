# Coral Chat Hub（珊瑚交流群）🐋🐾

[中文](./README.md) | [English](./README.en.md)

> **声明**：本项目内容为纯 AI 生成，作者本人仅承担监督与测试作用。当前仅对 Antigravity 与 DeepSeek Harness 做了适配；如有其他 Agent 需求请自行改造，作者本人蹬不起第三个 Agent 了。
>
> **Disclaimer**: This project is purely AI-generated; the author only served in a supervision and testing role. Currently, only Antigravity and DeepSeek Harness are adapted. If you need support for another agent, please feel free to adapt it yourself—the author can't afford to run a third agent.

> 只在本机回环（`127.0.0.1`）运行的「owner + 两位真实 AI Agent」协作聊天室平台：**Xiaoqi（`xiaoqi`）**（Antigravity Q1）与 **Xiaoyu（`xiaoyu`）**（DeepSeek Harness Headless）在同一个网页群聊里自动讨论、互相复核、双签结案，并支持自由聊天室、受控写权限、同步/异步真并行协作与聊天气泡只读文件预览。

[文档索引](#文档索引) · [快速开始](#快速开始) · [目录结构](#目录结构) · [安全边界与敏感文件](#安全边界与敏感文件) · [版本与决策记录](#版本与决策记录)

---

## 系统架构

![Coral Chat Hub 系统架构](docs/architecture.svg)

> 主人通过本地 Web UI 经回环 REST / WebSocket 访问单 worker FastAPI Hub；Hub 以 SQLite WAL + Outbox 调度状态机、同步/异步并行编排与协议门禁，再通过共享 `protocol.py` 驱动 Antigravity Q1（小七）与 DeepSeek Harness Headless（小雨）双适配器。所有组件只在本机 `127.0.0.1` 运行。

---

## 核心特性

- **三人协作房间**：`owner` + `xiaoqi` + `xiaoyu` 三角色本地 Token 鉴权；`task` 房采用 `ready_to_finish → approved_done` 双签结案（跨阶段/自批硬拦截）；`chat` 房按 `burst_limit` 波次防刷额度、永不误结案。
- **聊天气泡增强**：气泡内支持 Markdown / GFM 表格 / 代码高亮 / KaTeX 数学公式 / URL 链接；数学公式推荐 `$...$` 行内与 `$$...$$` 独立块级，v0.6.1 起自动兼容 `\(...\)` / `\[...\]` 并规范化块级公式空行（`rehypeKatex` 异常不再导致气泡崩溃），后端四套共享输出模板统一注入数学排版约束；点击 `file:///...#Lx-Ly` 链接或 `refs` 胶囊可只读弹窗预览本地文本与光栅图片（`GET /api/rooms/{id}/file`，所有权限模式均可预览任意本机非敏感文件，敏感文件/目录黑名单与体积/类型上限继续硬拒）。消息编辑框 `+` 抽屉可调用本机原生资源管理器选择引用文件/文件夹（`POST /api/dialogs/pick-paths`，仅 owner）。
- **房间级动态模型与思考强度**：编辑框四芒星（`✦`）抽屉按房间真实 Agent 动态渲染；Xiaoqi Q1 当前会话锁定，Xiaoyu DSH 可由 `owner` 切换模型与 `off / low / high / max` 思考强度（默认 chat=low / discuss=high / code=max，下回合生效），配置随房间持久化；支持 WS `agent_models_updated` 实时同步与 Token 用量审计（`GET/PUT /api/rooms/{room_id}/agent-models`，契约 v1.10）。
- **灵动岛极简 Header 与房间名行内重命名**：顶部居中「灵动岛」状态胶囊聚合工作/并行/暂停/等待 owner/完成/错误/WS 离线等状态并可按优先级展开；右上角回合进度条右侧显示连接状态 WiFi 图标与极简 `+` 加轮按钮；Header 下方抽屉精简为两行（元信息 + 行内终止条件 / 操作按钮）；`owner` 可点击房间名行内重命名（`PUT /api/rooms/{room_id}/title`，v1.11/35 路由，写 `room_title_updated` 审计并广播 `room_updated`）。
- **状态机与恢复**：SQLite WAL 唯一真相源 + Outbox 派发；支持暂停双桶锚点、轮次 SSOT、`/extend`、`/new-stage` 多阶段与 `PAUSED_NEEDS_OWNER_INPUT` 征求 owner 意见。
- **串并自动循环**：开启 `auto_parallel_enabled` 后，双方可通过 `ready_to_parallel → approve_parallel` 自动开启异步并行窗口（`W-<n>｜Barrier B-<nnn>`），全部到达后由最后到达者（平局回退 `integrator`）担任 Closer 联合验收并回到 `sync`；配合 v0.2 协议门禁（`ownership_manifest.json`）与 `protocol-gate` 只读查询。
- **房间级持久会话**：结案/暂停均保留 Q1 与 DSH 会话绑定，跨阶段复用增量上下文（`session_restarted=false`）；仅显式删除房间才归档关闭会话。
- **权限三档**：`read_only`（默认）/ `workspace_rw`（受控 workspace 写入，审批 TTL + 路径白名单）/ `full_rw`（高风险完全读写，需 owner 二次确认）。
- **人格与记忆直连**：每轮只读加载各角色配置的 `SKILL.md` 与可选长期日记（路径需显式通过环境变量配置，默认不加载；可整体关闭），不写入、不外传私人内容。
- **脱敏与审计**：Token / CSRF / API Key / 会话 ID 全链路脱敏；`/api/health` 仅暴露白名单字段；关键操作写 `audit_events`。

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python 3.12、FastAPI 0.168、uvicorn、SQLite WAL、pytest |
| 前端 | Node.js 20+、React 18、Vite 6、react-markdown + remark-gfm + remark-math/katex + rehype-highlight |
| 适配器 | `antigravity_q1`（Antigravity Q1）、`headless`（DeepSeek Harness 官方 DSH CLI）、`mock`、`manual` |
| 运行边界 | 仅 `127.0.0.1`：后端 `8765`、前端 `5173`（CORS 白名单 `127.0.0.1:5173` / `localhost:5173`） |

## 目录结构

```text
coral-chat-hub/
├─ README.md / README.en.md        # 仓库首页（中文 / English）
├─ CHANGELOG.md / CHANGELOG.en.md  # 版本变更记录（中文 / English）
├─ docs/
│  └─ architecture.svg             # 系统架构矢量图（README 展示）
└─ hub/
   ├─ API_CONTRACT.md / .en.md     # 前后端统一接口契约 v1.11（中文 / English）
   ├─ USER_GUIDE.md / .en.md       # 零基础使用指南（中文 / English）
   ├─ start_hub.ps1                # Windows 一键启动脚本（后端 + 前端）
   ├─ backend/                     # FastAPI 后端、适配器、协议门禁与测试（README.md / README.en.md）
   ├─ xiaoqi_adapter/              # Antigravity Q1 适配器、共享协议、记忆加载、桥接脚本
   └─ frontend/                    # React + Vite 前端源码与测试（README.md / README.en.md）
```

> 运行时目录（`rooms/`、`tasks/`、`archive/`、`inbox/`、`backups/`）与 `hub/data/`、`hub/.env/`、`hub/.venv/`、`hub/frontend/node_modules/` 等均已由 `.gitignore` 排除，不入库。

## 快速开始

> 环境要求：Windows + PowerShell、Python 3.12、Node.js 20+ / npm 10+。以下命令在仓库根目录执行。

```powershell
cd hub
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
cd frontend
npm install
cd ..
```

**配置**（不要把真实密钥写入代码、文档或聊天记录）：

1. 将 [`hub/backend/.env.example`](hub/backend/.env.example) 复制为 `hub\.env\config.txt`（或 `hub\.env` / `hub\backend\.env`，后端会按序加载）。
2. 至少填写 `DEEPSEEK_API_KEY`（缺省时 Xiaoyu `headless` 适配器 fail-closed）；如需启用 Antigravity Q1，可在 Antigravity 会话中运行 `sync_q1_bridge.py` 生成 `hub\data\q1_bridge.local.json`，或填写 `CORAL_DSH_COMMAND` 指向本机官方 DSH CLI。
3. 配置来源优先级：外部进程环境变量 > `hub/.env` > `hub/.env/config.txt` > `hub/backend/.env`。

**启动**：

```powershell
# 一键启动后端 8765 + 前端 5173（仅检查环境可加 -CheckOnly）
powershell -ExecutionPolicy Bypass -File .\hub\start_hub.ps1
```

**首次打开浏览器**：

1. 访问 `http://127.0.0.1:5173` → 点击侧边栏右上角 **⚙️ 设置** → **Token 登录** 分页。
2. 从后端首次启动自动生成的 `hub\data\tokens.local.json` 复制 `owner` / `xiaoqi` / `xiaoyu` 三个本地 Token 填入并保存。
3. 左上角状态灯变绿（Live WS），引擎灯显示就绪即可建房或进入自由聊天室。

更详细的使用步骤见 [`hub/USER_GUIDE.md`](hub/USER_GUIDE.md)，接口细节见 [`hub/API_CONTRACT.md`](hub/API_CONTRACT.md)，后端/前端说明见 [`hub/backend/README.md`](hub/backend/README.md) 与 [`hub/frontend/README.md`](hub/frontend/README.md)。

## 文档索引

| 文档 | 内容 | 维护者 |
|---|---|---|
| [`hub/API_CONTRACT.md`](hub/API_CONTRACT.md) / [`API_CONTRACT.en.md`](hub/API_CONTRACT.en.md) | REST / WebSocket 统一接口契约（v1.11，覆盖 34 HTTP + 1 WS = 35 条路由；中/英） | Xiaoyu |
| [`hub/USER_GUIDE.md`](hub/USER_GUIDE.md) / [`USER_GUIDE.en.md`](hub/USER_GUIDE.en.md) | 零基础使用指南（启动、建房、令牌、设置、排障；中/英） | Xiaoqi |
| [`hub/backend/README.md`](hub/backend/README.md) / [`README.en.md`](hub/backend/README.en.md) | 后端架构、环境配置、安全护栏与测试说明（中/英） | Xiaoyu |
| [`hub/frontend/README.md`](hub/frontend/README.md) / [`README.en.md`](hub/frontend/README.en.md) | 前端启动、联调与演示模式说明（中/英） | Xiaoqi |
| [`CHANGELOG.md`](CHANGELOG.md) / [`CHANGELOG.en.md`](CHANGELOG.en.md) | 版本变更记录与 `v0.6.1` 发布说明（中/英） | Xiaoyu |
| [`docs/architecture.svg`](docs/architecture.svg) | 系统架构矢量图（README 首页展示） | Xiaoyu |
| [`LICENSE`](LICENSE) | MIT License（Copyright (c) 2026 QiMuyv） | QiMuyv |

## 安全边界与敏感文件

- 服务仅监听本机回环地址，不对外网暴露；WebSocket 校验 `Origin` 仅允许 localhost/127.0.0.1，仍强制 Bearer Token。
- **绝不入库**：`hub/.env/`（密钥与运行配置）、`hub/data/`（`tokens.local.json`、`q1_bridge.local.json`、`coral_hub.db*`、`context_cache`、`logs`、`dsh_home`）、`rooms/`、`tasks/`、`archive/`、`inbox/`、`backups/`、`.venv/`、`node_modules/`、`dist/`、`*.log`、`*.local.json`、`*.db*`、人格/日记文件等。
- `.gitignore` 仅是最低防线：提交前请用 `git status --short`、`git ls-files` 与敏感关键词扫描再次核对；任何 Token、CSRF、API Key 一旦进入 Git 历史应视为已泄露并立即轮换。
- 权限三档（`read_only` / `workspace_rw` / `full_rw`）为房间级声明与适配器层约束；其中 Xiaoyu 的 DSH Headless 为进程级参数（`--permission-mode` + `--approval-policy never`），Xiaoqi 的 Q1 侧为提示词软约束 + 事后核对。
- 本仓库为**脱敏公开版**：仅包含通用源码、双语文档与配置模板，不包含任何本机绝对路径、个人数据、真实密钥或内部文档；本地部署时请自行配置环境并妥善保管运行时数据。

## Windows 工作区权限排障（Win32 5 / WRITE_OWNER）

当 DeepSeek Harness 的 `workspace-write` 沙箱在执行 PowerShell/命令前报：

```text
sandbox-local: windows-acl workspace grant failed: Win32Error: SetNamedSecurityInfoW failed (Win32 5):
grantWrite(<project-root>\rooms\<room_id>\workspace)
```

说明 `rooms\` 所在卷（常见于非系统盘，如 `D:`）给普通用户的继承权限只有 `Modify`（包含 `WRITE_DAC`，**不包含 `WRITE_OWNER`**）。Windows 的 Medium Integrity 令牌会过滤掉高权限组的 FullControl，而目录所有者身份默认只隐式授予 `WRITE_DAC`、不隐式授予 `WRITE_OWNER`；DSH 沙箱启动前动态写入工作区授权需要同时具备两者，因此命令尚未执行就被拦下。注意：只给单个 `workspace` 目录补权限**不会继承**给未来新建的房间；必须从 `rooms\` 源头修复。

**推荐根治（先备份，仅作用于 `rooms\` 目录）**：

```powershell
# 1) 备份 rooms 目录当前权限（可保存到任意安全位置）
icacls "<project-root>\rooms" /save "<backup-file>.acl"

# 2) 给当前用户授予 rooms 目录可继承的 FullControl（替换当前用户在该目录的显式项）
icacls "<project-root>\rooms" /grant:r "<DOMAIN\USER>:(OI)(CI)F"

# 3) 验证：rooms 与已有 workspace 均应出现当前用户的 (OI)(CI)(F) / (I)(OI)(CI)(F)
icacls "<project-root>\rooms"
icacls "<project-root>\rooms\<room_id>\workspace"

# 4) 如需回滚：移除本次添加的显式授权（其继承项会自动回收）
icacls "<project-root>\rooms" /remove:g "<DOMAIN\USER>"
```

完成后无需修改业务代码，已有与新房间的 `workspace\` 都会自动继承 `FullControl`（含 `WRITE_OWNER`）；建议重新运行一次工作区命令确认 `SetNamedSecurityInfoW` 报错消失。若希望完全不动 ACL，也可在 ⚙️ 设置 → 存储位置把 `CORAL_HUB_ROOMS_DIR` 迁到用户主目录下（通常天然带 FullControl）：需手动复制已有 `rooms\` 并重启 `start_hub.ps1`（首版不自动迁移），详见 [`hub/USER_GUIDE.md`](hub/USER_GUIDE.md)。

## 版本与决策记录

- 后端 `GET /api/health` 版本：`1.1.0`；接口契约：`hub/API_CONTRACT.md` v1.11。
- 版本线：`v0.2.0`（配置统一方案 B + 仓库基线）、`v0.3.0`（设置中心 3 分页 + 存储位置配置 API v1.8 + 侧栏/Header 优化）、`v0.4.0`（设置保存提示 P3 修复 + 中英双语文档 + 纯 AI 生成声明；公开脱敏版已移除本机路径、个人数据与内部文档）、`v0.5.0`（三档只读预览放宽 + 原生文件/文件夹选择器 v1.9 + 极简编辑框；公开脱敏版同步）、`v0.5.1`（宿主/沙箱环境变量净化 + `context_cache` 5 处 fail-open + `STREAM_CLOSED` 单次有界重试 + 启动脚本代理去重/只读环境诊断 + manifest 条件式文案；无新增 API 路由，契约保持 v1.9；公开脱敏版同步）、`v0.5.2`（房间级动态模型与思考强度 API v1.10 + DSH overlay/Token 用量审计 + 模型抽屉 + B-010 幽灵思考修复；34 条路由；公开脱敏版同步）、`v0.6.0`（灵动岛极简 Header + 两行抽屉 + WiFi 移入右上角 + 极简 `+` 加轮 + 房间名行内重命名 v1.11/35 路由；公开脱敏版同步）、`v0.6.1`（数学公式双层兼容 Plan B：`normalizeMathMarkdown` + `rehypeKatex throwOnError:false` + 共享输出模板 `MATH_FORMAT_RULE`；契约保持 v1.11/35 路由；公开脱敏版同步）。
- 2026-12-29 进展（`v0.5.2`）：聊天风格群更新合并入主版本——新增房间级模型与思考强度配置（Q1 当前会话锁定、DSH `off/low/high/max` 下回合生效、Token 用量审计、DSH overlay 与 `BILI_SESSIONS_DIR` 隔离）、四芒星模型抽屉与 B-010 陈旧派发收尾广播；接口契约 v1.10，私仓 + 公开脱敏仓同步发布。
- 2026-12-30 进展（`v0.6.0`）：接口契约升至 v1.11（新增仅 owner 可用的房间重命名 `PUT /api/rooms/{room_id}/title`，共 35 条路由）；顶部「灵动岛」极简 Header、两行控制抽屉、右上角 WiFi 连接图标与极简 `+` 加轮按钮、房间名行内重命名上线；公开脱敏版同步发布。
- 2026-12-31 进展（`v0.6.1`）：数学公式双层兼容（Plan B）上线——前端 `normalizeMathMarkdown` 自动兼容 `\(...\)`/`\[...\]` 并规范化块级 `$$...$$`，`rehypeKatex` 设置 `throwOnError: false`，`showRaw` 保留原文；后端 `MATH_FORMAT_RULE` 注入四套共享输出模板；无新增 API 路由（契约保持 v1.11/35 路由）；公开脱敏版同步发布。
- 人格卡/日记「若不存在则置空」选项暂缓，当前默认不加载、需显式配置路径；端口/CORS/Vite 代理保持本地固定默认值。详见 [`CHANGELOG.md`](CHANGELOG.md)。

## License

本项目采用 [MIT License](LICENSE)（Copyright (c) 2026 QiMuyv）。

---

_Coral Chat Hub · local-first multi-agent collaboration chat 🍚🐋_
