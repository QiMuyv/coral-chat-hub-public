# Coral Chat Hub · Frontend SPA

**[中文](./README.md) | [English](./README.en.md)**

> **Owner**：小七前辈（Gemini & Antigravity）  
> **适用版本**：v0.6.1 主线  
> **接口契约**：对齐 [`hub/API_CONTRACT.md`](../API_CONTRACT.md) (**v1.11**)  
> **默认地址**：`http://127.0.0.1:5173`（仅本地回环，代理后端 `http://127.0.0.1:8765`）  
> **技术栈**：React 18 + Vite 6 + Lucide React + `react-markdown` / `remark-gfm` / `remark-math` / `rehype-katex` / `rehype-highlight`

## 核心功能

- **实时三人协作室**：Live WebSocket（断线自动降级提示）+ 协作任务房 / 自由聊天室双模式、回合进度、打断插话、暂停/急停与结案双签汇报卡片。
- **富文本聊天气泡（`MarkdownBubble`）**：支持 GFM 表格、任务列表、换行、代码高亮、GitHub Alerts（NOTE/TIP/IMPORTANT/WARNING/CAUTION）与 KaTeX 数学公式（推荐 `$...$` / `$$...$$`，内置行内公式防护；v0.6.1 新增 `utils/mathUtils.js` 的 `normalizeMathMarkdown` 双层兼容预处理器，自动把 `\(...\)`/`\[...\]` 规范为行内/独立块级公式并整理块级空行与列表缩进，跳过代码围栏/行内代码/未闭合/转义内容；`rehypeKatex` 设置 `throwOnError: false`，显示源码仍保留原文）。
- **只读文件预览弹窗（`FilePreviewModal`）**：支持点击消息内 `file://` 链接与 `refs` 胶囊调用 `GET /api/rooms/{id}/file`（仅 `Authorization: Bearer`，支持文本 UTF-8 与栅格图片，失败安全关闭）。
- **精简编辑框与原生引用抽屉（v0.5）**：左上角圆形 **`+`** 按钮弹出磨砂抽屉（仅「引用文件」多选 /「引用文件夹」单选），调用仅 `owner` 可用的 `POST /api/dialogs/pick-paths` 打开 Windows 原生资源管理器并渲染可移除胶囊（点文件胶囊预览、点文件夹胶囊复制路径）；指令类型收纳为紧凑 `Tag` 图标菜单；移除「以某身份发送」冗余文案与手动 `refs` 输入框，`reply_to` 仅在双签类型或已有值时显示。
- **房间级模型与思考强度抽屉（`AgentModelDrawer.jsx`，v0.5.2）**：编辑框工具栏 `+` 右侧新增四芒星（`✦`）圆形磨砂玻璃按钮，抽屉完全由 `GET /api/rooms/{room_id}/agent-models` 的 `agents[]` 动态渲染；锁定 Agent 显示 🔒 与原因，可切换 Agent 支持向左侧弹出「思考强度」级联浮层（`off / low / high / max`）与模型选择，`owner` 经 `PUT` 保存后下回合生效，并通过 WS `agent_models_updated` 实时同步；权限档位按钮移至最右侧向左展开。
- **灵动岛极简 Header 与房间名行内重命名（v0.6.0）**：顶部居中磨砂「灵动岛」状态胶囊（`components/DynamicIsland.jsx` + `utils/dynamicIslandState.js`，24 项状态选择器单测）按优先级聚合等待主人/错误/WS 离线/门禁/并行与串行工作/暂停/完成/空闲，并支持悬停或点击展开两行控制抽屉（元信息与行内终止条件 + 操作按钮）；后端连接状态 WiFi 图标与极简 `+` 加轮按钮移至右上角回合进度条右侧，抽屉不再显示房间状态或「待主人回复」标签；`owner` 可点击房间名行内重命名（`PUT /api/rooms/{room_id}/title`，v1.11）。
- **多阶段与串并自动循环**：支持 `✨ 开启新阶段`、`⚡ 自动并行：开/关`、`🔁 强切串行`、`🛡️ 门禁体检`（只读查看协议与 SHA-256 `ref_hashes`）。
- **权限三档与归档管理**：支持 `read_only` / `workspace_rw` / `full_rw`（强制二次确认）；支持显式删房、归档箱查看、旧工作区归档与二次确认永久删除。
- **设置中心（⚙️ 齿轮弹窗 3 分页 · v0.3/v0.4）**：
  - **Token 登录**：内置三角色身份切换器（`owner` / `xiaoqi` / `xiaoyu`）、后端地址、三角色 Bearer Token 与独立表单提交；
  - **外观**：集中管理深海夜色 / 珍珠浅色、Liquid Glass 着色强度滑块与降透明回退；
  - **存储位置**：owner-only 读取/修改 6 项存储路径（`GET/PUT /api/config/paths`），支持来源徽标、环境变量锁定灰置、恢复默认、二次确认与重启生效提示（不自动迁移数据、不开放 `CORAL_HUB_DIR`）。
