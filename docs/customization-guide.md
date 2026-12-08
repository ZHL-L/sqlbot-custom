# 二开文件导读与领导验收安排

核对日期：2026-10-09。分支：`mcp/local-mcp`。官方仓库：dataease/SQLBot；私人仓库：ZHL-L/sqlbot-custom。
对比基线：本地 `upstream/main` 的 `311e01ce355445d6caff9b0f1b632ff0f88279c0`，也是当前分支与官方的共同祖先。本次未联网更新官方引用，因此不代表与今天官方最新版本对比。
对比范围包含当前已跟踪文件的未提交修改。另有未跟踪的验收文档，单独列出。运行产物、依赖、真实配置不算新增源码。
首版发布整理于 2026-10-13，发布入口为 `main`。本文早期比较基线为 `20d8e4f1`；部署时以 `git rev-parse HEAD` 记录实际版本。首版包含业务口径集中管理和关联图整理，不包含问数测试台。

## 1. 先认识新增模块

| 路径 | 负责什么 | 阅读优先级 |
|---|---|---|
| `frontend/src/views/system/sales-access/index.vue` | 管理员配置成员、双端入口和组织权限的页面 | 第一 |
| `backend/apps/sales/` | 双端共用权限、账号绑定、会话保护、友好提示及授权审计 | 第一 |
| `backend/apps/mcp/sales_access.py` | 销售权限上下文、异常及部分早期兼容逻辑 | 第二 |
| `backend/apps/mcp/sales_dataset.py` | 真实表 SQL 的组织权限约束与校验；业务口径由网页备注等配置提供 | 第二，业务正确性的重点 |
| `backend/apps/mcp/sales_gateway.py` | 企微委托请求签名、校验及兼容逻辑 | 第二 |
| `integrations/wecom/` | 接收企微消息，确认身份，调用 MCP，发送文字和图片 | 第二 |
| `backend/alembic/versions/073_unified_sales_access.py` | 数据库表结构迁移 | 第三 |
| `g2-ssr/charts/readable.js` | 图表可读性处理 | 第三 |
| `deploy/server/` | Docker 构建、配置、备份恢复及健康检查 | 部署前必读 |
| 根目录五个 PowerShell 脚本 | Windows 本地安装、启动、停止和企微接入 | 日常使用 |
| 新增 `tests/` 文件 | 功能回归，包含权限隔离和拒绝路径 | 随模块阅读 |
| `backend/common/utils/sqlserver_probe.py` | SQL Server 连接探测 | 排查数据源时阅读 |

注意：`backend/apps/mcp/`、`frontend/`、`tests/`、`g2-ssr/` 等目录官方本来就有，只是新增或修改了其中部分文件。不是整个目录都是我们写的。

## 2. 权限模块逐文件读

1. `api.py`：GET/PUT 接口、管理员限制、请求模型和网页账号校验。
2. `policy.py`：授权保存、版本冲突、组织范围、会话归属、权限版本与历史提醒标记。
3. `tables.py`：配置表、成员表、会话绑定表、审计表，以及组织选择目录。实际记录存在 PostgreSQL，Python 文件只是结构定义。
4. `guards.py`：网页问数和历史结果访问检查，避免撤权后继续读旧结果。
5. `conversations.py`：企微会话归属本人账号、账号状态与工作空间检查、旧记录迁移。
6. `notices.py`：把权限拒绝转换成用户看得懂的说明。
7. `employees.py`：识别指定业务员并核对组织权限，避免无权限被误报为业绩 0。
8. `bootstrap.py`：首次初始化时从旧授权配置导入；日常授权以网页管理和数据库为准，不再靠修改旧 JSON 名单维护。
9. `__init__.py`：Python 包标记，暂时无需深究。

## 3. 企微模块逐文件读

| 文件 | 作用 |
|---|---|
| `__main__.py` | `python -m integrations.wecom` 入口，命令行检查、日志、连接生命周期 |
| `config.py` | 加载和校验配置；不要把真实配置提交到 Git |
| `bot.py` | 消息处理总流程：身份、命令、查询、回复与错误提示 |
| `identity.py` | 将回调身份转换成用于授权的通讯录 userid |
| `mcp_client.py` | 连接 SQLBot MCP，调用工具、发起问数 |
| `sales.py` | 企微销售授权请求和权限提示相关处理 |
| `state.py` | 本地 SQLite 保存当前会话映射、消息去重；不是完整问答数据库 |
| `formatting.py` | 将查询结果排成企微可读文字 |
| `images.py` | 图表读取、上传和图片发送 |
| `diagnostics.py` | 将连接等错误转换为排查建议 |
| `requirements.txt` | 企微接入程序依赖 |
| `assets/chart-check.png` | 图片发送测试素材 |

