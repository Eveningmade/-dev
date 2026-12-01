# RPA 脚本运行平台 · 设计文档（Design & Iteration Spec）

> **说明**：本仓库为脱敏后的示例副本。客户名称、店铺名称、平台名称、内部表名、
> 内网地址、账号口令与主机路径均已替换为示例值（如 `示例品牌`、`电商平台A`、`内容平台C`、
> `cookie_store`、`admin / change-me`）；示例中的 UUID 为占位符，需替换为你自己的配置。
>
> **示例版说明**：本仓库只保留平台框架（数据模型、路由、前端页面、执行引擎与配置存储）。
> 登录编排、影刀对接、取数执行、Cookie 落库、通知发送等核心实现已移除，
> 相关接口统一返回 `501`（`{"detail": "示例版未实现：…"}`），内置取数脚本与影刀登录脚本为空壳。

| 项 | 内容 |
| --- | --- |
| 文档版本 | v1.0（基线） |
| 更新日期 | 2026-10-12 |
| 适用代码 | `项目根/`（后端 `backend/app`、前端 `frontend-legacy/js`、执行节点 `agent/`、自检 `scripts/tools/`） |
| 配套文档 | `README.md`（面向使用者的操作手册）；本文档面向**开发迭代** |
| 维护规则 | **任何新增 / 修改功能，必须同时更新本文档对应的模块节**，否则视为未完成 |

---

## 0. 文档使用方式（迭代规则）

1. **需求 → 定位模块**：先在第 3 章找到对应模块（M1–M12），阅读其职责、数据表、接口、约束；
2. **查状态**：确认该能力是否已有自检脚本或界面走查覆盖（功能状态表在脱敏版中省略）；
3. **按模块改代码**：接口改动只改 `backend/app/routers/*`，领域逻辑只改 `backend/app/services/*`，界面只改 `frontend-legacy/js/pages/*`，节点只改 `agent/*`；
4. **补自检**：涉及功能必须在 `scripts/tools/*_test.py` 增加 `check(...)`，并跑「第 8 章 落地检查清单」；
5. **回写文档**：更新第 3 / 5 / 7 章，并在文末「变更记录」追加一行。

> 约定：**接口字段只增不改不删**；废弃接口用「保留 + 标注 deprecated」处理；数据库字段只增（启动时自动迁移）。

---

## 1. 平台总览

### 1.1 定位

把「已有的影刀 / Python 自动化脚本」统一收拢到一个平台：**上传即用、参数化运行、定时触发、多机并行、日志与结果可视化、失败可通知**；
并把「登录取 Cookie」「接口取数入仓」「数据库 SQL 任务」做成平台能力，业务脚本只关心业务。

### 1.2 边界

| 属于平台 | 不属于平台（外部负责） |
| --- | --- |
| 任务调度、并发、超时、日志、结果、通知 | 影刀流程内部的业务逻辑（影刀 Studio 维护） |
| 平台账号（登录 + Cookie 生命周期） | 目标站点的风控对抗、验证码识别（目前靠人工通道兜底） |
| 脚本包管理、版本、参数注入、SDK | 脚本依赖的第三方库安装（节点自备） |
| 取数管道、数据库连接、SQL 任务 | 数据库本身的运维、账号权限 |
| 执行节点注册与任务分发 | 节点机器的系统运维 |

### 1.3 架构与交互

```
                    ┌────────────────────────── 平台（中心调度，backend/app） ──────────────────────────┐
 浏览器(frontend-legacy/js) ──► │ routers(接口层) → services(领域层) → models(数据层) → data/platform.db           │
 外部系统(REST)  ──► │  ├ runner  : 任务队列/并发/超时/日志/结果/附件                                    │
                    │  ├ login_service : 登录通道降级(auto→影刀→manual) + Cookie 预检 + 巡检          │
                    │  ├ script_manager: 脚本导入转换/版本/文件/SDK 注入                                │
                    │  ├ pipeline_service + pipeline_source : 接口取数管道                              │
                    │  ├ db_executor : 数据库连接池 / SQL 执行 / 表结构                                 │
                    │  ├ scheduler : cron 定时；notifiers : 通知通道                                    │
                    │  └ runtime_config : 界面可改的运行参数                                            │
                    └───────┬─────────────────────────┬──────────────────────────┬───────────────────┘
                            │ 本机执行节点(进程内子进程)  │ 远程执行节点 HTTP 拉取      │ 外部依赖
                            ▼                          ▼                          ▼
                    python / 影刀 CLI / Playwright    agent/worker_agent.py      影刀客户端(shadowbot.shell-cli.exe)
                    (系统 Edge/Chrome)                (零第三方依赖)              公司数据库(MySQL/SQLServer/…)
                                                                                 通知通道(企微/钉钉/飞书/邮件/Webhook)
```

