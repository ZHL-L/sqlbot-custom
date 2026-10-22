# 企业微信机器人本地接入

## 当前范围

本模块放在 `integrations/wecom`，作为独立 Python 进程运行，使用企业微信 **智能机器人 → API 模式 → 使用长连接**。
网页端继续访问 SQLBot；机器人通过 MCP 的 `access_token`、`mcp_start`、`mcp_question` 查询同一套 SQLBot。
这一阶段支持文字提问、文字结果、图表图片、连续追问和重置对话，不返回文件附件。
默认请求 SQLBot 生成图表，接入程序下载图片后，通过企微长连接上传临时素材，再用 `media_id` 回复独立图片消息；无需向企微暴露本地图片 URL。文字继续使用流式回复。
上传协议按[企微官方 Node SDK 的 uploadMedia / replyMedia 实现](https://github.com/WecomTeam/aibot-node-sdk/blob/main/src/client.ts)对接，仍使用现有 Python SDK 的公开 `reply` 方法发送。
表格类型没有图表图片，仍正常返回文字。图片生成、下载或发送失败时保留文字结果，不重新执行业务查询。

接口依据：[企微官方 Python SDK](https://github.com/WecomTeam/wecom-aibot-python-sdk)。SDK 固定为 `1.0.1`，MCP 客户端按本地验证的 `1.30.0` 固定。

## 1. 准备配置

在项目根目录的 PowerShell / PyCharm Terminal 执行一次：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup-wecom.ps1
```

脚本沿用 `D:\minaconda\envs\sqlbot1\python.exe`，把两个企微附加依赖装到 `.tools/wecom-sdk`，并创建 `.env.wecom`（已有文件不会覆盖）。
它依赖已经完成的 `setup-local.ps1`。其他解释器通过 `-PythonPath` 指定。

在 PyCharm 中打开项目根目录 `.env.wecom`，填写：

| 配置 | 填写内容 |
| --- | --- |
| `WECOM_BOT_ID` | 企微机器人配置页的 Bot ID |
| `WECOM_BOT_SECRET` | 同一页面的 Secret |
| `WECOM_IDENTITY_MODE` | 默认 `callback` 比较回调原始 ID；`directory` 先转换为通讯录账号 |
| `WECOM_CORP_ID` / `WECOM_APP_SECRET` | `directory` 模式填写企业 ID 和同一企业的自建应用 Secret |
| `WECOM_ALLOWED_USERS` | 与身份模式对应的测试成员 userid，多个用英文逗号分隔；不是显示姓名 |
| `SQLBOT_MCP_USERNAME` | SQLBot 登录账号 |
| `SQLBOT_MCP_PASSWORD` | 该账号的原始登录密码；含特殊字符可使用单引号包住 |
| `SQLBOT_MCP_WORKSPACE_ID` | 本机已测试的默认工作空间为 `1` |
| `SQLBOT_MCP_DATASOURCE_ID` | 本机已测试的 Kingdee 数据源为 `1` |
| `SQLBOT_MCP_MODEL_ID` | 本机之前测试的 DeepSeek 模型为 `7508044420885778432`，修改模型后需要更新 |

`.env.wecom`、`.tools` 和 `data` 已被 Git 忽略，不把密钥填进示例文件或聊天消息。
程序只加载 `.env.wecom`，不会自动读取 SQLBot 根 `.env` 中的管理员密码。操作系统环境变量优先。

第一版的测试成员共用所配置 SQLBot 账号的数据权限；会话隔离不等于每人拥有独立的数据权限。
默认 `callback` 模式使用机器人回调的原始 ID；单聊发送“我的ID”或 `/whoami` 可查看，原样填入 `WECOM_ALLOWED_USERS`（保留大小写）。该 ID 可能是加密值，不能直接用通讯录账号替换。批量使用通讯录账号请配置下面的 `directory` 模式。
“我的ID”只返回发送者自身的标识，不授予查询权限、不调用 MCP。修改 `.env.wecom` 后，须在 PyCharm Terminal 中运行机器人的那个标签页按 `Ctrl+C`，并重新运行 `start-wecom.ps1` 才会生效。
建议使用仅能访问目标数据源的 SQLBot 专用账号。正式开放给更多员工前，需要按实际权限设计账号映射。
默认只允许单聊，群聊还必须列入 `WECOM_ALLOWED_GROUPS`；群内回复会被其他群成员看到。

### 1.1 用通讯录账号批量管理测试成员

依据[企微官方：自建应用与智能机器人的对接](https://developer.work.weixin.qq.com/document/path/101521)，使用同一企业自建应用的 access_token 调用 `POST /cgi-bin/batch/openuserid_to_userid`，将机器人收到的加密 userid 转成通讯录 userid。成员须在自建应用的可见范围内。这里不使用通讯录同步 Secret，也不使用机器人 Secret 换取应用 token。

1. 企微管理后台打开已有自建应用，将测试成员/部门加入可见范围。
2. 在“我的企业”获取企业 ID，在该自建应用详情获取 Secret，**仅填入本机 `.env.wecom`**。
3. 编辑以下配置，修改已有键值，不要追加重复键。名单填实际需要授权的账号，可从 `user/list_id` 返回结果中筛选并用英文逗号拼接，无须这些成员逐个发送“我的ID”。

```dotenv
WECOM_IDENTITY_MODE=directory
WECOM_CORP_ID=你的企业ID
WECOM_APP_SECRET=你的自建应用Secret
WECOM_ALLOWED_USERS=emilly.yu,另一个需要授权的账号
```

不要修改现有 `WECOM_BOT_ID`、`WECOM_BOT_SECRET` 和 SQLBot 配置。若管理员已设置应用可信 IP，请确保运行接入程序的网络出口 IP 被允许；迁移服务器时需核对服务器出口 IP。

4. 使用你已经取得的一名成员的机器人加密 ID，验证转换。下面的 `wo...` 必须替换为完整实际值；只需选一名用于联调，不需要收集全部成员的加密 ID。

```powershell
powershell -ExecutionPolicy Bypass -File .\start-wecom.ps1 -CheckConfig
powershell -ExecutionPolicy Bypass -File .\start-wecom.ps1 -CheckIdentity -CallbackUserId 'wo...'
```

`CheckIdentity` 调用真实企微身份接口，输出转换后的通讯录 userid 及其是否在名单中，不发送消息、不连接 MCP。转换成功且名单匹配后，在原先运行机器人脚本的 PyCharm Terminal 标签页按 `Ctrl+C`，重新运行 `powershell -ExecutionPolicy Bypass -File .\start-wecom.ps1`。SQLBot 服务保持运行。

5. 用一名在名单中的成员发送“帮助”和业务问题，再用未在名单中的成员验证拒绝。`directory` 模式下“我的ID”也显示转换后的通讯录账号。

转换失败会拒绝查询，不会退回按原始 ID 授权。日志只记录错误分类和数值错误码；请检查凭证、可见范围、可信 IP 与网络，不把 Secret 或 token 发到聊天里。若机器人本来就返回明文 userid（例如由企业超级管理员创建），继续使用 `callback` 模式并填写明文名单；不要对明文 ID 强行转换。

应用 token 和身份映射只保存在进程内存；身份映射最多缓存 5 分钟（上限 2048 条）。应用可见范围的变化可能在缓存到期后才反映；立即撤销查询权限应从 `WECOM_ALLOWED_USERS` 移除该成员并重启接入程序。切换身份模式或企业 ID 会启用新的会话命名空间，避免沿用旧身份的对话。

这一步仅解决成员识别。按 userid 限定销售组织的数据权限请见 [销售组织权限配置](wecom-sales-access.md)；须启用 `WECOM_SALES_ACCESS=true` 并部署相应后端代码和授权文件。

## 2. 启动与检查

先启动原项目：

```powershell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1
```

依次检查（这些检查不发送企微消息）：

```powershell
powershell -ExecutionPolicy Bypass -File .\start-wecom.ps1 -CheckConfig
powershell -ExecutionPolicy Bypass -File .\start-wecom.ps1 -CheckMcp
```

`CheckConfig` 仅检查必填项和范围，不能证明凭证有效。
`CheckMcp` 实际连接 MCP、登录、检查工具列表与指定工作空间/数据源/模型，不执行业务 SQL、不连接企微。
`CheckMcp` 只需要 SQLBot 相关配置，机器人密钥可以暂时留空。

检查通过后，在另一个终端运行机器人：

注意：`CheckConfig` 通过只代表配置格式正确。执行 `CheckMcp` 和运行机器人时，SQLBot 后端、MCP、数据库必须保持运行；不要在这两步之前执行 `stop-local.ps1`。

```powershell
powershell -ExecutionPolicy Bypass -File .\start-wecom.ps1
```

看到“企微认证成功”后，从允许的测试成员账号给机器人发消息。终端保持打开，`Ctrl+C` 停止。
图片返回默认开启，无需修改已有 `.env.wecom`；如需只返回文字，增加 `WECOM_RETURN_IMAGES=false` 后重启接入程序。
图片不显示时，可发送“测试图片”或 `/image-test`。机器人将发送自带的虚构数据样图，不调用 MCP 或金蝶，仍要求成员/群聊已获授权。
接入程序的脱敏日志保存至 `logs/wecom.log`；启动日志 `image_delivery=media_upload` 表示已加载独立图片发送实现。`chart_upload_complete` 表示临时素材上传完成，`chart_media_reply_ack` 表示企微已确认收到独立图片消息，`chart_reply_failed` 会记录企微返回码。回执不等于客户端已显示，需用“测试图片”在企微中确认。
旧版曾用流式 `msg_item` 附图，实测收到成功回执但客户端只显示文字，因此改为独立图片。修改代码后，在 PyCharm Terminal 中运行 `start-wecom.ps1` 的标签页按 Ctrl+C，再重新运行该脚本；无须重启 SQLBot 后端。
请求图片依赖 `start-local.ps1` 启动的 g2-ssr（3000）和 MCP 图片服务（8001）。
单指标、无分组且类别不重复的柱状图/条形图（最多 50 项）采用静态图片布局：超过 5 个非日期类别时转为横向条形图，保留返回顺序，完整显示名称和数值，长名称换行，图片随行数增高。标题取查询标题，缺失时使用维度与指标名；大数值坐标以万/亿计，标签保留原始数值，不推断货币单位。网页交互图表配置不受影响。
修改 `g2-ssr` 或后端图片生成代码后，需要在空闲时运行 `powershell -ExecutionPolicy Bypass -File .\start-local.ps1 -RestartAll` 加载修改；历史消息中的图片不会自动更新。样图及布局测试可运行 `.\.tools\node20\node.exe .\g2-ssr\charts\readable.test.js --render`，输出在 `data/chart-preview/`，使用虚构数据。
没有认证成功时先检查 Bot ID、Secret 和出站网络连接。长连接不需要本机公网回调 URL。
不要在两台电脑或服务器同时启动同一个机器人。程序用本地文件锁防止同一状态目录下重复启动。

PyCharm Run Configuration 也可选择 **Module name**：`integrations.wecom`，Working directory 为项目根目录，解释器选择 `sqlbot1`。

## 3. 验收顺序

1. 单聊发送“帮助”，应收到使用说明。
2. 发送“今年业绩排名前10的业务员，用柱状图展示”，先出现查询状态，再返回文字和图表图片；对照已验证的网页结果，点击图片查看。
3. 追问“只看青岛机构”，确认保留本人的上下文。
4. 发送“新建对话”再提问，确认上下文重新开始。
5. 用另一个被允许的成员提问，确认不会续接第一个人的对话。
6. 未列入名单的成员/群聊应收到未开放提示，不能触发查询。
7. 重启接入进程，再追问：24 小时内的会话映射应保留。
8. 同一用户连续发送两条问题：第二条会收到“请等结果返回”，不会并行修改同一个会话。

完成这些真实企微测试之后，才可以把“企微接入通过”列为完成。

## 4. 状态、失败和运行边界

- 本阶段单进程运行，默认最多同时查询 2 个会话，超出时提示稍后重发，不堆积任务。
- 查询默认最多等待 180 秒，中间每 15 秒更新等待提示。超时或断线可能不会停止 SQLBot 后端任务，因此不自动重试查询，并丢弃中断的会话映射。
- 按“机器人配置 + 会话类型 + 群 ID + 成员 userid”隔离上下文；切换 SQLBot 账号、模型或数据源时自动使用新的映射命名空间。
- SQLite 文件 `data/wecom/state.sqlite3` 只保存路由 ID、SQLBot 对话 ID、消息 ID 和时间，不保存问答内容或登录 token。实际历史保存在 SQLBot 数据库。
- 消息 ID 去重保留 7 天；处理前先记录 ID，即使进程崩溃也不自动重放相同消息。中断/回复失败时可能未交付结果，用户需要发送新消息重试。
- 会话默认 24 小时未活动后过期。发送“新建对话”“重置会话”或 `/reset` 可立即重置。
- 文本显示最多 20 行、8 列，并有字节长度上限；超出时提示缩小范围。不回复原始 SQL、内部错误详情、图表链接或凭证。
- 文本字段名称读取图表的中文列名、维度名、指标名和分组名，包括表格的 `columns` 和分类字段 `series`。
- 静态分类柱状图/条形图将每个“维度 + 分组”组合单独画为横条，直接显示两个名称和数值，不依赖悬浮提示或图例。图片最多展示前 30 项，超出会标明总项数和展示范围；查询结果不变。该规则由 G2 SSR 图片服务执行，网页交互图表保持原有配置。
- 更新这两项展示逻辑后，需要重启企微接入进程和 G2 SSR 图片服务。
- 图片最长等待下载 12 秒，编码前最大 10 MiB，仅接受 PNG/JPG。只下载配置的 MCP 同源 `/images/c_<chat>_r_<record>.png` 文件，不跟随重定向，不携带登录凭证。`localhost` 与回环 IP 视为同源。图片不额外保存到接入模块目录，不记录 Base64 内容。
- 上传采用 init → chunk → finish 三步，分片最大 512 KiB、序号从 0 开始；上传整体限时 45 秒，单次回执等待最多 8 秒。失败保留文字，不自动重发图片或重新查询数据库。
- 部署时 `SERVER_IMAGE_HOST` 需与 `SQLBOT_MCP_URL` 使用相同协议、主机与端口，图片路由保留 `/images/`；否则会保留文字并提示图片不可用。
- 控制台只记录生命周期、异常类型和排查编号；不会打印消息全文、结果或 SDK 原始帧。SQLBot 自己的后端日志仍沿用其原有设置。
- 网络中断后自动退避重连；认证无效时会持续提示连接问题，需要修正配置后重新启动。
- 本阶段不依赖 Redis。组织权限入口和边界见 [销售组织权限配置](wecom-sales-access.md)。多人高并发、多实例、任务队列和运维监控仍未实现。

## 5. 自动化验证

从项目根目录执行：

```powershell
& D:\minaconda\envs\sqlbot1\python.exe -m unittest discover -s tests -p 'test_wecom*.py' -v
```

业务逻辑测试使用虚构数据；协议测试使用本机模拟企微 WebSocket 和 MCP SSE 服务，不连接真实企微、不查询 Kingdee。
这些测试验证程序逻辑和协议适配，不能替代第 3 节的真实企微验收。

## 6. 将来部署

同一份源码中保留接入模块，服务器另起一个进程/容器运行 `python -m integrations.wecom`，部署环境安装 `integrations/wecom/requirements.txt`。
设置 `.env.wecom` 或环境变量，挂载可持久化的 `data/wecom`，保持单副本；SQLBot 与 MCP 服务仍单独运行。
当前本机 HTTP 只允许回环地址；跨主机/容器调用 MCP 需通过 HTTPS 地址接入。
服务器需要可访问企微长连接服务、SQLBot MCP；金蝶数据库和模型服务的访问由 SQLBot 负责。
上线前还需验证服务器网络、专用账号权限、备份与进程守护；本次未执行服务器部署。
