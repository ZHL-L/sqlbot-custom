"""Authorize stored data as well as new queries, before loading chat context."""
from sqlalchemy import select
from apps.mcp.sales_access import SalesAccessDenied
from .policy import get_policy, UnifiedSalesContext


def web_scope(session, user, datasource_id):
    from apps.system.models.user import UserModel
    from apps.system.models.system_model import UserWsModel
    policy = get_policy()
    cfg = policy.configuration()
    account = session.get(UserModel, user.id)
    if not account or account.status != 1 or int(user.oid) != cfg['workspace_id']:
        raise SalesAccessDenied('网页账号或工作空间不可用')
    membership = session.execute(select(UserWsModel.uid).where(
        UserWsModel.uid == user.id, UserWsModel.oid == cfg['workspace_id'])).first()
    if not membership and user.id != 1:
        raise SalesAccessDenied('网页账号不属于销售数据源工作空间')
    return policy.authorize(datasource_id, web_user_id=user.id, channel='web')


def web_context(session, user, chat, *, allow_bind=False, assistant=None):
    from apps.chat.models.chat_model import ChatRecord
    policy = get_policy()
    bound = policy.binding(chat.id)
    if not policy.protects(chat.datasource) and not bound:
        return None
    if assistant or chat.create_by != user.id or chat.oid != user.oid:
        raise SalesAccessDenied('销售问数仅允许本人登录网页或通过企微身份入口使用')
    scope = web_scope(session, user, chat.datasource)
    if bound:
        if not policy.reusable(chat.id, user.id, scope, 'web'):
            raise SalesAccessDenied('销售组织权限已变化，请新建对话；旧记录不再开放', code='sales_scope_changed')
    else:
        has_history = session.execute(select(ChatRecord.id).where(
            ChatRecord.chat_id == chat.id, ChatRecord.first_chat.is_(False)).limit(1)).first()
        if not allow_bind or has_history:
            raise SalesAccessDenied('此会话未绑定当前销售权限，请新建对话', code='sales_scope_changed')
        policy.bind(chat.id, user.id, scope, 'web')
    return WebSalesContext(scope, user.id, chat.id, 'web', policy)


class WebSalesContext(UnifiedSalesContext):
    def validate(self, datasource_id=None):
        from common.core.db import engine
        from sqlmodel import Session
        from types import SimpleNamespace
        # Reload account state on every result delivery, not only at login.
        with Session(engine) as session:
            user = SimpleNamespace(id=self.sqlbot_user, oid=self.policy.configuration()['workspace_id'])
            web_scope(session, user, self.scope.datasource_id)
        super().validate(datasource_id)


def guard_record(session, user, record_id):
    from apps.chat.models.chat_model import Chat, ChatRecord
    record = session.get(ChatRecord, record_id)
    if not record:
        raise SalesAccessDenied('记录不存在')
    chat = session.get(Chat, record.chat_id)
    if not chat or chat.create_by != user.id or chat.oid != user.oid:
        raise SalesAccessDenied('无权访问该记录')
    return web_context(session, user, chat)


def deny_raw_sales(datasource_id):
    if get_policy().protects(datasource_id):
        raise SalesAccessDenied('销售数据请通过已授权的问数入口查询，暂不支持原表预览或共享仪表板')
