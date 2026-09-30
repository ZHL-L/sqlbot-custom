import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Config:
    bot_id: str
    bot_secret: str = field(repr=False)
    username: str
    password: str = field(repr=False)
    workspace: str
    datasource: int
    model: str
    allowed_users: frozenset[str]
    allowed_groups: frozenset[str] = frozenset()
    mcp_url: str = "http://127.0.0.1:8001/mcp"
    state_path: Path = ROOT / "data/wecom/state.sqlite3"
    timeout: float = 180
    session_ttl: int = 86400
    max_concurrent: int = 2
    return_images: bool = True
    identity_mode: str = "callback"
    corp_id: str = ""
    app_secret: str = field(default="", repr=False)
    sales_access: bool = False
    scope_key: str = field(default="", repr=False)

    @property
    def namespace(self):
        # Changing account, server or data selection must not reuse old chats.
        values = [self.bot_id, self.mcp_url, self.username, self.workspace,
                  self.datasource, self.model]
        if self.identity_mode != "callback":
            values += [self.identity_mode, self.corp_id]
        if self.sales_access:
            values += ["sales-access-v1"]
        return hashlib.sha256(json.dumps(values).encode()).hexdigest()

    @classmethod
    def load(cls, path=ROOT / ".env.wecom", *, require_bot=True):
        values = {**dotenv_values(path, interpolate=False), **os.environ}

        def get(name, default=""):
            return str(values.get(name) or default).strip()

        identity_mode = get("WECOM_IDENTITY_MODE", "callback").lower()
        sales_access = get("WECOM_SALES_ACCESS", "false").lower()
        if sales_access not in ("true", "false"):
            raise ValueError("WECOM_SALES_ACCESS 必须为 true 或 false")
        if sales_access == "true" and (identity_mode != "directory" or len(get("WECOM_SCOPE_KEY")) < 32):
            raise ValueError("启用组织权限需要 directory 身份模式及至少 32 字符的 WECOM_SCOPE_KEY")
        if identity_mode not in ("callback", "directory"):
            raise ValueError("WECOM_IDENTITY_MODE 必须为 callback 或 directory")
        required = ["SQLBOT_MCP_USERNAME", "SQLBOT_MCP_PASSWORD", "SQLBOT_MCP_WORKSPACE_ID",
                    "SQLBOT_MCP_DATASOURCE_ID", "SQLBOT_MCP_MODEL_ID"]
        if require_bot:
            required += ["WECOM_BOT_ID", "WECOM_BOT_SECRET"]
            if sales_access != "true":
                required += ["WECOM_ALLOWED_USERS"]
            if identity_mode == "directory":
                required += ["WECOM_CORP_ID", "WECOM_APP_SECRET"]
        missing = [name for name in required if not get(name)]
        if missing:
            raise ValueError("请填写配置项：" + ", ".join(missing))
        url = get("SQLBOT_MCP_URL", "http://127.0.0.1:8001/mcp")
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("SQLBOT_MCP_URL 必须是无内嵌凭证的 HTTP(S) 地址")
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("非本机 MCP 地址必须使用 HTTPS")
        try:
            ds = int(get("SQLBOT_MCP_DATASOURCE_ID"))
            int(get("SQLBOT_MCP_WORKSPACE_ID"))
            int(get("SQLBOT_MCP_MODEL_ID"))
            timeout = float(get("WECOM_QUERY_TIMEOUT", "180"))
            concurrency = int(get("WECOM_MAX_CONCURRENT", "2"))
            ttl = int(get("WECOM_SESSION_TTL", "86400"))
        except ValueError:
            raise ValueError("数据源、工作空间、模型 ID 及超时/并发/会话期限必须为有效数字") from None
        if ds < 1 or not 10 <= timeout <= 240 or not 1 <= concurrency <= 10 or ttl < 60:
            raise ValueError("配置范围：数据源 ID > 0，超时 10–240 秒，并发 1–10，会话期限 >= 60 秒")
        path = Path(get("WECOM_STATE_PATH", "data/wecom/state.sqlite3"))
        if not path.is_absolute():
            path = ROOT / path
        users = frozenset(x.strip() for x in get("WECOM_ALLOWED_USERS").split(",") if x.strip())
        groups = frozenset(x.strip() for x in get("WECOM_ALLOWED_GROUPS").split(",") if x.strip())
        images = get("WECOM_RETURN_IMAGES", "true").lower()
        if images not in ("true", "false"):
            raise ValueError("WECOM_RETURN_IMAGES 必须为 true 或 false")
        if require_bot and ((not users and sales_access != "true") or "*" in users or "*" in groups):
            raise ValueError("请填写具体的测试成员 userid，不能使用通配符")
        return cls(get("WECOM_BOT_ID"), get("WECOM_BOT_SECRET"), get("SQLBOT_MCP_USERNAME"),
                   # Passwords can contain significant leading/trailing whitespace.
                   str(values.get("SQLBOT_MCP_PASSWORD", "")),
                   get("SQLBOT_MCP_WORKSPACE_ID"), ds, get("SQLBOT_MCP_MODEL_ID"), users,
                   groups, url, path, timeout, ttl, concurrency, images == "true",
                   identity_mode, get("WECOM_CORP_ID"), get("WECOM_APP_SECRET"),
                   sales_access == "true", get("WECOM_SCOPE_KEY"))
