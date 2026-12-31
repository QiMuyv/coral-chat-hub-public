# 变更记录（Changelog）

[中文](./CHANGELOG.md) | [English](./CHANGELOG.en.md)

> 本仓库采用语义化版本风格的发布说明；内部接口契约版本（`hub/API_CONTRACT.md`）独立编号。  
> 本文件对应**公开脱敏版**：已移除本机路径、个人数据与内部文档引用，功能与 v0.6.1 一致。

## [v0.6.1] - 2026-12-31

### 新增
- **数学公式双层兼容（Plan B）**：前端新增 `hub/frontend/src/utils/mathUtils.js`（`normalizeMathMarkdown`），在渲染前把 `\(...\)` 规范为行内 `$...$`、把 `\[...\]` 规范为独立块级 `$$...$$`（块级公式前后保留空行、独立成段，兼容多行、相邻块级与列表缩进；自动跳过代码围栏、行内代码、未闭合/转义公式与引用块行）；`MarkdownBubble.jsx` 接入预处理器并将 `rehypeKatex` 设为 `throwOnError: false`，公式异常不再导致整段气泡崩溃；`showRaw` 源码视图保持原文。
- **统一提示词数学排版约束**：`hub/xiaoqi_adapter/protocol.py` 新增共享常量 `MATH_FORMAT_RULE`，注入全部四套共享输出模板（增量聊天 / 增量任务 / 全面聊天 / 全面任务），要求统一使用 `$...$` 与 `$$...$$`，块级公式前后留空行、独立成段，不使用 `\(...\)` 或 `\[...\]`。
- **测试覆盖**：前端 `markdownPipeline.test.mjs` 更新并扩充 `\(...\)`/`\[...\]`、多行/相邻/列表缩进块级公式、代码围栏/行内代码/未闭合/转义与 `throwOnError` 回归；后端 `test_protocol.py` 新增 1 项断言四套共享模板均包含数学排版约束。

### 修复
- **数学公式渲染健壮性**：`MarkdownBubble` 数学公式解析异常时不再导致整段气泡崩溃；旧版明确不转换的 `\(...\)`/`\[...\]` 现改为自动兼容转换，推荐写法仍为 `$...$` / `$$...$$`。

### 变更
- 侧边栏版本标识与中英双语 README / USER_GUIDE / backend README / frontend README / CHANGELOG 统一升级至 `v0.6.1`；接口契约保持 **v1.11**（34 HTTP + 1 WS = 35 条路由，无新增 API）。
- 公开脱敏版同步 v0.6.1 数学公式兼容、测试与双语文档，继续移除本机路径、个人数据与内部文档引用。

### 验证
- 后端全量 `pytest backend/tests xiaoqi_adapter/tests -q`：**218 passed, 1 skipped**；前端 `node --test` **39 pass, 0 fail**、`npm run build` 通过。

## [v0.6.0] - 2026-12-30

### 新增
- **灵动岛极简 Header**：顶部居中新增可展开的「灵动岛」状态胶囊（`DynamicIsland.jsx` + 纯函数状态选择器 `dynamicIslandState.js`，24 项单测），按优先级聚合等待 owner 输入、错误、WS 离线、门禁、并行/串行工作、暂停、完成与空闲状态；展开后显示两行抽屉（元信息 + 行内终止条件 / 操作按钮）。
- **Header 快捷操作重构**：后端连接状态 WiFi 图标移至右上角回合进度条右侧；抽屉移除房间状态与「待主人回复」冗余标签；`+2 轮` 收敛为回合进度条右侧的极简无边框 `+` 按钮。
- **房间名行内重命名（API 契约 v1.11，35 条路由）**：新增仅 `owner` 可用的 `PUT /api/rooms/{room_id}/title`（`{"title": "..."}`，`extra="forbid"`；trim 后 1..200 字符，同标题幂等 no-op；变更写 `room_title_updated` 审计并广播既有 WS `room_updated`）；房间 Header 支持点击标题行内编辑（Enter/失焦保存、Esc 取消，中文输入法安全）；路由总数升至 34 HTTP + 1 WS = 35 条。