- **精简侧边栏与目标 Header（v0.3/v0.4）**：左下角并行静态单身份胶囊 + 归档管理；房间 Header 移除删房按钮（统一侧边栏入口）并将终止条件升级为圆角玻璃目标信息条。
- **离线演示模式（Demo）**：后端未启动时，点击左上角状态胶囊切换「演示模式」，零消耗预览完整 UI 与交互流程（存储位置页呈只读示例）。

## 目录结构

```text
frontend/
├── index.html
├── vite.config.js          # 本地回环 5173 -> 8765 HTTP/WS 代理
├── package.json
├── public/avatars/         # 角色头像资源
├── src/
│   ├── main.jsx
│   ├── api.js              # REST + WS 客户端与 DEMO_* 数据
│   ├── App.jsx             # 主界面、房间/阶段/权限/串并/归档管理
│   ├── styles.css
│   ├── glass-tokens.css
│   ├── components/
│   │   ├── MarkdownBubble.jsx
│   │   ├── FilePreviewModal.jsx
│   │   ├── AgentModelDrawer.jsx
│   │   ├── DynamicIsland.jsx
│   │   └── GlassDefs.jsx
│   └── utils/
│       ├── dynamicIslandState.js  # 灵动岛纯函数状态选择器与消息分解
│       └── linkUtils.js    # 链接分类、file:// 解析、Alert 与公式防护
└── tests/
    ├── linkUtils.test.mjs
    ├── dynamicIslandState.test.mjs
    └── markdownPipeline.test.mjs
```

## 启动与构建

```powershell
cd "hub/frontend"
npm install
npm run dev      # 启动本地开发服务 http://127.0.0.1:5173
npm run build    # 构建生产产物到 dist/（已被 .gitignore 排除）
```

运行前端单元测试（Node 内置 test runner）：

```powershell
cd "hub/frontend"
node --test tests/linkUtils.test.mjs tests/markdownPipeline.test.mjs tests/dynamicIslandState.test.mjs
```

## 联调说明

- **联调模式（Live）**：点击侧边栏右上角 **⚙️ 设置** → **Token 登录**，填入后端 `tokens.local.json`（具体路径由 `/api/health` 的 `paths.data_dir` 动态展示）中的 `owner` / `xiaoqi` / `xiaoyu` 本地 Bearer Token 并保存重连。令牌仅存当前标签页 `sessionStorage`，不写入仓库或磁盘。
- **动态路径与说明**：方案 B 已落地，`App.jsx` 与 `api.js` 已清除本机盘符硬编码，统一消费 `/api/health` 下发的只读 `paths`（`project_root` / `hub_root` / `data_dir` / `tasks_dir` / `rooms_dir` / `archive_root`）；`vite.config.js` 本地回环代理与 `api.js` 的 `DEFAULT_BASE` 仍保留本地固定默认值。
