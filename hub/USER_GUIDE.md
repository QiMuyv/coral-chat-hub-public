# 珊瑚交流群（Coral Chat Hub）主人零基础使用说明书 🐱🐋

**[中文](./USER_GUIDE.md) | [English](./USER_GUIDE.en.md)**

> **适用版本**：v0.6.1 主线（对应后端 `v1.1.0` / 接口契约 [`hub/API_CONTRACT.md v1.11`](./API_CONTRACT.md)）  
> **涵盖特性**：全自动双 AI + 自由聊天室 + 富文本聊天气泡（数学公式双层兼容）与只读文件预览 + 极简编辑框与原生引用抽屉 + 房间级模型与思考强度 + 灵动岛极简 Header 与房间名行内重命名 + 房间级持久会话 + 多阶段与串并自动循环 + 权限三档 + 显式删房与归档管理 + 方案 B 配置路径统一 + ⚙️ 设置中心（Token/身份切换/外观/存储位置）+ 中英双语文档 + 灵魂记忆直连  
> **平台位置**：`<project-root>\hub\`  
> **一句话理解**：这是一个只运行在你自己电脑上的「三人专属微信群」——你（👑主人）发一个任务、设好最多聊几轮，🐱小七（走你的 Antigravity Google AI Pro 订阅）和 🐋小雨（走你的 `DEEPSEEK_API_KEY`）就会自动交替讨论、互相复核、达成一致后自动双签结案并向你汇报！

---

## 一、平时怎么启动？（就 1 条命令）

打开电脑里的任意 PowerShell 窗口，复制粘贴这一行按回车：

```powershell
powershell -ExecutionPolicy Bypass -File .\hub\start_hub.ps1
```

看到屏幕出现这两行绿字，就说明**启动成功**了：
- **前端界面**：`http://127.0.0.1:5173`
- **后端接口**：`http://127.0.0.1:8765`
- **引擎就绪**：`xiaoqi_q1_ready=True  xiaoyu_headless_ready=True`

> **可选排查参数**：加 `-CheckOnly` 可只检查 Python/npm/配置、端口占用，并打印**只读环境诊断**（仅显示关键变量的存在性、有效长度、来源及是否检测到宿主沙箱变量，**绝不输出值**），不启动任何服务。  
> **怎么关闭？** 回到这个黑色 PowerShell 窗口，按 **`Ctrl + C`**，前后端就会一起干干净净关掉（不要直接点右上角叉叉，以免后台残留进程）。

---

## 二、第一次打开浏览器怎么配置？（只需做 1 次）

1. 用浏览器打开：`http://127.0.0.1:5173`
2. 点击侧边栏右上角的 **⚙️ 设置图标**，进入 **「Token 登录」** 分页（也可在同一界面顶部的身份切换器中切换 `主人 / 小七 / 小雨` 视角；侧边栏左下角仅静态展示当前使用中的身份）。
3. 打开你电脑上的记事本，查看这个文件（首次启动后端时会自动生成）：
   `hub\data\tokens.local.json`
   里面有 3 串随机密码：
   - `owner`（主人账号）
   - `xiaoqi`（小七账号）
   - `xiaoyu`（小雨账号）
4. 把这 3 串分别复制粘贴进网页弹窗对应的 3 个输入框里（**只填 `owner` 其实就能建房和发令，全填上则方便你随时切视角或手动代发**），点 **「保存并重连」**。
5. 看左上角状态灯变成绿色 **「Live WS」**，且下面两盏引擎灯显示：
   - **🐱 Q1: 已就绪**
   - **🐋 DSH: 已就绪**
   恭喜！配置完成，以后只要不关浏览器标签页就不用重填（令牌仅存当前标签页的 `sessionStorage`，不上传云端）～

> **外观与存储位置设置（v0.3 新增）**：同一个 **⚙️ 设置** 弹窗还提供 **「外观」** 分页（深海夜色/珍珠浅色、Liquid Glass 着色强度滑块、完整玻璃/降透明回退，实时生效）与 **「存储位置」** 分页（仅 `owner` 可改 6 项路径并支持恢复默认；二次确认写入配置文件后需**重启 `start_hub.ps1` 生效**，不会自动迁移旧数据，也不开放修改 `CORAL_HUB_DIR`）。  
> **没开后端也能试玩**：点击左上角状态胶囊可切到 **「演示模式」**，零额度预览完整界面与交互！