### 1.4 模块地图

| 编号 | 模块 | 后端 | 前端页面 | 主要数据表 |
| --- | --- | --- | --- | --- |
| M1 | 任务调度与执行引擎 | `services/runner.py`、`services/scheduler.py` | `pages/runs.js`、`pages/dashboard.js` | `runs`、`schedules` |
| M2 | 脚本管理（含影刀导入） | `services/script_manager.py`、`services/builtin_scripts.py` | `pages/scripts.js` | `scripts`、`script_versions` |
| M3 | 登录与 Cookie 生命周期 | `services/login_service.py`、`services/yingdao_login_source.py` | `pages/platforms.js`、`pages/accounts.js` | `platforms`、`credentials` |
| M4 | 影刀流程执行与影刀登录通道 | `services/script_manager.py`、`routers/system.py` | `pages/settings.js` | `system_settings` |
| M5 | 接口取数管道（HTTP / **影刀流程** 两种来源） | `services/pipeline_service.py`、`services/pipeline_source.py`、`services/script_manager.py`（`_YingDaoClient`） | `pages/pipelines.js` | `pipelines` |
| M6 | 数据库配置 / 连接 / SQL 任务 | `services/db_executor.py`、`routers/resources.py` | `pages/databases.js`、`pages/connections.js`、`pages/sql_task.js` | `datasources`、`scripts(type=sql)` |
| M7 | 定时任务 | `services/scheduler.py` | `pages/schedules.js` | `schedules` |
| M8 | 通知通道与规则 | `services/notifiers.py` | `pages/notifications.js` | `notifications`、`notify_rules` |
| M9 | 执行节点（Agent） | `agent/worker_agent.py`、`routers/worker_api.py` | `pages/workers.js` | `workers` |
| M10 | 系统设置 / **集成凭据** / 审计 / 版本 | `services/runtime_config.py`、`services/integrations.py`、`routers/system.py`、`routers/integrations.py` | `pages/settings.js` | `system_settings`（含 `integration.*`）、`audit_logs` |
| M11 | 用户与权限 | `services/security.py`、`routers/auth.py`、`deps.py` | `pages/login.js` | `users` |
| M12 | 内置模拟站点（演示/自检） | `routers/mock.py` | — | — |
| M13 | 智能助手（Agent / Skill） | `services/agent_skills.py`、`routers/agent.py` | `pages/assistant.js`、独立前端 `archive/chat-web/` | 复用 `runs`、`pipelines` |
| M14 | 数据洞察 / 语义层 Text-to-SQL | `routers/insights.py`、`routers/exports.py`（字典）、`services/db_executor.py` | `pages/insights.js`、助手 `chart` 卡片 | 复用 `pipelines`、`datasources`、`runs` |
| M15 | 组织架构与权限（动态工具发现） | `services/permissions.py`、`routers/permissions.py` | `pages/permissions.js`、助手按权限过滤 | `users.department`、`pipelines.app_tags` |

### 1.5 关键流程（时序）

**A. 业务任务全链路**

```
外部/界面 ──POST /api/scripts/{id}/run──► runner.create_run(建 Run, status=queued)
                                              │ notify_new_task / 节点轮询
                        ┌─────────────────────┴─────────────────────┐
             本机执行节点(LocalExecutor)                    远程执行节点(/api/worker/claim)
                        │                                            │
                        ├─ ensure_run_credentials()  ← Cookie 预检（M3）
                        │     就绪 → 继续；不备 → 判失败并自动获取 / 排队等待
                        ├─ script_manager.resolve_params() ← 注入参数 + 凭证 + Cookie
                        ├─ build_command()  →  python / 影刀 CLI / SQL 执行
                        ├─ 流式回传日志(+##SP_PROGRESS##/##SP_RESULT## 标记)
                        └─ finish_run(status, result, error) → login_service.apply_result（登录类）
                                                              → notifiers（按通知规则）
```

**B. 登录 / Cookie 链路（M3）**：`Cookie 预检 → 通道链 auto→影刀→manual 降级 → Cookie 加密入库 → 检测续期 → 失效自动重登（含 10 分钟限流）`

