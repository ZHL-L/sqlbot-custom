"""Keep service authentication separate from the person who owns a conversation."""
from sqlalchemy import select, update
from sqlmodel import Session

from apps.mcp.sales_access import SalesAccessDenied, SalesScope
from .policy import get_policy, UnifiedSalesContext
from .tables import members, bindings


def account_user(session, user_id, workspace_id):
    from apps.system.models.user import UserModel
    from apps.system.models.system_model import UserWsModel
    from apps.system.schemas.system_schema import UserInfoDTO
    account = session.get(UserModel, user_id)
    membership = session.execute(select(UserWsModel).where(
        UserWsModel.uid == user_id, UserWsModel.oid == workspace_id)).scalar_one_or_none()
    if not account or account.status != 1 or (not membership and user_id != 1):
        raise SalesAccessDenied('绑定账号已停用或不属于销售工作空间')
    user = UserInfoDTO.model_validate(account.model_dump())
    user.oid = workspace_id
    user.isAdmin = user_id == 1 and account.account == 'admin'
    user.weight = membership.weight if membership else -1
    return user


class WecomSalesContext(UnifiedSalesContext):
    def validate(self, datasource_id=None):
        super().validate(datasource_id)
        if self.policy.wecom_owner(self.scope) != self.sqlbot_user:
            raise SalesAccessDenied('成员网页账号绑定已变更，请新建对话')
        with Session(self.policy.engine) as session:
            account_user(session, self.sqlbot_user, self.policy.configuration()['workspace_id'])


def migrate_bound_wecom_history(policy=None):
    """Idempotently rehome only signed, currently authorized service-owned chats.

    Never adopt unbound legacy history or refresh an old permission fingerprint.
    Lock the member row so an administrator cannot rebind/revoke it mid-transfer.
    """
    from apps.chat.models.chat_model import Chat, ChatRecord
    from apps.system.models.user import UserModel
    from apps.system.models.system_model import UserWsModel
    policy = policy or get_policy()
    cfg = policy.configuration(required=False)
    if not cfg:
        return []
    moved = []
    with policy.engine.begin() as db:
        entries = db.execute(select(members).where(members.c.web_user_id.is_not(None))
            .with_for_update()).mappings().all()
        for member in entries:
            uid = member['web_user_id']
            if (uid == 1 or not member['enabled'] or not member['web_enabled']
                    or not member['wecom_enabled'] or member['organizations'] == []):
                continue
            account = db.execute(select(UserModel.status).where(UserModel.id == uid)).scalar_one_or_none()
            workspace = db.execute(select(UserWsModel.uid).where(
                UserWsModel.uid == uid, UserWsModel.oid == cfg['workspace_id'])).first()
            if account != 1 or not workspace:
                continue
            orgs = member['organizations']
            scope = SalesScope(member['userid'], cfg['datasource_id'],
                None if orgs == 'all' else tuple(sorted(orgs)), member['scope_revision'] if member['scope_revision'] is not None else member['revision'])
            ids = db.execute(select(Chat.id).join(bindings, bindings.c.chat_id == Chat.id).where(
                bindings.c.userid == member['userid'], bindings.c.channel == 'wecom',
                bindings.c.sqlbot_user == 1, bindings.c.fingerprint == scope.fingerprint,
                Chat.create_by == 1, Chat.origin == 1, Chat.datasource == cfg['datasource_id'],
                Chat.oid == cfg['workspace_id']).with_for_update()).scalars().all()
            for cid in ids:
                if db.execute(select(ChatRecord.id).where(ChatRecord.chat_id == cid,
                        ChatRecord.create_by != 1).limit(1)).first():
                    continue
                db.execute(update(Chat).where(Chat.id == cid).values(create_by=uid))
                db.execute(update(ChatRecord).where(ChatRecord.chat_id == cid).values(create_by=uid))
                db.execute(update(bindings).where(bindings.c.chat_id == cid).values(sqlbot_user=uid))
                moved.append(cid)
    return moved
