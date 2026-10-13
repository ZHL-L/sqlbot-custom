"""Resolve robot callback IDs using the enterprise's own application credentials.

Official contract: https://developer.work.weixin.qq.com/document/path/101521
No raw API errors, request URLs or credentials may escape this module.
"""
import asyncio
import time
from collections import OrderedDict

import httpx


class IdentityError(Exception):
    def __init__(self, reason, code=None):
        self.reason = reason
        self.code = code if type(code) is int else None
        super().__init__(reason + (f" (errcode={self.code})" if self.code is not None else ""))


def identity_hint(error):
    """Fixed diagnostic text only: never expose the API's free-form error message."""
    if error.code == 60020:
        return "企微拒绝了当前出口 IP，请管理员检查机器人使用的自建应用的企业可信 IP 配置。"
    return {
        "missing_configuration": "请管理员补全企业 ID 和自建应用 Secret 配置。",
        "member_not_convertible": "未能匹配通讯录成员，请管理员核对成员身份及自建应用的可见范围。",
        "network_or_response": "访问企微身份接口失败，请管理员检查网络连接和接口响应。",
        "timeout": "企微身份核验超时，请稍后重试；持续失败请管理员检查网络。",
    }.get(error.reason, "请管理员根据错误码检查自建应用凭证、接口权限和成员可见范围。")


class IdentityResolver:
    def __init__(self, config, *, transport=None):
        self.config = config
        self.transport = transport
        self._lock = asyncio.Lock()
        self._token = ""
        self._token_until = 0
        self._users = OrderedDict()

    async def _request(self, client, method, path, **kwargs):
        try:
            response = await client.request(method, "https://qyapi.weixin.qq.com/cgi-bin/" + path,
                                            **kwargs)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError):
            raise IdentityError("network_or_response") from None
        if not isinstance(data, dict):
            raise IdentityError("invalid_response")
        code = data.get("errcode", 0)
        if type(code) is not int:
            raise IdentityError("invalid_response")
        if code:
            raise IdentityError("api_rejected", code)
        return data

    async def _get_token(self, client):
        if self._token and time.monotonic() < self._token_until:
            return self._token
        data = await self._request(client, "GET", "gettoken", params={
            "corpid": self.config.corp_id, "corpsecret": self.config.app_secret})
        token, expires = data.get("access_token"), data.get("expires_in")
        if not isinstance(token, str) or not token or type(expires) is not int or expires <= 0:
            raise IdentityError("invalid_token_response")
        self._token = token
        self._token_until = time.monotonic() + max(0, expires - 120)
        return token

    async def resolve(self, callback_userid):
        if not isinstance(callback_userid, str) or not callback_userid or len(callback_userid) > 256:
            raise IdentityError("invalid_callback_userid")
        if self.config.identity_mode == "callback":
            return callback_userid
        if self.config.identity_mode != "directory" or not self.config.corp_id or not self.config.app_secret:
            raise IdentityError("missing_configuration")
        try:
            # Includes lock wait. Bound latency even if the official API is unavailable.
            async with asyncio.timeout(12), self._lock:
                cached = self._users.get(callback_userid)
                if cached and time.monotonic() < cached[1]:
                    self._users.move_to_end(callback_userid)
                    return cached[0]
                self._users.pop(callback_userid, None)
                async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False,
                                             transport=self.transport) as client:
                    for attempt in range(2):
                        token = await self._get_token(client)
                        try:
                            data = await self._request(client, "POST", "batch/openuserid_to_userid",
                                params={"access_token": token},
                                json={"open_userid_list": [callback_userid]})
                            break
                        except IdentityError as exc:
                            if attempt == 0 and exc.code in (40014, 42001):
                                self._token, self._token_until = "", 0
                                continue
                            raise
                rows = data.get("userid_list")
                invalid = data.get("invalid_open_userid_list", [])
                if not isinstance(rows, list) or not isinstance(invalid, list):
                    raise IdentityError("invalid_response")
                if callback_userid in invalid:
                    raise IdentityError("member_not_convertible")
                matches = [row.get("userid") for row in rows if isinstance(row, dict)
                           and row.get("open_userid") == callback_userid]
                if (len(matches) != 1 or not isinstance(matches[0], str) or not matches[0]
                        or len(matches[0]) > 256):
                    raise IdentityError("member_not_convertible")
                user = matches[0]
                # Short in-memory cache; never persist access tokens or the application secret.
                self._users[callback_userid] = (user, time.monotonic() + 300)
                if len(self._users) > 2048:
                    self._users.popitem(last=False)
                return user
        except TimeoutError:
            raise IdentityError("timeout") from None
