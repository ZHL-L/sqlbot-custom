"""Sign the callback-derived identity and the complete intended MCP request."""
import hashlib
import hmac
import json
import time
import uuid


class SalesNotice(Exception):
    def __init__(self, code, notice=None):
        super().__init__(code)
        self.code = code
        self.text = '暂未开通销售问数权限\n请联系管理员核对账号绑定、企微入口和销售组织授权，开通后再提问。'
        if (isinstance(notice, dict) and notice.get('type') == 'sales-notice'
                and isinstance(notice.get('title'), str) and isinstance(notice.get('message'), str)
                and len(notice['title']) <= 100 and len(notice['message']) <= 1500):
            self.text = notice['title'] + '\n' + notice['message']


class SalesPermissionDenied(SalesNotice):
    pass


class SalesQueryNotice(SalesNotice):
    pass


def signed_arguments(config, token, userid, action, *, question="", chat_id=None):
    if not isinstance(userid, str) or not userid or len(config.scope_key) < 32:
        raise SalesPermissionDenied("invalid_sales_identity")
    data = {"token": token, "userid": userid, "oid": str(config.workspace),
            "datasource_id": config.datasource, "question": question, "chat_id": chat_id,
            "custom_model": str(config.model), "return_img": config.return_images,
            "timestamp": int(time.time()), "nonce": uuid.uuid4().hex}
    wire = json.dumps(["sqlbot-wecom-v1", action, data], sort_keys=True, ensure_ascii=True,
                      separators=(",", ":")).encode()
    data["signature"] = hmac.new(config.scope_key.encode(), wire, hashlib.sha256).hexdigest()
    return data