## 4. 不要只看新增文件

功能还接入了官方已有文件，必须沿调用链读：

- 权限管理：前端权限页 → `backend/apps/sales/api.py` → `policy.py` → PostgreSQL。
- 网页问数：`backend/apps/chat/api/chat.py` → `guards.py` → `backend/apps/chat/task/llm.py` → `backend/apps/db/db.py` → 受限销售查询。
- 企微问数：`integrations/wecom/bot.py` → `identity.py` → `mcp_client.py` → `backend/apps/mcp/mcp.py` → 统一权限和受限销售查询。
- 历史提示：`frontend/src/views/chat/index.vue` → `/chat/list-with-status` → `backend/apps/chat/curd/chat.py` → `guards.py`；`ChatListContainer.vue` 展示提示。“知道了”只保存浏览器收起状态，不参与授权。
- 图表：`g2-ssr/app.js` → `g2-ssr/charts/readable.js` → 企微 `images.py`。

建议每次只跟一个真实操作：保存授权、一次正常查询、一次拒绝、一次查看历史。读代码时写下“输入是什么、输出是什么、谁调用它”，暂时不必通读模型调用全部代码。

## 5. 领导回来后的测试顺序

### 先在当前本地环境做业务验收

你负责操作和记录，领导负责确认口径与对照金额。先准备领导的普通网页账号、正确通讯录 userid、绑定关系和明确的授权组织；不要用 admin 代替普通用户测试。不要为方便默认给全部组织。

网页使用你的电脑实际内网地址（例如 `http://你的内网IP:8000`），不能在领导电脑里用 localhost。确认服务监听、端口放行和页面可达。企微通过正在运行的唯一机器人实例测试，不要求领导手机与电脑在同一局域网，但你的电脑必须在线且能访问企微、金蝶和模型。

| 顺序 | 测试 | 判定依据 |
|---|---|---|
| 1 | 领导两端身份和授权核对 | 同一人、同一组织范围、绑定正确 |
| 2 | 一个获准组织的固定时间段业绩 | 与领导确认的金蝶报表或已核实 SQL 对照，不以另一端回答作为唯一依据 |
| 3 | 获准业务员、Top 10、月趋势 | 金额和拆分口径一致；图表名称、单位、标签可读 |
| 4 | 未授权组织和业务员 | 明确拒绝，不泄露数据，不用 0 冒充无权限 |
| 5 | 跨组织拆分订单 | 只计授权组织对应的明细及金额，不按整单扩大范围 |
| 6 | 本人双端历史、另一测试账号隔离 | 本人绑定记录可见；不能读他人记录 |
| 7 | 缩小权限、关闭单端、停用成员 | 当前权限生效；旧结果访问受限，其他正常入口按配置工作 |
| 8 | 历史提示“知道了” | 点击后刷新保持收起；权限再次变更后重新加载列表再次提示；旧结果仍不可读 |
| 9 | 重启后复测 | 成员配置、备注、绑定保留，两端正常查询 |

涉及改权限的用例，优先使用专用测试成员和可丢弃会话。恢复原组织范围也不会自动恢复旧会话的权限版本。已经发到企微的消息不能因撤权而远程收回。

每项分别记录网页/企微结果、问题、固定时间区间、对照依据、截图或排查编号；失败项修复后复测。未知口径或没有对照样例应记“待确认/阻塞”，不能记通过。详细步骤使用 `docs/dual-entry-acceptance.md`。

### 再做服务器部署验收

1. 本地验收后提交推送，记录发布提交号；服务器检出同一提交。
2. 领导确认服务器架构、Docker/Compose 版本、磁盘及网络，按 `deploy/server/README.md` 构建镜像。不是重新照搬 Windows 启动脚本。
3. 单独安全提供真实配置和数据库/文件迁移包；不上传 GitHub。
4. 先恢复数据并验证服务器网页：登录、备注、数据源、模型、权限、历史归属和一个获准查询。
5. 检查服务器出口可信 IP，停止本地机器人，再启动服务器机器人，避免同一 Bot ID 双实例争抢连接。
6. 两端重复正常查询、越权拒绝、图表与记录归属测试；再测容器重启后数据保留。
7. 记录镜像版本、备份位置、恢复步骤和遗留问题。Linux Docker 尚未完成实际部署验收，本地通过不替代此项。

## 6. 本地目录不要混淆