### 变更
- 侧边栏版本标识与中英双语 README / USER_GUIDE / backend README / frontend README / CHANGELOG 统一升级至 `v0.6.0`，接口契约同步至 v1.11。

### 验证
- 后端全量 `pytest`：**217 passed, 1 skipped**；前端 `node --test` **36 pass, 0 fail**、`npm run build` 通过。

## [v0.5.2] - 2026-12-29

### 新增
- **房间级动态模型与思考强度（API 契约 v1.10，34 条路由）**：新增 `GET /api/rooms/{room_id}/agent-models`（任意合法 Token 只读）与 `PUT /api/rooms/{room_id}/agent-models/{agent_id}`（仅 `owner`）。接口按当前房间真实 Agent 动态返回能力：Xiaoqi Q1 当前会话锁定（`new_session_only`，仅新开会话可切换）；Xiaoyu DSH 可切换模型（来自 `CORAL_DSH_AVAILABLE_MODELS`，默认 `deepseek-flash`）与思考强度 `off / low / high / max`（默认：聊天 `low`、讨论 `high`、编码 `max`），保存后不打断在途回合、下回合生效；配置持久化到 `room_agent_models` 表并随删房级联清理。
- **DSH `--patch` overlay 与 Token 用量审计**：按 `(provider, model, reasoning_effort)` 预生成完整 YAML overlay 并跟踪 profile 基线 SHA-256；子进程使用 `--profile headless --patch <overlay> --json`，注入 `BILI_SESSIONS_DIR` 隔离 `billion-context` 插件状态；解析 `status/step_end` 的 `usage` 与 `tool_call` 计数写入 `dispatch_completed` 审计的 `token_usage`（含 `configured_model` / `reasoning_effort`）。
- **模型与思考强度抽屉（`AgentModelDrawer.jsx`）**：编辑框工具栏 `+` 右侧新增四芒星（`✦`）圆形磨砂玻璃按钮，抽屉完全由接口返回的 `agents[]` 动态渲染；锁定 Agent 显示 🔒 与原因，可切换 Agent 支持向左侧弹出「思考强度」级联浮层与模型选择；`owner` 保存后通过 WS `agent_models_updated` 实时同步；权限档位按钮移至最右侧向左展开。
- **陈旧派发收尾广播（B-010）**：自动派发超时/结果陈旧与房间级陈旧清理在事务提交后统一补发 `dispatch_status` 的 `aborted` 状态，前端同步清除对应思考气泡，消除残留「幽灵思考」提示；新增 `test_stale_dispatch_broadcast.py` 回归测试。

### 变更
- 接口契约升至 **v1.10**（33 HTTP + 1 WS = 34 条路由），新增 WS 事件 `agent_models_updated` 与 §10 契约说明；侧边栏版本、使用指南与前端文档适用版本升 `v0.5.2`。
- 公开脱敏版同步 v0.5.2 功能、测试与双语文档，继续移除本机路径、个人数据与内部文档引用。

### 验证
- 后端全量 `pytest backend/tests xiaoqi_adapter/tests -q`：**213 passed, 1 skipped**；前端 `node --test` 12 pass、`npm run build` 通过；模型/overlay/usage 测试全部 mock 子进程，不调用真实模型，不弹真实 GUI。

## [v0.5.1] - 2026-12-29