**C. 取数管道（M5）**：`请求(可翻页) → 原样保存 JSON → 按路径提取 → (可选)Python 处理 → 字段映射入库/输出文件`

**D. SQL 任务（M6）**：`选已连接的库 → 执行 SQL（命名参数 :name，只读保护）→ 结果(列+行数+前 20 行)回传`

**E. 影刀流程（M4）**：`脚本包内的 影刀应用 ID(uuid) → 执行模板 "{cli}" console task run --app-id {app_id} --inputs-file {params} → 影刀同步执行并流式回传日志 → 退出码判定成败`

---

## 2. 状态标注约定

| 标记 | 含义 | 判定依据 |
| --- | --- | --- |
| ✅ **已开发并验证可用** | 已在当前代码上跑过自检（`scripts/tools/*_test.py`）或界面走查并全部通过 | 需有自检脚本或界面走查覆盖 |
| 🔶 **未验证** | 功能已实现，但当前没有自检 / 走查覆盖（含仅实现未联调） | 需要在下一轮补自检或人工验证 |
| 🔑 **需外部参数/账号/网址/接口后才能验证** | 代码就绪，缺少真实环境要素（账号密码、网址、webhook、SMTP、数据库、影刀流程接口等） | 参数给到后按「验证方式」执行即可转 ✅ |
| 🧩 **建议新增** | 尚未实现，作为下一迭代候选 | 见第 8 章 Backlog |

---

## 3. 模块设计

> 每节固定结构：**职责 / 代码位置 / 关键约束 / 迭代注意点**（数据表与接口清单在脱敏版中省略）。
> 功能状态表在脱敏版中省略。

### M1 任务调度与执行引擎

| 项 | 说明 |
| --- | --- |
| 职责 | 任务入队、并发控制、领取与派发、子进程执行、日志流式落盘、进度/结果解析、超时与取消、附件收集、结束回写（登录类回写账号）、通知触发 |
| 迭代注意点 | 新增任务类型（第 4 个 `kind`）时必须同步：`runs.kind` 前端 `KIND_TEXT`、`runner._execute` 分支、节点领取逻辑、自检 |

### M2 脚本管理（导入 / 转换 / 版本 / 在线编辑）

| 项 | 说明 |
| --- | --- |
| 职责 | 收拢脚本包：解包 → 识别类型与入口 → 注入运行时适配层 → 生成 manifest → 版本管理 → 在线编辑 → 导出/再导入 → 触发运行 |
| 迭代注意点 | 新增脚本类型需同步：`detect_package`、`_write_runtime_files`、`runner.build_command`、`agent._build_command`、前端 `TYPE_TEXT` 与运行表单 |

### M3 登录与 Cookie 生命周期

| 项 | 说明 |
| --- | --- |
| 职责 | 平台登录规则维护、账号（含密码/扩展字段）加密存储、登录任务执行、Cookie 加密入库与过期、登录态检测、失效自动重登、**登录通道逐级降级**、**取数前 Cookie 预检** |
| 迭代注意点 | 新增登录通道需同步：`DEFAULT_CHAIN`、`CHANNEL_TEXT`、`channel_chain`、`create_login_run` 分支、`_advance_channel`、平台编辑页通道卡片、`/api/platforms/meta`、README「平台登录通道」一节、`login_chain_test.py` |

### M4 影刀（ShadowBot）流程执行与影刀登录通道

| 项 | 说明 |
| --- | --- |
| 职责 | 把影刀流程从影刀客户端调起；同时提供「影刀流程登录通道」的两种对接方式：**影刀开放接口（oapi，取 token → dispatch/v2/task/start → job/query 轮询 → 输出参数取 Cookie）** 与通用 HTTP 调用（由影刀流程完成登录并回传 Cookie） |
| 迭代注意点 | 影刀版本升级后先核对 CLI 子命令（`console task run --help`）；影刀 oapi 路径/字段变化时同步 `yingdao_login_source.py` 的内置脚本与 `mock.py` 里的假影刀云；新增影刀相关能力（如列表导入、触发器）应放进 M4 并补状态表 |

### M5 接口取数管道

| 项 | 说明 |
| --- | --- |
| 职责 | 不写代码把「接口返回的 JSON」或「影刀流程抓到的页面数据」变成「数据库里的行」：取数(可翻页) → 原样保存响应 → 按路径提取 → (可选)Python 处理 → 字段映射入库/输出文件 |
| 迭代注意点 | 新增来源/分页方式/处理节点需同步 `source_types`、`paging_modes`、运行器模板、前端向导步骤、`pipeline_test.py`；影刀 oapi 字段变化时同步 `yingdao_login_source.py` 与 mock |

