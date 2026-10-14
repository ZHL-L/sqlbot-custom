"""One authoritative database policy. No local-file fallback after migration."""
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4
from hashlib import sha256
from contextlib import nullcontext

from sqlalchemy import select, insert, update
from sqlalchemy.exc import IntegrityError

from apps.mcp.sales_access import SalesAccessDenied, SalesScope
from .tables import config, members, bindings, audit, ORGANIZATIONS, notice_receipts


class PolicyConflict(Exception):
    pass


class SalesPolicy:
    def __init__(self, engine):
        self.engine = engine

    def configuration(self, *, required=True):
        with self.engine.connect() as db:
            row = db.execute(select(config).where(config.c.id == 1)).mappings().first()
        if not row and required:
            raise SalesAccessDenied('销售权限尚未初始化，请联系管理员')
        return dict(row) if row else None

    def protects(self, datasource_id):
        return datasource_id is not None and int(datasource_id) == self.configuration()['datasource_id']

    def list_members(self):
        with self.engine.connect() as db:
            return [dict(r) for r in db.execute(select(members).order_by(members.c.userid)).mappings()]

    def history_notice_key(self, web_user_id, workspace_id):
        with self.engine.connect() as db:
            row = db.execute(select(members.c.userid, members.c.scope_revision, members.c.revision).where(
                members.c.web_user_id == web_user_id)).first()
        # Opaque UI version, never an authorization credential.
        value = (web_user_id, workspace_id, (row[0], row[1] if row[1] is not None else row[2]) if row else None)
        return sha256(repr(value).encode()).hexdigest()

    def notice_acknowledged(self, user_id, workspace_id, key):
        with self.engine.connect() as db:
            return db.execute(select(notice_receipts.c.notice_key).where(
                notice_receipts.c.user_id == user_id, notice_receipts.c.workspace_id == workspace_id,
                notice_receipts.c.notice_key == key)).first() is not None

    def acknowledge_notice(self, user_id, workspace_id, key):
        if key != self.history_notice_key(user_id, workspace_id):
            raise PolicyConflict('权限已变化，请刷新后确认')
        try:
            with self.engine.begin() as db:
                db.execute(insert(notice_receipts).values(user_id=user_id, workspace_id=workspace_id, notice_key=key))
        except IntegrityError:
            if not self.notice_acknowledged(user_id, workspace_id, key):
                raise

    def authorize(self, datasource_id, *, userid=None, web_user_id=None, channel):
        if not self.protects(datasource_id) or channel not in ('web', 'wecom'):
            raise SalesAccessDenied('不允许查询该销售数据源')
        predicate = members.c.web_user_id == web_user_id if channel == 'web' else members.c.userid == userid
        if (channel == 'web' and web_user_id is None) or (channel == 'wecom' and not userid):
            raise SalesAccessDenied('成员身份无效')
        with self.engine.connect() as db:
            row = db.execute(select(members).where(predicate)).mappings().first()
        if not row or not row['enabled'] or not row[channel + '_enabled'] or row['organizations'] == []:
            raise SalesAccessDenied('当前账号未获准查询销售组织，请管理员在销售组织权限页面配置')
        orgs = row['organizations']
        return SalesScope(row['userid'], int(datasource_id),
                          None if orgs == 'all' else tuple(sorted(orgs)), row['scope_revision'] if row['scope_revision'] is not None else row['revision'])

    def save(self, userid, values, expected_revision, actor, *, connection=None):
        if (not userid or userid != userid.strip() or len(userid) > 256 or '*' in userid
                or any(ord(c) < 32 for c in userid)):
            raise ValueError('请填写准确的通讯录 userid')
        orgs = values['organizations']
        if orgs != 'all':
            allowed = {i for i, _ in ORGANIZATIONS}
            if not isinstance(orgs, list) or any(type(i) is not int or i not in allowed for i in orgs):
                raise ValueError('请从组织选择器选择销售组织')
            values = dict(values, organizations=sorted(set(orgs)))
        if values['web_enabled'] and values.get('web_user_id') is None:
            raise ValueError('启用网页入口前请绑定网页账号')
        try:
            with (nullcontext(connection) if connection is not None else self.engine.begin()) as db:
                old = db.execute(select(members).where(members.c.userid == userid).with_for_update()).mappings().first()
                if (old['revision'] if old else 0) != expected_revision:
                    raise PolicyConflict('其他管理员已修改此成员，请刷新后重试')
                if old and all(old[key] == value for key, value in values.items()):
                    return dict(old)  # Saving an unchanged form must not revoke ongoing chats.
                new = dict(values, userid=userid, revision=expected_revision + 1)
                previous_scope = (old['scope_revision'] if old['scope_revision'] is not None else old['revision']) if old else 0
                access_changed = not old or any(old[key] != value for key, value in values.items() if key != 'name')
                new['scope_revision'] = previous_scope + 1 if access_changed else previous_scope
                if old:
                    db.execute(update(members).where(members.c.userid == userid).values(**new))
                else:
                    db.execute(insert(members).values(**new))
                db.execute(insert(audit).values(id=uuid4().hex,
                    created_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    actor=actor, userid=userid, before=dict(old) if old else None, after=new))
            return new
        except IntegrityError:
            raise PolicyConflict('网页账号已绑定其他成员，或该 userid 已存在，请刷新检查') from None

    def binding(self, chat_id):
        with self.engine.connect() as db:
            row = db.execute(select(bindings).where(bindings.c.chat_id == chat_id)).mappings().first()
        return dict(row) if row else None

    def bind(self, chat_id, sqlbot_user, scope, channel):
        value = dict(chat_id=chat_id, sqlbot_user=sqlbot_user, userid=scope.userid,
                     fingerprint=scope.fingerprint, channel=channel)
        try:
            with self.engine.begin() as db:
                db.execute(insert(bindings).values(**value))
        except IntegrityError:
            if self.binding(chat_id) != value:
                raise SalesAccessDenied('会话已绑定其他身份或权限，请新建对话') from None

    def wecom_owner(self, scope, service_user=1):
        latest = self.authorize(scope.datasource_id, userid=scope.userid, channel='wecom')
        with self.engine.connect() as db:
            row = db.execute(select(members).where(members.c.userid == scope.userid)).mappings().one()
        if latest != scope:
            raise SalesAccessDenied('销售组织权限已变更，请新建对话', code='sales_scope_changed')
        return row['web_user_id'] if row['web_user_id'] is not None else service_user

    def reusable(self, chat_id, sqlbot_user, scope, channel):
        if chat_id is None:
            return False
        row = self.binding(chat_id)
        if not row:
            # Old file-policy chats must not carry their old context forward.
            return False
        if (row['sqlbot_user'], row['userid']) != (sqlbot_user, scope.userid):
            raise SalesAccessDenied('不能使用其他成员的会话')
        if channel not in ('web', 'wecom') or row['channel'] not in ('web', 'wecom'):
            raise SalesAccessDenied('会话入口无效')
        if row['channel'] != channel:
            # Sharing is allowed only for the explicitly bound person's account.
            # In particular, service-owned unbound robot chats never become admin history.
            with self.engine.connect() as db:
                owner = db.execute(select(members.c.web_user_id).where(
                    members.c.userid == scope.userid)).scalar_one_or_none()
            if owner != sqlbot_user:
                raise SalesAccessDenied('企微会话尚未归属本人的网页账号')
        return row['fingerprint'] == scope.fingerprint


@dataclass(frozen=True)
class UnifiedSalesContext:
    scope: SalesScope
    sqlbot_user: int
    chat_id: int
    channel: str
    policy: SalesPolicy

    def validate(self, datasource_id=None):
        latest = self.policy.authorize(self.scope.datasource_id, userid=self.scope.userid,
            web_user_id=self.sqlbot_user, channel=self.channel)
        if latest.fingerprint != self.scope.fingerprint:
            raise SalesAccessDenied('销售组织权限已变更，请新建对话后重试', code='sales_scope_changed')
        if datasource_id is not None and int(datasource_id) != self.scope.datasource_id:
            raise SalesAccessDenied('会话数据源不符合授权范围')
        if not self.policy.reusable(self.chat_id, self.sqlbot_user, self.scope, self.channel):
            raise SalesAccessDenied('会话权限已失效，请新建对话', code='sales_scope_changed')


def get_policy():
    from common.core.db import engine
    return SalesPolicy(engine)
