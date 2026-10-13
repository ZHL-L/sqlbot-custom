"""Server-owned sales organization grants.

The gateway supplies a verified member identity, never a list of allowed orgs.
Read the policy on each authorization so removing a grant takes effect promptly.
"""
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


class SalesAccessDenied(Exception):
    """Safe errors: no policy contents or other members' identities in messages."""
    default_code = 'sales_access_denied'

    def __init__(self, message='', *, code=None, allowed_orgs=None):
        super().__init__(message)
        self.code = code or self.default_code
        self.allowed_orgs = allowed_orgs


class SalesQueryRejected(SalesAccessDenied):
    """A generated SQL construct was rejected, not a missing member grant."""
    default_code = 'sales_query_unsupported'


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise SalesAccessDenied("组织权限配置存在重复键")
        obj[key] = value
    return obj


@dataclass(frozen=True)
class SalesScope:
    userid: str
    datasource_id: int
    org_ids: tuple[int, ...] | None  # None is an explicit administrator grant of all organizations.
    revision: int = 0

    @property
    def fingerprint(self):
        # A different principal, datasource, scope or enforcement version must
        # never inherit a previous conversation containing broader results.
        value = ["sales-real-tables-v2", self.userid, self.datasource_id, self.org_ids, self.revision]
        return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


class SalesAccessPolicy:
    def __init__(self, datasource_id, users):
        self.datasource_id = datasource_id
        self._users = users

    @classmethod
    def load(cls, path: Path):
        try:
            raw = Path(path).read_bytes()
            if len(raw) > 1024 * 1024:
                raise SalesAccessDenied("组织权限配置文件过大")
            data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
        except (OSError, UnicodeError, ValueError):
            raise SalesAccessDenied("组织权限配置不可用，拒绝查询") from None
        if not isinstance(data, dict) or set(data) != {"version", "datasource_id", "users"}:
            raise SalesAccessDenied("组织权限配置结构无效")
        if type(data["version"]) is not int or data["version"] != 1:
            raise SalesAccessDenied("组织权限配置版本无效")
        ds = data["datasource_id"]
        if type(ds) is not int or ds < 1:
            raise SalesAccessDenied("组织权限数据源无效")
        entries = data["users"]
        if not isinstance(entries, dict):
            raise SalesAccessDenied("组织权限成员配置无效")
        users = {}
        for userid, orgs in entries.items():
            if (not isinstance(userid, str) or not userid or userid != userid.strip()
                    or len(userid) > 256 or "*" in userid or any(ord(c) < 32 for c in userid)):
                raise SalesAccessDenied("组织权限成员标识无效")
            if orgs == "all":
                users[userid] = None
                continue
            if (not isinstance(orgs, list) or len(orgs) > 1000
                    or any(type(org) is not int or org < 1 or org > 2147483647 for org in orgs)):
                raise SalesAccessDenied("请使用明确的正整数组织 ID，不支持名称或通配符")
            users[userid] = tuple(sorted(set(orgs)))
        return cls(ds, users)

    def authorize(self, userid, datasource_id):
        if type(datasource_id) is not int or datasource_id != self.datasource_id:
            raise SalesAccessDenied("不允许查询该数据源")
        if not isinstance(userid, str):
            raise SalesAccessDenied("成员身份无效")
        orgs = self._users.get(userid)
        if userid not in self._users or orgs == ():
            raise SalesAccessDenied("该成员尚未获准查询任何销售组织")
        return SalesScope(userid, datasource_id, orgs)


def authorize_sales_member(path, userid, datasource_id):
    return SalesAccessPolicy.load(path).authorize(userid, datasource_id)