### M6 数据库配置 / 连接 / SQL 任务

| 项 | 说明 |
| --- | --- |
| 职责 | **配置与使用分离**：`数据库配置` 只管连接参数与连通性；`数据库连接` 管连接状态与使用（SQL 控制台、表结构、建 SQL 任务）；SQL 任务由平台执行并回传结果 |
| 迭代注意点 | 新增库类型需改 `db_executor.DEFAULT_PORTS/build_url/DRIVER_HINT` + `resources.KINDS` + 前端类型下拉；SQL 任务默认只在具备 `sql` 标签的节点执行（平台本机自带） |

### M7 定时任务

| 项 | 说明 |
| --- | --- |
| 职责 | 按 cron 触发脚本；并发策略；任务超时覆盖；通知规则绑定；下次执行时间计算 |
| 迭代注意点 | 修改调度实现需同时看「平台定时自动登录」与「自动检测间隔」两条自动链路，避免重复触发 |

### M8 通知通道与规则

| 项 | 说明 |
| --- | --- |
| 职责 | 任务结束后按规则推送到通道：企业微信/钉钉/飞书群机器人、飞书多维表格、飞书在线表格、公司数据库、通用 Webhook、邮件 |
| 迭代注意点 | 新通道需实现 `send()` 契约 + 前端字段描述（`/channels` 返回 fields）+ 自检「配置保存 + 测试发送」 |

### M9 执行节点（Agent）

| 项 | 说明 |
| --- | --- |
| 职责 | 把任务分发到多台机器：节点注册/心跳、按标签与并发领取任务、下载脚本包、本地执行、日志与结果回传 |
| 迭代注意点 | 节点端与平台端命令构造必须保持一致（`runner._format_command` ↔ `worker_agent._build_command`），改模板占位符要同时改两处 |

### M10 系统设置 / 审计 / 版本

| 项 | 说明 |
| --- | --- |
| 职责 | 界面可改的运行参数（影刀 CLI、执行模板、Python 解释器、并发、轮询间隔、登录降级开关…）、**集成凭据（影刀 / 钉钉）**、系统信息、审计日志、日志清理 |
| 迭代注意点 | 新增可改参数：加白名单 + 前端「系统设置」字段 + 读取处使用 `runtime_config.get_*`（不要在业务里直接读 `settings`） |

### M11 用户与权限

| 项 | 说明 |
| --- | --- |
| 职责 | 登录鉴权、角色权限、口令安全 |
| 迭代注意点 | 新增接口必须显式声明依赖（`require_operator/require_admin`）并写 `audit(...)`；接口级权限不做隐含继承 |

### M12 内置模拟站点（演示与自检基座）

| 项 | 说明 |
| --- | --- |
| 职责 | 提供零成本可验证的登录/取数/影刀登录 HTTP 目标：`/mock/login`、`/mock/home`、`/mock/api/check`、`/mock/api/orders`、`/mock/yingdao/login`，**假影刀云**（`/mock/yingdao/oapi/token|dispatch/...`），以及**假钉钉**（`/mock/dingtalk/v1.0/oauth2/accessToken`、`/gettoken`、`/robot/send`、`/topapi/message/corpconversation/asyncsend_v2`、`/v1.0/doc/workbooks/.../ranges/...`、`/mock/dingtalk/_messages`） |
| 迭代注意点 | 新增平台能力时优先扩展 mock 站点，让自检可离线跑通 |

### M13 智能助手（Agent / Skill）

| 项 | 说明 |
| --- | --- |
| 职责 | 把自然语言指令转换成平台已有能力调用：`daily_fetch`（运行取数管道）、`run_status`（任务状态）、`list_pipelines`（任务列表）、`data_query`（语义层查数/明细）、`bi_summary`（固定指标速览 + BI 下钻入口）、`daily_digest`（抓取日报）；执行仍走 `pipelines.run_pipeline`，Agent 不重复实现调度 |
| 迭代注意点 | 接 LangChain / WorkBuddy function calling 时只需替换 `agent_skills.match()`，保持返回 `(skill, params)` 契约；新增 Skill 用 `register(Skill(...))`；企业微信/飞书/钉钉机器人可复用同一套 `/api/agent/chat`；实时状态已改为 WebSocket `/ws/runs/{id}` 推送进度/日志尾，轮询仅作为断线回退 |

### M14 数据洞察 / 语义层 Text-to-SQL