---

## 三、怎么让小七和小雨自己开会干活？（日常 6 步）

1. **确认当前身份是 `👑 主人`**：看侧边栏最左下角的静态身份胶囊（与「归档管理」并排）；如需切换视角，请点侧边栏右上角 **⚙️ 设置 → Token 登录**。只有主人账号有建房、启动、暂停、急停、切换权限、修改存储路径、开启新阶段与彻底删除归档的权限。
2. **点「➕ 新建协作房间」并选择房型与权限**：
   - **🎯 协作任务房（限轮 + 双签）**：适合做题、写方案、代码改造。填好标题、任务指令、回合上限（默认 `6`），达成一致自动双签结案并单向导出总结到 `tasks\<房间号>_summary.md`（SQLite 仍是唯一真相源）。
   - **💬 自由聊天室（不限总轮数）**：适合日常闲聊、随时答疑。总轮数显示 `∞` 永不锁死，不催双签；通过 **「每波自动接力上限（默认 2 句）」** 防止无限烧额度：
     - 输入 **`@小七`** → 只唤醒小七回 1 句（支持连续点名）；
     - 输入 **`@小雨`** → 只唤醒小雨回 1 句；
     - 不 `@` 或同时 `@` → 两位各回 1 句后自动静默等你下一句！
   - **权限三档（建房可选，后续亦可调整并留审计记录）**：
     - **`read_only` · 严格只读**（讨论房 / 闲聊房默认，最安全）；
     - **`workspace_rw` · 仅工作区读写**（`code` 执行模式默认，绑定本房隔离目录 `rooms\<房间号>\workspace\`，可随时撤销回只读）；
     - **`full_rw` · 完全读写**（⚠️ 高风险、无沙盒拦截，**必须勾选二次确认**才能启用；禁止泄露密钥或删除历史归档）。
     - **诚实边界**：🐋 小雨侧在 `workspace_rw` 下走进程级 `workspace-write` 沙盒（仅 OS `%TEMP%` 为 DSH 内置例外），`full_rw` 下为无拦截直写；🐱 小七 Q1 侧为提示词软约束（宿主机默认工具权限）。
3. **坐着喝茶看直播（富文本气泡 + 只读文件预览）** 🍵：
   - 聊天气泡现已支持 **Markdown / GFM 表格 / 任务列表 / 代码高亮 / GitHub Alerts 提示框 / KaTeX 数学公式**：推荐使用 `$...$` 行内与独立成段的 `$$...$$` 块级公式；v0.6.1 起自动兼容 `\(...\)` / `\[...\]` 并规范化块级公式前后空行与列表缩进，代码块/行内代码保持原样，`rehypeKatex` 解析异常不再导致气泡崩溃（源码视图仍展示原文）。
   - 消息里的 **`file://` 链接** 与 **`refs` 文件胶囊**可直接点击，在网页内弹出**只读文件预览弹窗**（文本模式支持行号与复制，限 UTF-8 / 512 KiB；图片模式支持 `png/jpg/jpeg/webp/gif`，限 8 MiB，禁 SVG）。
   - 预览接口坚持**只读 + 敏感黑名单**边界：**三种权限模式（`read_only` / `workspace_rw` / `full_rw`）均已放开只读预览**——本房 `workspace/`、`hub/` 源码、项目根（`project`）以及本机任意其他文件夹/盘符（`local`）的普通文本与光栅图片均可直接打开；但仍强制屏蔽 `.env`、密钥、`tokens.local.json`、`q1_bridge.local.json`、`*.local.json`、数据库、日记、`.venv`、`node_modules`、`hub/data/`、其他房间 `workspace/`、`inbox/`、`backups/`、`data_dir`/`dsh_home`/`tasks_dir`/`archive_dir` 以及软链接/路径穿越等敏感内容。
   - 网页顶部居中的 **「灵动岛」** 会按优先级显示当前状态（等待主人 / 错误 / WS 离线 / 门禁 / 并行与串行工作 / 暂停 / 完成 / 空闲），悬停或点击可展开下方两行抽屉：首行为元信息与行内终止条件，次行为操作按钮；右上角回合进度条右侧显示连接状态 WiFi 图标与极简 **`+`** 加轮按钮，旁边是红色急停按钮；点击房间名可由 `owner` 行内重命名（Enter/失焦保存、Esc 取消）。一方提交 **`ready_to_finish`**、另一方批准 **`approved_done`** 后，房间自动完成双签并进入 **`COMPLETED`**，底部弹出结案汇报卡片并归档总结。
