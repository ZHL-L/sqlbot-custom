# Windows 本地开发

本项目在 Windows 上使用 Conda 管理 Python 3.11 环境，并用项目目录中的便携版 Node.js 20 运行前端和 g2-ssr。便携版 Node 位于 `.tools/node20`，不会修改系统 Node，也不会提交到 Git。

## 1. PyCharm 解释器

在 **Settings → Python → Interpreter → Add Interpreter → Add Local Interpreter → Existing** 中直接选择：

```text
D:\minaconda\envs\sqlbot1\python.exe
```

不需要让 PyCharm 读取 Conda 环境列表。这样可以避开部分 PyCharm 版本读取 `envs_dirs` 时的错误，但项目仍然使用 Conda 环境。

## 2. 首次准备依赖

在仓库根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup-local.ps1
```

脚本会：

1. 检查 Python 3.11；
2. 把 SQLBot 后端依赖安装到 `sqlbot1`；
3. 下载项目专用 Node.js 20；
4. 安装前端和 g2-ssr 依赖。

如果依赖文件发生变化，可以重新同步：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup-local.ps1 -RefreshDependencies
```

## 3. 启动开发环境

```powershell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1
```

启动后的服务：

| 服务 | 地址 | 用途 |
| --- | --- | --- |
| PostgreSQL | `127.0.0.1:5432` | SQLBot 系统数据库 |
| g2-ssr | `http://localhost:3000` | MCP 图表图片渲染 |
| Web API | `http://localhost:8000` | SQLBot 后端与构建版网页 |
| MCP | `http://localhost:8001/mcp` | MCP SSE 服务 |
| Vite | `http://localhost:16173` | 前端开发与热更新 |

只重启 Python 后端与 MCP：

```powershell
.\start-local.ps1 -RestartBackend
```

重启全部开发服务：

```powershell
.\start-local.ps1 -RestartAll
```

运行日志位于仓库根目录的 `logs` 文件夹。该文件夹不会提交到 Git。

这些服务由启动脚本放到后台运行，关闭启动终端不会停止服务。停止前端、后端、MCP 和图表服务：

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-local.ps1
```

连同本地 PostgreSQL 一起正常停止：

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-local.ps1 -StopPostgres
```

添加 `-WhatIf` 可先查看将停止的进程，不实际停止。脚本先检查监听端口及对应启动命令，遇到不匹配的进程会拒绝操作。
企微接入进程在另一个终端前台运行，需要在那个终端按 `Ctrl+C` 停止。

## 4. 本机配置

本机数据库密码、密钥和路径保存在根目录 `.env`。该文件不会提交到 Git。部署服务器时应单独创建生产环境 `.env`，不要复制个人开发密钥。

可以通过环境变量或命令参数覆盖默认路径：

```powershell
$env:SQLBOT_PYTHON = 'D:\minaconda\envs\sqlbot1\python.exe'
$env:SQLBOT_NODE = 'D:\path\to\node.exe'
$env:SQLBOT_PG_HOME = 'D:\pgsql'
```

## 5. 企业微信机器人入口

网页端和 MCP 验收后，可以单独启动企微长连接接入进程。配置、启动和测试步骤见 [企业微信机器人本地接入](wecom-local.md)。