### 修复
- **宿主/沙箱环境变量净化（WorkBuddy/CodeBuddy 终端启动场景）**：`backend/config.py` 新增 `scrub_sandbox_runtime_env()`，清理 `CODEBUDDY_SAFE_DELETE_*` 前缀、`CODEBUDDY_TOOL_CALL_ID`、`CODEBUDDY_CONVERSATION_*`、`CODEBUDDY_ROOT_REQUEST_ID`、`GENIE_TRASH_DIR`，并仅剔除 `PYTHONPATH` 中包含 `sandbox-center-runtime-kit` 的项；`main.py` 导入即调用，`adapters/headless.py` 子进程环境再次净化；`start_hub.ps1` 增加启动前双层净化。
- **派生缓存删除 fail-open**：`context_cache.py` 全部 5 处清理/删除点（`_atomic_write_bytes` 临时文件、full/incremental 旧分片、source/mirror `delete`）捕获 `SystemExit`，避免宿主 safe-delete guard 导致消息接口 500 与派生缓存不可用。
- **`STREAM_CLOSED` 有界重试**：`adapters/headless.py` 新增收敛版单次重试（仅精确匹配 `STREAM_CLOSED` / `stream ended before message_stop` / 结构化 `TRANSPORT` 错误码；无有效 `final.text`；保留 `session_id`；等待 2s 前校验剩余 deadline；`backend_note` 标注 `transient_stream_retry=true`；文档诚实说明工具副作用重复风险）。
- **Windows 启动脚本加固**：`start_hub.ps1` 规整大小写重复代理变量（`HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY`）避免 `Start-Process` 报 `Item has already been added`；npm 检测补 `Get-Command npm` 回退；`-CheckOnly` 增加只读环境诊断（仅存在性/长度/来源，不输出值）。
- **并行窗口 manifest 文案**：`xiaoqi_adapter/protocol.py` 改为条件式 `ownership_manifest.json` 边界说明（文件存在则严守，不存在则以双签约定与任务分工为准）；校验器仍 fail-closed，不自动生成 manifest。
- **双语文档**：USER_GUIDE / README / backend README 增「第三方 CLI 适配与宿主沙箱兼容性」排障说明；侧边栏与指南版本升 `v0.5.1`。

### 变更
- 无新增 API 路由，接口契约保持 v1.9（31 HTTP + 1 WS = 32 条路由）；不合入未通过 live 验收的第三方适配模块。
- 公开脱敏版同步 v0.5.1，继续移除本机路径、个人数据与内部文档引用。

### 验证
- 后端全量 `pytest backend/tests xiaoqi_adapter/tests -q`：**206 passed, 1 skipped**；`test_start_hub_config.py`（PowerShell 5.1 + 7 参数化）**15 passed**；前端 `node --test` 12 pass、`npm run build` 通过。

## [v0.5.0] - 2026-12-29

### 新增
- **原生文件/文件夹选择对话框（API 契约 v1.9，仅 `owner`）**：新增 `POST /api/dialogs/pick-paths`（`backend/native_picker.py` 使用独立短命子进程调用 `tkinter.filedialog`，`files` 多选文件 / `folder` 单选文件夹，返回规范化绝对路径；`CREATE_NO_WINDOW`、ASCII-safe JSON、180s 超时、并发锁 `409 PICKER_BUSY`）；接口契约升至 v1.9，共 31 HTTP + 1 WS = 32 条路由。
- **消息编辑框 `+` 抽屉与引用胶囊**：编辑框左上角圆形 `+` 按钮弹出磨砂玻璃抽屉（仅「引用文件」「引用文件夹」两项，呼出 Windows 原生资源管理器）；已选路径渲染为可移除胶囊，点击文件胶囊只读预览、点击文件夹胶囊复制路径。
- **三档只读预览放宽（v1.8 增补）**：`read_only` / `workspace_rw` / `full_rw` 统一放开只读预览——本房 `workspace`、`hub` 源码、项目根 `project` 及任意 `local` 文件夹/盘符的普通文本与光栅图片均可打开（`root_kind` 扩展 `project` / `local`）；敏感文件/数据库/日记/运行时目录黑名单继续硬拒 403；前端徽标同步新增「项目文档」「本地文件」。
- **Windows 非系统盘工作区权限排障文档**：中英双语 README / USER_GUIDE 增加 `SetNamedSecurityInfoW failed (Win32 5)` / `WRITE_OWNER` 排障说明（`rooms/` 授予当前用户可继承 FullControl 的根治方案与回滚命令，或通过设置迁移 `CORAL_HUB_ROOMS_DIR`）。