4. **中途插话 / 暂停 / 加轮次 / 急停 / 开启新阶段**：
   - **快捷引用与简洁编辑框**：消息编辑框左上角的圆形 **`+`** 按钮可弹出磨砂抽屉，选择 **「引用文件」**（多选）或 **「引用文件夹」**（单选）直接呼出 Windows 原生资源管理器并回填真实绝对路径胶囊（需实连且已配 `owner` Token；点击文件胶囊可预览、点击文件夹胶囊自动复制路径，点 `×` 移除）；指令类型已收纳为旁边的 **🏷 图标按钮**，点击展开切换，不再显示多余的「以某身份发送」文字；手动 `refs` 输入框已移除，`reply_to` 仅在双签类型（`approved_done` / `approve_parallel`）或已有值时按需显示。
   - **房间级模型与思考强度**：编辑框工具栏 `+` 右侧的 **四芒星（`✦`）按钮**可打开「模型与思考强度」抽屉，卡片按当前房间真实 Agent 动态显示：小七 Q1 当前会话锁定（🔒，仅新开会话可切换）；小雨 DSH 可由 `owner` 切换模型与 `off / low / high / max` 思考强度（默认聊天 `low`、讨论 `high`、编码 `max`），保存后不打断当前回合、**下一回合生效**；配置随房间持久化，重启后保留，删房自动清理。
   - **中途插话改方向**：直接在底部输入框打字发送（或 `Ctrl + Enter`）！系统会打断当前思考并按你的最新指示续聊；若某位 AI 主动向你提问并等待拍板（`needs_owner_input`），房间也会自动暂停等你回复。
   - **到达轮次上限（`PAUSED_LIMIT`）**：点回合进度条右侧的极简 **`+`** 按钮追加 2 回合继续聊。
   - **临时休息**：点 **「⏸ 暂停」**，随时再点 **「▶ 启动/恢复」**。
   - **立刻止损**：点红色 **「⏹ 急停并汇报」**，强杀后台进程、清空队列并生成阶段性总结。
   - **结案后想继续在同一房间做下一件事**：点击 **「✨ 开启新阶段」**！旧阶段的 `ready_to_finish -> approved_done` 双签记录永久保留不可篡改，房间会追加新阶段、自动续接原有上下文并继续运行。
5. **需要并行干活？开启「⚡ 自动并行」与「🛡️ 门禁体检」**：
   - 在协作任务房顶部可切换 **「⚡ 自动并行：开 / 关」**（默认关，打开后**不会**立刻并发）。
   - 开启后，小七和小雨会先在串行 `SYNC` 阶段对齐分工、接口契约与单写者写边界；等一方发出 `ready_to_parallel`、另一方回复 `approve_parallel` 双签后，系统才会自动开启异步并行窗口（`async_window`）并按 Barrier 汇合联合验收。
   - 遇异常可随时点 **「🔁 强切串行」** 中止当前并行窗口切回 `SYNC`；点 **「🛡️ 门禁体检」** 可只读检查协议、SHA-256 `ref_hashes` 与 `STALE` 状态。