| 项 | 说明 |
| --- | --- |
| 职责 | 把字段字典 `{table}_dict` 作为语义层，把业务语言（消耗/订单/GMV/库存、日期、店铺、计划）映射到物理字段；自然语言解析为受控的只读聚合 SQL，返回结构化 `chart` 卡片；同时提供表格浏览与数据血缘 |
| 迭代注意点 | 接大模型 function calling 时，把 `_date_range` / `_metric_of` / `_dimension_of` 换成 LLM 输出的同一份结构化参数即可；语义字典越完整，准确率越高；血缘当前取最近 10 次 Run 的 pipeline/source/worker/time，前端以「数据源接口 → 采集任务 → 执行节点 → 业务数据表」拓扑图呈现，后续可补代理 IP 与接口原始请求；图表可通过「保存为看板」沉淀到浏览器本地 `sp_insight_saved`，形成一次性分析 → 看板资产的闭环 |

### M15 组织架构与权限（动态工具发现）

| 项 | 说明 |
| --- | --- |
| 职责 | 用 `users.department` 与 `pipelines.app_tags` 做数据层/路由层硬隔离，不依赖 Prompt 约束：后端只把有权限的 Skill 与任务交给前端/大模型，执行前再校验一次 |
| 迭代注意点 | 当前部门是字符串白名单，后续可升级为真正的 `departments` 表 + 多对多授权；自然语言到标签的路由已前置到 `permissions.allowed_pipelines`，可替换为向量检索而不改变执行拦截 |

---

## 7. 已知限制与风险

| 类别 | 说明 | 缓解 |
| --- | --- | --- |
| 单中心 | 平台是单实例中心调度，进程重启会中断运行中任务（任务会保留为 running/失败） | 建议部署为服务 + 外部看护；Backlog 多实例 |
| 影刀流程 | 平台按应用 ID 调起影刀客户端，**流程代码以影刀客户端内为准**；节点必须登录影刀且流程前置条件满足 | 在影刀侧维护流程；README 已写明 |
| 风控 | 自动登录可能触发目标站点风控 | 内置 10 分钟限流、通道降级、可关闭自动重登、可选人工通道 |
| 敏感信息 | 部分影刀流程内部硬编码了 Cookie / 钉钉密钥 | 建议改造为平台账号注入 + 通知通道 |
| 数据库差异 | 不同数据库方言/驱动差异（分页、schema、时间类型） | 只读保护 + 统一 `db_executor` 适配；新库类型需补 `DRIVER_HINT` 与自检 |
| 远程节点 | Agent 端命令构造与平台端保持一致，模板改动必须同步两处 | 修改 `_format_command` 时同步 `worker_agent._build_command` |
| 日志占用 | 长跑脚本日志会累积 | `POST /api/runs/cleanup` + `POST /api/system/cleanup-logs` |

---

## 8. 迭代落地检查清单（每个需求都走一遍）

1. **定位**：属于哪个模块（M1–M12）？是否需要新模块（若是，本文档新增一节）。
2. **数据**：是否需要新字段/新表（只增；启动自动迁移；同步第 4 章）。
3. **领域逻辑**：写在 `services/*`，不要写进 router。
4. **接口**：`routers/*` 加端点，标注权限依赖（`require_operator/require_admin`）+ `audit(...)`；同步更新接口文档。
5. **前端**：页面放 `frontend-legacy/js/pages/*`，接 `api.get/post/put/del`；新增页面要登记到 `app.js` 的 `NAV`；跑 `python scripts/tools/check_js.py`。
6. **自检**：在合适的 `scripts/tools/*_test.py` 增加 `check(...)`（能离线跑就用内置 mock 站点）；必要时新增自检脚本并在 README 登记。
7. **兼容**：接口字段只增不改；废弃路径保留 alias（如前端 `/datasources` → `/databases`）。
8. **文档**：更新本文档第 3/7 章 + README 对应章节。
9. **回归**：至少跑 `smoke_test` + 受影响模块的自检 + `check_js`；涉及登录/预检必跑 `login_chain_test`。
10. **状态**：把功能从 🔶/🔑 提升为 ✅ 时，写明验证方式（功能状态表已省略）。

---

---

## 附：脱敏版省略的内容

为便于公开分享，本版本省略了以下内部信息，可按需在你的私有仓库中补全：

- 数据模型与数据表字段清单
- 逐接口的请求/响应示例（运行时可用 `/docs` 查看 OpenAPI）
- 迭代功能状态表与自检通过项统计
- 版本变更记录
