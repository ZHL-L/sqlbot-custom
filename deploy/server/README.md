# SQLBot 二开版：单服务器部署

首版发布范围和验证记录见 [首版服务器试运行](../../docs/server-trial-v1.md)。

状态：部署准备文件，尚未在 Linux Docker 中构建或启动验收。不能将静态检查通过视为部署成功。
支持全新安装和已有实例迁移。本地 Windows 启动方式不变。全新安装无需迁移本地数据库，按下面的首次安装流程配置。

## 结构与前提

- PostgreSQL 17 + pgvector 独立容器，数据库使用 Compose 命名卷。
- `sqlbot` 从本仓库源码构建，包含前端生产文件、Python 后端、MCP 和 g2-ssr。Supervisor 管理三个进程，网页一名 worker；图表与 MCP 同容器确保私有图片文件路径一致。
- `wecom` 独立容器，共享 sqlbot 网络空间，通过 localhost:8001 访问 MCP，维持现有客户端对明文 HTTP 的限制；不开放公网 MCP 端口。
- 当前缓存使用 memory，不额外部署 Redis。
- 不需要服务器安装 Conda、PyCharm 或本地 Node。辅助检查/恢复脚本需要 Python 3.9+；本地备份用项目 Conda Python。
- 使用 Docker Compose 2.30+：`env_file.format: raw` 防止密码中的 `$` 被替换，原样填写，不加外围引号。不使用宝塔旧版 docker-compose 插件解析这些文件。
- 默认只映射宿主机 127.0.0.1:8000，供同机宝塔反向代理。内网直连测试时，将 `.env` 中 WEB_BIND_IP 改为服务器真实内网 IP。数据库、MCP、图表端口不向宿主机发布。
- 起步按 x86_64 Linux 验证。上游基础镜像含数据库驱动原生库，若服务器是 ARM，需要先验证对应架构镜像与驱动，不强行套用。

## 1. 获取准备好的源码

先在本地完成测试、提交和推送（当前新修改不会自动推送）。服务器从公司授权的私有仓库拉取指定提交，保留原项目 LICENSE。不要将个人访问令牌写进 Git URL 或脚本。

```bash
git clone --branch main https://github.com/ZHL-L/sqlbot-custom.git
cd sqlbot-custom/deploy/server
uname -m
docker version
docker compose version
free -h
df -h
```

构建需要访问 Docker 镜像仓库、npm、PyPI/TestPyPI、PyTorch wheel 源；业务接口可达不代表构建依赖源可达。如果服务器不能下载依赖，在另一台 Linux Docker 构建机构建并用 `docker image save/load` 传输镜像。

## 2. 填配置（不提交 Git）

以下命令在 `deploy/server` 内执行，仅首次创建；已存在配置时不要覆盖：

```bash
umask 077
mkdir -p config backups
cp -n .env.example .env
cp -n postgres.env.example config/postgres.env
cp -n sqlbot.env.example config/sqlbot.env
cp -n wecom.env.example config/wecom.env
```

- `postgres.env`：新服务器数据库用户名、库名和新随机密码；不需要与 Windows PostgreSQL 密码一致。初始化后不要只改密码文件，已创建数据库的密码不会自动改变。
- `sqlbot.env`：全新安装生成并保存两个独立的至少 32 字符随机密钥（SECRET_KEY、WECOM_SCOPE_KEY）；迁移才从本机 `.env` 安全转移原值；设置实际网页地址及 CORS。迁移现有模型、数据源配置后仍须实测能否解密并访问。
- `wecom.env`：从 `.env.wecom` 转移机器人、自建应用凭证、SQLBot 服务账号密码及工作空间/数据源/模型 ID。WECOM_SCOPE_KEY 必须和后端相同。不要把示例 ID 当作实际 ID。
- `.env`：设置唯一 RELEASE_TAG，如 `trial-20261013-1`，SOURCE_REVISION 填 `git rev-parse HEAD` 的完整输出；同一个发布标签不要覆盖成另一版镜像。
- 不将整个本地 `.env` 直接复制到服务器：Windows 路径、localhost 数据库地址、开发端口不适用。全新安装在网页重新配置授权；迁移沿用恢复的授权记录。不要重新导入过期 JSON 授权名单。
- 企微自建应用若配置了可信 IP，核对服务器出口 IP。不要在日志或聊天中发送 Secret。

```bash
python3 check_config.py
docker compose config --quiet
docker compose build sqlbot
```

首版默认仅构建现代浏览器前端，减少小内存服务器构建负担；已在本地通过同配置构建。若确需旧浏览器兼容包，构建时追加 `--build-arg SQLBOT_MODERN_BUILD=0`，需额外验证兼容性与内存。