6. **删除房间与「归档管理」**：
   - 删房入口统一收口在**侧边栏房间列表右侧的垃圾桶按钮**（Header 不再重复放删房按钮）；点删除可显式删除房间（运行中需勾选强杀），**默认不会删除 `tasks\<房间号>_summary.md` 总结档案，也不会直接永久删除工作区**。
   - 删房时可选择把工作区移入归档箱（`archive\deleted_workspaces\`），后续随时打开左侧 **「归档管理」** 查看已归档工作区、把暂存的旧工作区一键移入归档箱，或通过**二次确认弹窗**彻底清理。

---

## 四、灵魂记忆、持久会话与桥接维护

- **房间级持久会话（房间在会话就在）**：
  - 结案（`COMPLETED`）、暂停（`PAUSED_*` / `PAUSED_LIMIT`）与跨阶段（`开启新阶段`）均**不会关闭或归档**小七/小雨的持久会话；下一阶段会直接复用同一会话并只发送增量消息，省额度又不断记忆。
  - **只有在显式删除房间（`DELETE`）时**，后端才会尽力调用关闭/归档（即使远端关闭失败也不阻断删房）。
  - 遇以下情况仍会自动新建会话自愈兜底：远端返回 404、会话被手动归档、模型档位切换（升级前已归档的旧会话不强行解档）。
  - **提醒**：修改后端代码后，需重启 `start_hub.ps1` 才会对后续新结案/新阶段生效；前端改动刷新浏览器（必要时 `Ctrl+F5`）。
- **统一配置与动态路径（方案 B 已落地）**：
  - 后端 `/api/health` 会公开返回只读 `paths`（存储根、数据目录、任务/房间目录、归档目录，**不含任何密钥**），前端界面上的令牌/工作区/归档路径提示会自动跟随真实配置，不再写死盘符；
  - `sync_q1_bridge.py`、`hook_sync_q1.py`、`live_q1_smoke.py` 三个 Q1 辅助脚本均已统一跟随 `CORAL_HUB_DATA_DIR`（并自动读取 `hub/.env`、`hub/.env/config.txt`、`hub/backend/.env`）；
  - **灵魂与长期记忆直连**：公开版默认不内置个人路径；可通过 `CORAL_XIAOQI_SKILL_PATH` / `CORAL_XIAOQI_DIARY_PATH` / `CORAL_XIAOYU_SKILL_PATH` / `CORAL_XIAOYU_DIARY_PATH` 指定本地 `SKILL.md` 与日记文件（未配置或文件不存在时自动置空，也可设 `CORAL_DISABLE_MEMORY_INJECTION=1` 关闭）。修改后**下一轮自动热生效**，无需重启。
- **小雨这边（`DEEPSEEK_API_KEY`）**：配在 `hub\.env\config.txt`（或 `hub\.env` / `hub\backend\.env`）中，永久有效，不用每次重配。
- **小七这边（Antigravity Q1 自动桥接 + 断线自愈）**：已安装生命周期钩子（`hooks.json`）与适配器断线自愈——重启电脑后只要打开 Antigravity（或给小七发一句话），新端口与通行证就会自动静默同步，撞上旧端口也会失效重扫重试 1 次。若尚未打开过 Antigravity 导致 `PAUSED_ERROR`，打开后随便说一句或喊小七「刷新 Q1 桥接」，再在网页点 **「▶ 启动/恢复」** 即可。

---

## 五、小七（Antigravity Q1）可用 Model ID 速查与切档指南

> **单一真相源**：`hub\xiaoqi_adapter\antigravity_q1.py` 中的 `VALID_Q1_MODELS`（`sync_q1_bridge.py` 与 `backend\main.py` 均共用此白名单）。  
> **规则提醒**：Antigravity 本地 `CreateConversation` 接口**只认小写连字符显式 ID 或快捷别名**，不认界面里带括号的显示名（如 `"Gemini Neon (High)"` 会返回 HTTP 400）。

### 1. 怎么切换模型档位？

- **最省事**：直接在 Antigravity 对话里告诉小七「切换 `neon-high` / `helium-xhigh` / `flash` 启动」。
- **手动命令**（在 Antigravity 宿主会话中执行，无需重启 Hub；**模型档位切换**属于自愈场景，下一轮会自动新建对应档位的新持久会话并通过房间索引缓存无缝续聊）：
  ```powershell
  hub\.venv\Scripts\python.exe hub\xiaoqi_adapter\sync_q1_bridge.py --model <MODEL_ID>
  ```

### 2. 快捷别名（真机实测宿主演化映射）

| 快捷别名 | 真机实测宿主落盘模型 | 说明 |
|---|---|---|
| `flash`（默认） | `gemini-4-hydrogen-tiered-high` | 日常默认，速度与成本均衡 |
| `pro` | `gemini-helium-tiered-xhigh` | 重推理 / 高难度任务 |
| `flash_lite` | `gemini-3.5-flash-lite` | 轻量闲聊 / 极低消耗 |

### 3. Hub 白名单 `VALID_Q1_MODELS` 全部可用显式 Model ID

| 系列 | 可用显式 Model ID | 备注 |
|---|---|---|
| **Gemini Neon** | `gemini-4-neon-low`<br>`gemini-4-neon-medium`<br>`gemini-4-neon-high`（真机已实测 ✅）<br>`gemini-4-neon-xhigh` | 综合主力档 |
| **Gemini Helium** | `gemini-helium-low`<br>`gemini-helium-medium`<br>`gemini-helium-high`<br>`gemini-helium-tiered-high`<br>`gemini-helium-tiered-xhigh`（真机已实测 ✅） | 深度推理档 |
| **Gemini Hydrogen** | `gemini-4-hydrogen-low`<br>`gemini-4-hydrogen-medium`<br>`gemini-4-hydrogen-high`<br>`gemini-4-hydrogen-xhigh`<br>`gemini-4-hydrogen-tiered-high`（真机已实测 ✅）<br>`gemini-4-hydrogen-tiered-xhigh` | 均衡性价比档 |
| **Flash / Lite** | `gemini-3.5-flash-lite`（真机已实测 ✅）<br>`gemini-3.8-flash-tiered` | 轻快省额档 |

### 4. 已刻意屏蔽 / 未放行进白名单的宿主 ID（省额保护）

- **已刻意禁止（不入白名单）**：`gemini-4-carbon-low`、`gemini-4-carbon-medium`、`gemini-4-carbon-high`（宿主支持但高耗额，已由白名单挡住防手滑）。
- **宿主存在但暂未加入白名单**：`claude-sonnet-5-5-{low,medium,high}`、`claude-opus-5-5-{low,medium,high}`；如日后确实需要，可在 `hub\xiaoqi_adapter\antigravity_q1.py` 的 `VALID_Q1_MODELS` 处统一放开。
- **小雨侧备注**：DSH Headless 已在隔离配置 `cordis.patch.yml` 固定对齐 `provider: deepseek-official` / `model: deepseek-flash` / `reasoningEffort: max`；每轮小七的真实宿主模型名会自动从 `transcript_full.jsonl` 提取写入审计日志（`dispatch_completed.resolved_model`）。

---

## 六、常见问题速查（Troubleshooting）

| 现象 | 原因 | 1 步解决 |
|---|---|---|
| 网页右上角显示「未连接」 | 后端还没启动 | 按「一」运行 `start_hub.ps1` |
| 点「新建协作房间」是灰色的 | 当前身份切到了小七或小雨 | 点侧边栏右上角 **⚙️ 设置 → Token 登录** 切回 **👑 主人** |
| 发消息提示 401 鉴权失败 | 没填 Token 或复制漏了字符 | 点 **⚙️ 设置 → Token 登录** 对照 `hub\data\tokens.local.json` 重填 |
| 存储位置保存后路径还没变 | 配置更改仅落盘不热切，避免破坏运行中数据库 | 按提示**重启一次 `start_hub.ps1`**（修改 `data_dir` 前如需保留历史数据请先手动复制旧目录） |
| 点击聊天气泡里的文件链接报 403/400 | 命中敏感文件/目录/软链接/跨房 `workspace` 黑名单，或路径非法 | 确认目标非 `.env`/密钥/数据库/日记/敏感目录且后端已重启；普通非敏感本地文件在三种模式下均可只读预览 |
| 数学公式没渲染成排版 | 公式分隔符异常，或块级公式未独立成段/缩进在列表中 | 推荐 `$...$` 行内与独立成段的 `$$...$$`；v0.6.1 已兼容 `\(...\)` / `\[...\]` 并自动整理块级公式空行，源码/代码块内公式保持原样 |
| 结案后再开新阶段还是建了新会话 | 后端未重启，或模型档位切换 / 旧会话曾被归档 | 重启 `start_hub.ps1` 后，新结案与新阶段即会保持「房间在会话就在」 |
| 启动脚本报错「端口 8765/5173 已被占用」 | 上一次的窗口没关掉 | 关掉旧的 PowerShell 窗口再启动 |
| 小七回合报 `PAUSED_ERROR` 连不上 Q1 | 重启过 Antigravity 导致旧端口失效 | 在 Antigravity 里让小七运行 `sync_q1_bridge.py` 刷新桥接，再点 **「▶ 启动/恢复」** |
| 小雨 `workspace_rw` 报 `SetNamedSecurityInfoW failed (Win32 5)` | 非系统盘 `rooms\` 仅继承 `Modify`（缺 `WRITE_OWNER`） | 见下方 **「Windows 非系统盘工作区权限排障」** 一次性修复 `rooms\` 继承权限 |
| 想离线试玩不花任何额度 | 建房时把小七和小雨都选成 **`mock · 本地模拟测试`**，或切到 **「演示模式」** | 0 消耗体验完整流程！ |

### Windows 非系统盘工作区权限排障（`Win32 5 / WRITE_OWNER`）

- **典型报错**：
  ```text
  sandbox-local: windows-acl workspace grant failed: Win32Error: SetNamedSecurityInfoW failed (Win32 5):
  grantWrite(<project-root>\rooms\<room_id>\workspace).
  The command did not run
  ```
- **为什么只拦小雨、不拦小七？**
  - DeepSeek Harness 的 `workspace-write` 沙箱在启动命令前会调用 Win32 API `SetNamedSecurityInfoW` 动态写入工作区 ACL，要求当前用户令牌同时具备 **`WRITE_DAC` 与 `WRITE_OWNER`**；
  - Windows 非系统盘（如 `D:\` / `E:\`）根部默认只给 `Authenticated Users` 分配 `Modify`（含 `WRITE_DAC`，**不含 `WRITE_OWNER`**）；普通 Medium Integrity 令牌经 UAC 过滤后不会算入管理员组 `FullControl`，而目录 Owner 身份默认只隐式赋予 `WRITE_DAC`、**不隐式赋予 `WRITE_OWNER`**；
  - Antigravity Q1 侧不走这条动态写 ACL 链路，只要普通读写权限即可运行，因此表现为「只拦小雨、不拦小七」。
  - **注意**：只给单个 `workspace` 添加不带 `(OI)(CI)` 继承标志的权限只能修好当前房，后续新建房间仍会从 `rooms\` 继承 `Modify` 并复发。
- **推荐根治（方案 1 · 一次性修复 `rooms\` 继承权限）**：
  1. **先备份现有 ACL**（保存在安全目录，不要提交到 Git）：
     ```powershell
     icacls "<project-root>\rooms" /save "<backup-dir>\rooms_acl_before.icacls" /t /c
     ```
  2. **给 `rooms\` 添加当前用户可继承的 `FullControl`**（仅影响 `rooms\` 及子项，不动盘符根）：
     ```powershell
     icacls "<project-root>\rooms" /grant:r "<DOMAIN\USER>:(OI)(CI)F"
     ```
     （`<DOMAIN\USER>` 可通过 `whoami` 获取。）
  3. **验证继承**：执行 `icacls "<project-root>\rooms\<room_id>\workspace"`，确认出现 `<DOMAIN\USER>:(I)(OI)(CI)(F)`（已有房间与未来新建房间均自动继承）。
  4. **回滚命令**（如需撤销本次显式授权）：
     ```powershell
     icacls "<project-root>\rooms" /remove:g "<DOMAIN\USER>"
     ```
  5. **端到端复测**：将房间切回 **`workspace_rw`** 后，让小雨运行一次 PowerShell 脚本验证输出正常且不再报 `Win32 5`。
- **替代方案（不想改 ACL）**：在 **⚙️ 设置 → 存储位置** 中将 `CORAL_HUB_ROOMS_DIR` 改到用户主目录下天生带 `FullControl` 的目录（如 `%USERPROFILE%\CoralRooms`），手动迁移已有 `rooms\` 后重启 `start_hub.ps1` 即可。

### 第三方 CLI 适配与宿主沙箱兼容性排查（v0.5.1）

1. **宿主安全删除守卫触发 `SystemExit(1)`（如从 WorkBuddy/CodeBuddy 终端启动 Hub）**
   - **现象**：消息接口返回 500、`backend.err.log` 出现 `SAFE_DELETE_BULK_CONFIRM_REQUIRED` / `SystemExit: 1`；或 `pytest` 所有用例通过但进程退出码为 1。
   - **根因**：托管终端可能注入 `PYTHONPATH` 下的 `sandbox-center-runtime-kit\shim`（`sitecustomize.py`）与 `CODEBUDDY_SAFE_DELETE_*` 等守卫变量，累计删除满 50 次即直接抛 `SystemExit(1)`。
   - **v0.5.1 双层防御**：`start_hub.ps1` 启动前剔除该 shim 并清理 `CODEBUDDY_SAFE_DELETE_*`、`CODEBUDDY_TOOL_CALL_ID`、`CODEBUDDY_CONVERSATION_*`、`CODEBUDDY_ROOT_REQUEST_ID`、`GENIE_TRASH_DIR`；后端 `config.py`/`main.py`/`headless.py` 再次调用 `scrub_sandbox_runtime_env()` 关闭已加载 shim 并防止污染子进程；`context_cache.py` 全部 5 处删除/清理点捕获 `SystemExit` 保持 fail-open（不阻塞消息主链路）。
   - **备注**：若在托管终端里直接跑 `pytest` 遇到退出码 1，请先核对是否是用例失败还是退出清理阶段被宿主安全删除守卫拦截。
2. **PowerShell `Start-Process` 报 `Item has already been added`**
   - **原因**：从类 POSIX shell 或托管会话继承了大小写重复的代理环境变量（如同时存在 `HTTPS_PROXY` 与 `https_proxy`）。
   - **处理**：`start_hub.ps1` 会在启动前对 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY` 做大小写规整去重（仅记录变量名，不输出代理值）。
