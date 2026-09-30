"""Translate nested transport errors without exposing request/response contents."""
import httpx

from .mcp_client import MCPFailure


def error_message(error):
    pending, errors, seen = [error], [], set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        errors.append(current)
        pending.extend(getattr(current, "exceptions", ()))
        cause = current.__cause__ or current.__context__
        if cause is not None:
            pending.append(cause)

    if any(isinstance(e, (httpx.ConnectError, ConnectionRefusedError)) for e in errors):
        return ("无法连接 SQLBot MCP 或其后端服务。请先运行 "
                "powershell -ExecutionPolicy Bypass -File .\\start-local.ps1，"
                "等待服务就绪后重试；如已启动，请核对 SQLBOT_MCP_URL。")
    if any(isinstance(e, (TimeoutError, httpx.TimeoutException)) for e in errors):
        return "连接或检查超时。请确认 SQLBot 后端和 MCP 已就绪，并检查网络连接。"
    for e in errors:
        if isinstance(e, httpx.HTTPStatusError):
            code = e.response.status_code
            if code == 404:
                return "MCP 地址返回 HTTP 404。请核对 SQLBOT_MCP_URL，本机默认为 http://127.0.0.1:8001/mcp。"
            if code in (401, 403):
                return "服务拒绝访问（HTTP 401/403），请核对账号权限及 MCP 访问配置。"
            return f"MCP 服务返回 HTTP {code}。请检查 SQLBot 后端是否就绪及 logs 中的运行日志。"
        if isinstance(e, MCPFailure):
            if getattr(e, "operation", None) == "access_token":
                return "SQLBot 登录未通过。请核对 .env.wecom 中的 SQLBot 账号和密码，并确认后端可正常登录。"
            messages = {
                "missing_tools": "连接的 MCP 服务缺少 SQLBot 工具，请核对 SQLBOT_MCP_URL。",
                "unavailable_workspace": "当前 SQLBot 账号无法访问配置的工作空间，请核对工作空间 ID 和成员权限。",
                "unavailable_datasource": "当前工作空间中找不到配置的数据源，请核对数据源 ID 和账号权限。",
                "unavailable_model": "当前工作空间中找不到配置的模型，请核对模型 ID 和模型的工作空间关联。",
            }
            if e.args and e.args[0] in messages:
                return messages[e.args[0]]
    return "检查未通过，请查看 SQLBot 的运行日志或联系开发人员；错误类型：" + type(error).__name__