构建目前沿用上游两种基础镜像的 latest 标签，后端也尚无已提交的 uv.lock。首个试运行镜像需要实际验收后固定：记录 `docker image inspect` 的 ID/RepoDigests，把生成的 `/opt/sqlbot/app/uv.lock` 导出保存，后续再固定基础镜像 digest 和后端锁文件。不能保证在不同日期重新构建会得到完全相同的依赖。

### 后端增量构建（2026-10-21）

后端先单独复制 `backend/pyproject.toml`，安装第三方依赖并生成 `uv.lock`；再复制业务代码，使用 `uv sync --frozen` 安装项目本身。只修改 Python 业务代码时，第一步应显示 `CACHED`，第二步沿用已安装的依赖和锁文件，不再重新解析全部依赖。uv 下载缓存也通过 BuildKit 缓存挂载保留，修改依赖后可复用仍适用的下载。开发机未跟踪的 `backend/uv.lock` 已从构建上下文排除，避免覆盖镜像依赖层生成的锁；以后正式提交锁文件时需要同步调整此规则及 Dockerfile。

首次切换到这版 Dockerfile 需要建立新的依赖层缓存，仍可能较慢；新服务器、更换构建器、清理缓存、修改依赖或更新基础镜像也可能触发重新安装。不要用 `--no-cache` 进行日常更新。此优化不解决依赖源网络不可达问题，也不保证冷构建使用的依赖版本与旧镜像完全一致。

在服务器仓库根目录拉取代码后构建，使用纯文本日志便于定位具体卡在哪一步：

```bash
git pull --ff-only origin main
cd deploy/server
docker compose --progress plain build sqlbot
```

构建完成后按下方维护流程更新容器；构建本身不会替换正在运行的服务。已启用企微时，更新 sqlbot 容器前先停止 wecom，待 sqlbot 健康后再重新创建 wecom。仅修改后端代码无需重新构建 wecom 或 PostgreSQL。

## 全新安装（推荐用于独立测试）

完成上面的配置和构建后，直接启动，不需要本地备份：

```bash
docker compose up -d --wait postgres sqlbot
docker compose logs --tail=100 sqlbot
```

首次启动自动创建 SQLBot 自身的数据库表和默认管理员。登录 admin 后修改密码，在网页完成：

1. 配置模型和金蝶 SQL Server 数据源，同步业务表，填写/导入备注、表关联及需要的术语、SQL 示例。
2. 打开“销售组织权限”，选择当前工作空间的金蝶数据源并确认，再添加成员、绑定网页账号和授权机构。初始化不自动授予任何成员权限，admin 问数也需配置成员授权。
3. 新建对话进行验证。配置保存后生效，无需重启；未完成销售权限初始化时查询拒绝执行，管理员仍可管理数据源和备注。

仅测试网页时不需要真实企微凭据，也不启动机器人；`check_config.py` 默认只检查 PostgreSQL 和网页配置。需要企微时，填写 `config/wecom.env`（数据源、模型、空间 ID 使用新实例实际值），执行 `python3 check_config.py --with-bot`，再执行 `docker compose --profile bot build wecom` 并按第 5 节启动。两个服务的 WECOM_SCOPE_KEY 必须一致。

全新安装到此跳过第 3、4 节，继续第 5 节的网页验收。已有实例迁移才需要以下备份与恢复流程。

## 3. Windows 上制作迁移包

先停止机器人（运行它的 Terminal 中 Ctrl+C；后台启动的实例也须停止），停止网页/MCP/图表服务，但保留 PostgreSQL。停止写入期间暂不接受领导测试。不要同时运行本机和服务器的同一个机器人。