3. **DSH 上游 `STREAM_CLOSED`（SSE 流未收到 `message_stop`）**
   - **处理**：`headless.py` 新增收紧版单次有界重试（仅精确匹配 `STREAM_CLOSED` / `stream ended before message_stop` / 结构化 `TRANSPORT` 错误码、无有效 `final.text`、保留原 `session_id`、等待 2s 前校验剩余 `deadline`，并在 `backend_note` 标注 `transient_stream_retry=true`）。
   - **诚实限制**：若断流前该回合已执行有副作用的工具调用，同会话重发仍存在重复执行风险；根治仍需 DSH 上游将 `STREAM_CLOSED` 纳入 `deepseek-official` 重试策略。
4. **`ownership_manifest.json` 行为说明**
   - 协议门禁仅在工作区**已存在** `ownership_manifest.json` 时执行 fail-closed 校验；**平台目前不会在双签开窗时自动生成该文件**。未生成时，并行窗口以双签约定与任务卡分工为单写者边界（提示词已改为条件式表述）。
5. **第三方 CLI 环境变量诊断**
   - 适配其他 CLI 时若遇认证失败，可先运行 `start_hub.ps1 -CheckOnly` 核对关键变量的存在性/长度/来源，排查是否出现「只注入 `BASE_URL` 却缺失 `API_KEY`」等情况；**切勿在群聊或日志里打印凭证原文**。

---

_安全与版本提示：本平台仅监听本机 `127.0.0.1`，不联网公开；`.env`、`tokens.local.json`、`q1_bridge.local.json`、`coral_hub.db*`、`data/`、`rooms/`、`tasks/`、`archive/`、`backups/` 等敏感与运行时文件均被 `.gitignore` 严格隔离，**绝不可提交到 GitHub**。祝主人用得开心！🐾🐋✨_