- `logs/`：运行日志；`data/`：运行文件及状态；`.env`、`.env.wecom`：真实配置。这些不是应提交的源码，也不要在聊天中粘贴完整内容。
- `frontend/node_modules/`、`.venv/`、`.tools/`：依赖或工具，不是二开业务代码。
- `frontend/dist/`：8000 网页入口使用的构建产物；`frontend/dist-recovery/`：本次独立构建的临时产物，当前未跟踪，不能当源码一起提交。
- 网页日常改代码可使用 16173 开发入口；8000 需要更新构建产物。后续先在独立目录构建成功，再更新资源，禁止直接清空运行中的 dist。

## 7. Git 完整差异清单

以下清单由本次 Git 对比生成。A 为相对官方基线新增，M 为修改已有文件。

已跟踪范围：新增 69 个文件，修改 22 个文件。

### 新增文件

- `.env.wecom.example`
- `backend/alembic/versions/073_unified_sales_access.py`
- `backend/apps/mcp/sales_access.py`
- `backend/apps/mcp/sales_dataset.py`
- `backend/apps/mcp/sales_gateway.py`
- `backend/apps/sales/__init__.py`
- `backend/apps/sales/api.py`
- `backend/apps/sales/bootstrap.py`
- `backend/apps/sales/conversations.py`
- `backend/apps/sales/employees.py`
- `backend/apps/sales/guards.py`
- `backend/apps/sales/notices.py`
- `backend/apps/sales/policy.py`
- `backend/apps/sales/tables.py`
- `backend/common/utils/sqlserver_probe.py`
- `deploy/server/.env.example`
- `deploy/server/Dockerfile`
- `deploy/server/Dockerfile.wecom`
- `deploy/server/README.md`
- `deploy/server/backup_local.py`
- `deploy/server/check_config.py`
- `deploy/server/compose.yaml`
- `deploy/server/healthcheck.py`
- `deploy/server/postgres.env.example`
- `deploy/server/restore.py`
- `deploy/server/sqlbot.env.example`
- `deploy/server/supervisord.conf`
- `deploy/server/wecom.env.example`
- `docs/development-local.md`
- `docs/unified-sales-access.md`
- `docs/wecom-local.md`
- `docs/wecom-sales-access.example.json`
- `docs/wecom-sales-access.md`
- `frontend/src/views/system/sales-access/index.vue`
- `g2-ssr/charts/readable.js`
- `g2-ssr/charts/readable.test.js`
- `integrations/__init__.py`
- `integrations/wecom/__init__.py`
- `integrations/wecom/__main__.py`
- `integrations/wecom/assets/chart-check.png`
- `integrations/wecom/bot.py`
- `integrations/wecom/config.py`
- `integrations/wecom/diagnostics.py`
- `integrations/wecom/formatting.py`
- `integrations/wecom/identity.py`
- `integrations/wecom/images.py`
- `integrations/wecom/mcp_client.py`
- `integrations/wecom/requirements.txt`
- `integrations/wecom/sales.py`
- `integrations/wecom/state.py`
- `setup-local.ps1`
- `setup-wecom.ps1`
- `start-local.ps1`
- `start-wecom.ps1`
- `stop-local.ps1`
- `tests/test_sales_access.py`
- `tests/test_sales_employees.py`
- `tests/test_sales_enforcement.py`
- `tests/test_sales_notices.py`
- `tests/test_server_deployment.py`
- `tests/test_sqlserver_probe.py`
- `tests/test_system_log_timezone.py`
- `tests/test_unified_sales.py`
- `tests/test_unified_sales_web.py`
- `tests/test_wecom_bridge.py`
- `tests/test_wecom_identity.py`
- `tests/test_wecom_images.py`
- `tests/test_wecom_protocol.py`
- `tests/test_wecom_sales.py`

### 修改的官方文件

- `.dockerignore`
- `.gitignore`
- `backend/apps/api.py`
- `backend/apps/chat/api/chat.py`
- `backend/apps/chat/curd/chat.py`
- `backend/apps/chat/models/chat_model.py`
- `backend/apps/chat/task/llm.py`
- `backend/apps/dashboard/crud/dashboard_service.py`
- `backend/apps/db/db.py`
- `backend/apps/mcp/mcp.py`
- `backend/common/audit/models/log_model.py`
- `backend/common/core/config.py`
- `backend/main.py`
- `frontend/src/api/chat.ts`
- `frontend/src/router/index.ts`
- `frontend/src/views/chat/ChatListContainer.vue`
- `frontend/src/views/chat/ErrorInfo.vue`
- `frontend/src/views/chat/answer/ChartAnswer.vue`
- `frontend/src/views/chat/index.vue`
- `frontend/vite.config.ts`
- `g2-ssr/app.js`
- `g2-ssr/package.json`

### 另计的未跟踪文档

- `docs/dual-entry-acceptance.md`
- `docs/customization-guide.md`（本文）

临时构建目录不计入源码数量。这里的文件数不表示测试通过数，也不表示全部已推送。