在项目根目录的 PowerShell 中执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-local.ps1
& 'D:\minaconda\envs\sqlbot1\python.exe' .\deploy\server\backup_local.py --quiesced --output .\data\deployment-backup-20261008
```

`--quiesced` 是操作者确认已经停止所有应用写入，脚本不会自动强杀服务。输出目录必须不存在；每次备份换新目录。若使用了非默认上传/图片目录或自定义 SQLBOT_DB_URL、机器人状态路径，先调整迁移映射再备份。

迁移包包含：

- `sqlbot.dump`：PostgreSQL 逻辑备份，账号、备注/术语、模型配置、数据源配置、权限、会话、审计等数据库内容。
- `files.zip`：本地 data/excel、file、images、wecom 的文件；机器人默认 SQLite 状态映射到服务器 runtime/bot，其余服务端状态映射到 runtime/data/wecom。
- `manifest.json`：校验和、源码提交及是否有未提交改动。

不包含 `.env`/`.env.wecom`；密钥单独安全转移。迁移包含业务数据和加密凭证，仍属敏感文件，只传给主管，不上传 GitHub。不要拷贝 D:\pgsql\data 原始目录到 Linux。

把完整迁移目录传到服务器本目录 `backups/initial/`，保留 Windows 原数据库和原备份。可以先做一次试迁移；正式切换前停写再做一次最终备份，恢复到新的空实例，避免试运行期间双方数据分叉。

## 4. 先恢复，再启动网页

```bash
docker compose up -d --wait postgres
python3 restore.py backups/initial
docker compose up -d --wait sqlbot
docker compose ps
docker compose logs --tail=100 sqlbot
```

恢复脚本校验文件哈希、拒绝已有业务表或 runtime 文件，使用事务恢复数据库，不执行清库。若中途失败，不盲目重复运行或删除卷：先保留日志和失败状态，请维护者检查。以上恢复步骤仅适用于迁移；全新安装跳过恢复，启动后在网页配置即可。

数据库存放在 `sqlbot-custom_postgres-data` 命名卷；持久文件在本目录 runtime。重建镜像不删除这些数据。**不要运行 `docker compose down -v`**。

## 5. 网页与企微验收

先在浏览器登录，检查备注、成员账号、网页绑定、11 家组织及授权范围。仅服务器本机可通过默认 localhost 地址访问；内网测试需要配置 WEB_BIND_IP，或宝塔反向代理到 http://127.0.0.1:8000。

宝塔使用独立站点/子域名的根路径代理，开启 HTTPS 时同步修改网页地址配置。SSE 流式回复应关闭代理缓冲并设置足够的读取超时（如 300 秒），保留 Host / X-Forwarded-Proto；不使用 `/sqlbot/` 子路径安装。管理员密码沿用恢复数据库中的账号密码。

本机机器人确认已停后，先只做连通性检查，不接收企微消息：

```bash
docker compose --profile bot run --rm wecom --check-config
docker compose --profile bot run --rm wecom --check-mcp
docker compose --profile bot up -d wecom
docker compose logs --tail=50 wecom
```

验收清单：

1. 管理员能看到原有配置；普通成员不能进入权限管理。
2. 同一成员网页和企微查询获准组织均成功，金额与本地口径一致，图表中文可读。
3. 查询未授权组织、Tanya 等未授权业务员得到友好提示，不是 0 或空图。
4. 企微记录归属绑定的本人网页账号，不能看到其他人的记录。
5. 修改组织权限后两端立即按新范围执行，旧历史不越权。
6. `docker compose --profile bot restart` 后配置、文件和权限仍存在，机器人重新认证。

## 6. 日常维护和回退

- 看状态：`docker compose --profile bot ps`；看日志：`docker compose logs --tail=100 sqlbot wecom`。
- 停止：`docker compose --profile bot stop`；继续：`docker compose --profile bot up -d`。不要因停止而删卷。
- 更新前：安排停写，停止 wecom/sqlbot，保留 postgres；用 `docker compose exec -T postgres pg_dump -U sqlbot -d sqlbot -Fc --no-owner --no-acl > backups/pre-update.dump` 备份（用户名/库名按实际配置），同时备份 runtime 和受保护配置。此重定向命令用于 Ubuntu Bash，不用于 Windows PowerShell 二进制备份。
- 从私有仓库取已验收提交，用新 RELEASE_TAG 构建；再次通过 config/check 后先启动 sqlbot，再启动 wecom。
- sqlbot 被重新创建时，机器人共享的网络空间也需要更新。维护窗口先 `docker compose --profile bot stop wecom`，更新 sqlbot 后执行 `docker compose --profile bot up -d --force-recreate wecom`，不单独沿用旧机器人容器。
- 保存每版两个应用镜像，例如 `docker image save -o backups/trial-images.tar sqlbot-custom:trial-20261013-1 sqlbot-wecom:trial-20261013-1`；同时记录 PostgreSQL 镜像实际 digest，备份不能只存在服务器同一块盘。
- 仅代码变化且数据库向后兼容，才可换回旧标签启动。有数据库迁移时，优先在新的隔离实例恢复升级前数据库和文件并验证，不能只回退镜像或将旧备份强行覆盖现库。
- 若试运行失败，停止服务器机器人，确认断开后再启动保留的本机机器人。本机数据库不会自动包含服务器试运行期间的新记录/配置，需要明确以哪一份为准。

参考：[Compose 启动顺序](https://docs.docker.com/compose/how-tos/startup-order/)、[服务与 raw env_file](https://docs.docker.com/reference/compose-file/services/)。
