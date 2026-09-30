"""Authenticated WeCom delegation and persistent scope-bound conversations."""
import hashlib
import hmac
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .sales_access import SalesAccessDenied, SalesScope, authorize_sales_member

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_POLICY = ROOT / "data/wecom/sales-access.json"
DEFAULT_STATE = ROOT / "data/wecom/server-scope.sqlite3"


def sign_request(secret, action, data):
    wire = json.dumps(["sqlbot-wecom-v1", action, data], sort_keys=True, ensure_ascii=True,
                      separators=(",", ":")).encode()
    return hmac.new(secret.encode(), wire, hashlib.sha256).hexdigest()


class ScopeStore:
    def __init__(self, path=DEFAULT_STATE):
        self.path = Path(path)

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS bindings (
                chat_id INTEGER PRIMARY KEY, sqlbot_user INTEGER NOT NULL,
                userid TEXT NOT NULL, fingerprint TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS nonces (nonce TEXT PRIMARY KEY, created REAL NOT NULL);
        """)
        return db

    def claim(self, nonce):
        db = self.connect()
        try:
            with db:
                db.execute("DELETE FROM nonces WHERE created < ?", (time.time() - 180,))
                return db.execute("INSERT OR IGNORE INTO nonces VALUES (?, ?)",
                                  (nonce, time.time())).rowcount == 1
        finally:
            db.close()

    def get(self, chat_id):
        if not self.path.exists():
            return None
        db = self.connect()
        try:
            return db.execute("SELECT sqlbot_user, userid, fingerprint FROM bindings WHERE chat_id=?",
                              (chat_id,)).fetchone()
        finally:
            db.close()

    def bind(self, chat_id, sqlbot_user, scope):
        db = self.connect()
        try:
            with db:
                db.execute("INSERT INTO bindings VALUES (?,?,?,?)",
                           (chat_id, sqlbot_user, scope.userid, scope.fingerprint))
        finally:
            db.close()


def verify_delegation(secret, action, data, signature, store):
    if not secret or len(secret) < 32:
        raise SalesAccessDenied("企微组织权限服务尚未配置")
    if (type(data.get("timestamp")) is not int or abs(time.time() - data["timestamp"]) > 60
            or not re.fullmatch(r"[0-9a-f]{32}", str(data.get("nonce", "")))
            or not isinstance(signature, str)):
        raise SalesAccessDenied("企微身份凭据无效或已过期")
    if not hmac.compare_digest(sign_request(secret, action, data), signature):
        raise SalesAccessDenied("企微身份签名无效")
    if not store.claim(data["nonce"]):
        raise SalesAccessDenied("企微请求已处理，请重新提问")


@dataclass(frozen=True)
class SalesContext:
    scope: SalesScope
    policy_path: Path
    state_path: Path
    sqlbot_user: int
    chat_id: int

    def validate(self, datasource_id=None):
        latest = authorize_sales_member(self.policy_path, self.scope.userid, self.scope.datasource_id)
        if latest.fingerprint != self.scope.fingerprint:
            raise SalesAccessDenied("组织权限已变化，请重新提问")
        if datasource_id is not None and datasource_id != self.scope.datasource_id:
            raise SalesAccessDenied("会话数据源不符合授权范围")
        binding = ScopeStore(self.state_path).get(self.chat_id)
        if binding != (self.sqlbot_user, self.scope.userid, self.scope.fingerprint):
            raise SalesAccessDenied("会话不属于当前成员及权限范围")


def may_reuse_chat(store, chat_id, sqlbot_user, scope):
    if chat_id is None:
        return False
    binding = store.get(chat_id)
    if not binding or binding[:2] != (sqlbot_user, scope.userid):
        raise SalesAccessDenied("不能使用其他成员或旧版机器人的会话")
    return binding[2] == scope.fingerprint