### 变更
- **极简消息编辑框**：移除「以 👑 主人 发送：」冗余文字与手动 `refs` 输入框/`draftRefs` 逗号分隔逻辑（引用仅由 `+` 抽屉胶囊生成，路径含逗号不再被误拆）；`reply_to` 仅在 `approved_done` / `approve_parallel` 或已有值时显示（双签自动回填继续保留）；指令类型收纳为 `Tag` 图标菜单。
- 侧边栏版本标识与使用指南/前端文档适用版本升至 `v0.5`；中英双语 README / USER_GUIDE / frontend README / API 契约同步至 v1.9。
- 公开脱敏版同步 v0.5.0 功能、测试与双语文档，继续移除本机路径、个人数据与内部文档引用。

### 验证
- 后端全量 `pytest backend/tests xiaoqi_adapter/tests -q`：**186 passed, 1 skipped**；前端 `node --test` 12 pass、`npm run build` 通过；原生选择器测试全程 mock 子进程，不弹真实 GUI。

## [v0.4.0] - 2026-12-28

### 新增
- **中英双语文档**：`README.md` / `README.en.md`、`hub/API_CONTRACT.md` / `API_CONTRACT.en.md`、`hub/USER_GUIDE.md` / `USER_GUIDE.en.md`、`hub/backend/README.md` / `README.en.md`、`hub/frontend/README.md` / `README.en.md`、`CHANGELOG.md` / `CHANGELOG.en.md`；各文档顶部提供 `中文 | English` 互切链接。
- **纯 AI 生成与适配声明**：中英文 README 置顶原样写入作者声明（本项目内容为纯 AI 生成，作者本人仅承担监督与测试作用；当前仅适配 Antigravity 与 DeepSeek Harness，其他 Agent 需求请自行改造，作者本人蹬不起第三个 Agent 了）。
- **开源协议**：新增 `LICENSE`（MIT License，Copyright (c) 2026 QiMuyv）。
- **独立公开脱敏版**：公开版仅保留通用源码、双语文档与配置模板；移除内部文档、本机绝对路径、个人研究数据与研究课题演示内容，并清理测试夹具中的本机路径与个人引用。

### 修复
- **设置中心存储保存提示（P3）**：`App.jsx` 按实际变更字段区分「已写入待重启 / 已写入且生效值一致无需重启 / 无实际变化未写入」，消除边界场景误报。

### 变更
- 侧边栏版本标识与使用文档适用版本统一升至 `v0.4`；接口契约保持 v1.8（本轮无 API 变更）。
- 默认不加载人格卡/日记：需通过环境变量显式配置路径，文件不存在时安全返回空。

## [v0.3.0] - 2026-12-28

### 新增
- **设置中心（3 分页）**：Token 登录 / 外观 / 存储位置；身份切换移入设置界面，左下角身份胶囊改为当前身份静态展示；设置入口改为齿轮图标（位于侧边栏品牌/连接状态区）。
- **存储位置配置 API（API 契约 v1.8，仅 `owner`）**：新增 `GET /api/config/paths` 与 `PUT /api/config/paths`：6 项路径白名单（`data_dir` / `tasks_dir` / `rooms_dir` / `archive_dir` / `dsh_home` / `context_cache_dir`）、来源追踪（`env` / `config_file` / `default`）、`locked_by_env` 拒绝、`confirm` 闸门、无实际变更 noop、`pending_restart`、运行中房间警告；只写配置 + 重启 `start_hub.ps1` 生效，不热切、不自动迁移、不开放 `CORAL_HUB_DIR`。
- **配置定向原子回写**：仅改白名单键对应行/值行，保留注释、BOM、CRLF/LF 行尾、`KEY：` 换行格式与 `CORAL_DSH_COMMAND` JSON 行；`reset` 从所有候选文件移除该键；同目录临时文件 + 解析复核 + `os.replace` 原子替换；响应/日志零密钥。

### 变更
- **侧边栏瘦身**：移除顶部平铺角色按钮与主题/降透明快捷图标；左下角双列并行「单身份胶囊（静态）+ 归档管理」；房间删除按钮常驻低透明度可聚焦。
- **Header 美化**：移除 Header 删房按钮；「终止条件」改为圆角玻璃目标信息条（图标 + 目标徽标 + 1–2 行截断/悬停展开 + 元信息胶囊；聊天室显示无限轮/每波句数/超时）。
- **设置交互**：外观设置（主题/玻璃着色/降透明）全部收进设置「外观」页；Token 登录页顶部提供三角色身份切换；存储位置页展示 6 项路径、来源徽标、锁定态、确认弹窗与待重启提示；Demo 模式只读示例并禁用保存。

### 暂缓 / 未包含
- 人格卡/日记「若不存在则置空」选项仍暂缓（当前默认不加载，需显式配置环境变量）。
- 端口/CORS/Vite 代理保持本地固定默认值；存储位置首版不做自动迁移。

## [v0.2.0] - 2026-12-28

### 新增
- **仓库基线与配置模板**：新增仓库首页、严格 `.gitignore`（屏蔽 `.env`/`data/`/Token/数据库/运行时目录/依赖/日志/人格卡）、完整 `.env.example` 全变量模板与加载优先级说明；`hub/API_CONTRACT.md` 补齐并行/门禁契约；`hub/USER_GUIDE.md` 与 `hub/frontend/README.md` 对齐富文本聊天气泡、只读文件预览、房间级持久会话、多阶段与串并自动循环、权限三档。
- **`GET /api/health.paths`（API 契约 v1.7）**：新增只读公开绝对路径字段 `project_root` / `hub_root` / `data_dir` / `tasks_dir` / `rooms_dir` / `archive_root`，供前端动态展示路径，旧字段与鉴权不变。

### 变更
- **配置统一方案 B**：
  - `hub/backend/config.py`：修复配置内 `CORAL_HUB_DIR` 重定向不生效问题（首轮加载后切换目标 hub 并再加载其 `.env` 候选，外部环境变量保持最高优先）。
  - `hub/start_hub.ps1`：兼容 `hub/.env` / `hub/.env/config.txt` / `hub/backend/.env` 三处配置来源，解析 `CORAL_HUB_DATA_DIR` 与 `CORAL_HUB_DIR`，保持 UTF-8 BOM 与 PowerShell 5.1/7 兼容，不打印任何密钥。
  - `hub/xiaoqi_adapter/sync_q1_bridge.py` / `hook_sync_q1.py` / `live_q1_smoke.py`：桥接文件与诊断日志统一经 `Settings.from_env().data_dir` 解析，跟随 `CORAL_HUB_DATA_DIR`。
  - 前端 `App.jsx` / `api.js`：移除真实盘符硬编码，路径展示与归档根回退改为消费 `health.paths`；DEMO 数据改为中性占位路径。
  - 测试：新增配置加载优先级、`health.paths`、启动脚本解析与 Q1 路径隔离测试，并在联合验收中完成后端/前端全量回归。

### 安全与仓库
- 运行边界与脱敏策略保持不变：仅回环监听、三角色 Token 鉴权、全链路密钥/CSRF/Token 脱敏、三档权限（`read_only` / `workspace_rw` / `full_rw`）；敏感文件与运行时数据不入库。

### 暂缓 / 未包含
- 人格卡/日记「若不存在则置空」选项：当前保持默认不加载、显式配置才启用。
- 端口/CORS/Vite 代理保持本地固定（`8765`/`5173`），不环境变量化。
