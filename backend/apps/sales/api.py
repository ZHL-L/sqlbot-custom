from typing import Literal
from fastapi import APIRouter, HTTPException, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select, or_, insert, text, func
from apps.system.models.user import UserModel
from apps.system.models.system_model import UserWsModel
from common.core.deps import CurrentUser, CurrentAssistant, SessionDep
from .policy import get_policy, PolicyConflict
from .tables import ORGANIZATIONS, audit, config
from apps.datasource.models.datasource import CoreDatasource


async def administrator(request: Request, user: CurrentUser, assistant: CurrentAssistant):
    if assistant or request.headers.get('X-SQLBOT-ASK-TOKEN') or int(user.id) != 1:
        raise HTTPException(403, '仅系统管理员可以管理销售组织权限')


router = APIRouter(prefix='/sales-access', tags=['sales_access'], dependencies=[Depends(administrator)])


class MemberUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    userid: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=128)
    web_user_id: int | None = None
    enabled: bool = True
    web_enabled: bool = False
    wecom_enabled: bool = True
    organizations: Literal['all'] | list[StrictInt]
    revision: int = Field(ge=0)


@router.get('')
def overview(session: SessionDep, user: CurrentUser):
    policy = get_policy()
    cfg = policy.configuration(required=False)
    if not cfg:
        sources = session.execute(select(CoreDatasource.id, CoreDatasource.name)
            .where(CoreDatasource.oid == user.oid, func.lower(CoreDatasource.type) == 'sqlserver')).mappings()
        return dict(config=None, members=[], accounts=[], organizations=[],
                    datasources=[dict(id=str(r['id']), name=r['name']) for r in sources])
    accounts = session.execute(select(UserModel.id, UserModel.account, UserModel.name, UserModel.status)
        .outerjoin(UserWsModel, UserWsModel.uid == UserModel.id)
        .where(or_(UserWsModel.oid == cfg['workspace_id'], UserModel.id == 1))
        .distinct().order_by(UserModel.account)).mappings()
    users = [dict(r, id=str(r['id'])) for r in accounts]
    entries = policy.list_members()
    for entry in entries:
        entry.pop('scope_revision', None)
        if entry['web_user_id'] is not None:
            entry['web_user_id'] = str(entry['web_user_id'])
    return dict(config=cfg, members=entries, accounts=users,
                organizations=[dict(id=i, name=n) for i, n in ORGANIZATIONS])


class InitializeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    datasource_id: int = Field(gt=0)


@router.post('/initialize')
def initialize(user: CurrentUser, body: InitializeRequest):
    # Serialize with startup migration; never replace an existing policy or grant access.
    with get_policy().engine.begin() as db:
        if db.dialect.name == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(730930)'))
        if db.execute(select(config.c.id)).first():
            raise HTTPException(409, '销售数据源已配置，请刷新页面')
        ds = db.execute(select(CoreDatasource.oid, CoreDatasource.type).where(
            CoreDatasource.id == body.datasource_id)).first()
        if not ds or ds.oid != user.oid or ds.type.lower() != 'sqlserver':
            raise HTTPException(422, '请选择当前工作空间中的金蝶 SQL Server 数据源')
        db.execute(insert(config).values(id=1, datasource_id=body.datasource_id, workspace_id=ds.oid))
    return {'initialized': True}


@router.put('')
def save_member(session: SessionDep, user: CurrentUser, body: MemberUpdate):
    policy = get_policy()
    if body.web_user_id is not None:
        cfg = policy.configuration()
        account = session.execute(select(UserModel.id).outerjoin(UserWsModel, UserWsModel.uid == UserModel.id)
            .where(UserModel.id == body.web_user_id,
                   or_(UserWsModel.oid == cfg['workspace_id'], UserModel.id == 1))).first()
        if not account:
            raise HTTPException(422, '请绑定销售数据源所在工作空间中的网页账号')
    try:
        return policy.save(body.userid, body.model_dump(exclude={'userid', 'revision'}), body.revision, user.id)
    except PolicyConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get('/audit')
def audit_history(session: SessionDep):
    rows = session.execute(select(audit).order_by(audit.c.created_at.desc()).limit(100)).mappings()
    return [dict(r, actor=str(r['actor'])) for r in rows]


class PortableMember(BaseModel):
    model_config = ConfigDict(extra='forbid')
    userid: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=128)
    web_account: str | None = Field(default=None, max_length=255)
    enabled: bool
    web_enabled: bool
    wecom_enabled: bool
    organizations: Literal['all'] | list[StrictInt]


class AccessTransfer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    format: Literal['sqlbot-sales-access']
    version: Literal[1]
    members: list[PortableMember] = Field(max_length=1000)
    preview_key: str | None = None


@router.get('/export')
def export_access(session: SessionDep):
    policy = get_policy()
    policy.configuration()
    rows = []
    for member in policy.list_members():
        account = session.get(UserModel, member['web_user_id']) if member['web_user_id'] else None
        if member['web_user_id'] and not account:
            raise HTTPException(422, '存在已删除的绑定账号，请修复后导出')
        rows.append(dict(userid=member['userid'], name=member['name'], web_account=account.account if account else None,
            **{key: member[key] for key in ('enabled', 'web_enabled', 'wecom_enabled', 'organizations')}))
    return dict(format='sqlbot-sales-access', version=1, members=rows)


def transfer_plan(db, policy, body):
    import hashlib
    import json
    from .tables import members
    cfg = db.execute(select(config)).mappings().first()
    if not cfg:
        raise HTTPException(422, '请先选择当前实例的销售数据源')
    existing = {r['userid']: dict(r) for r in db.execute(select(members)).mappings()}
    accounts = list(db.execute(select(UserModel.id, UserModel.account, UserModel.status).outerjoin(
        UserWsModel, UserWsModel.uid == UserModel.id).where(or_(
        UserWsModel.oid == cfg['workspace_id'], UserModel.id == 1))).mappings())
    seen = set()
    plan = []
    for member in body.members:
        if member.userid in seen:
            raise HTTPException(422, f'成员重复：{member.userid}')
        seen.add(member.userid)
        if member.userid != member.userid.strip() or '*' in member.userid or any(ord(c) < 32 for c in member.userid):
            raise HTTPException(422, '成员 userid 无效')
        if member.organizations != 'all' and any(i not in dict(ORGANIZATIONS) for i in member.organizations):
            raise HTTPException(422, f'存在不支持的组织 ID：{member.userid}')
        uid = None
        if member.web_account:
            matches = {a['id']: a for a in accounts if a['account'] == member.web_account}
            if len(matches) != 1:
                raise HTTPException(422, f'请先创建网页账号并加入销售工作空间：{member.web_account}')
            account = next(iter(matches.values()))
            if member.web_enabled and account['status'] != 1:
                raise HTTPException(422, f'网页账号已停用：{member.web_account}')
            uid = account['id']
        if member.web_enabled and uid is None:
            raise HTTPException(422, f'启用网页入口必须绑定账号：{member.userid}')
        values = member.model_dump(exclude={'userid', 'web_account'})
        values['web_user_id'] = uid
        plan.append(dict(userid=member.userid, values=values,
            revision=existing.get(member.userid, {}).get('revision', 0)))
    bindings = {r['web_user_id']: userid for userid, r in existing.items() if r['web_user_id'] is not None}
    # Do not guess or swap identities. Explicitly unbind conflicting members first.
    for item in plan:
        uid = item['values']['web_user_id']
        if uid is not None:
            if uid in bindings and bindings[uid] != item['userid']:
                raise HTTPException(422, '网页账号已绑定其他成员，请先解除冲突绑定')
            bindings[uid] = item['userid']
    key = hashlib.sha256(json.dumps([dict(cfg), plan], sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    return plan, key


@router.post('/import/preview')
def preview_access(body: AccessTransfer):
    policy = get_policy()
    with policy.engine.connect() as db:
        plan, key = transfer_plan(db, policy, body)
    return dict(preview_key=key, added=sum(p['revision'] == 0 for p in plan),
                updated=sum(p['revision'] > 0 for p in plan), total=len(plan))


@router.post('/import')
def import_access(body: AccessTransfer, user: CurrentUser):
    policy = get_policy()
    try:
        with policy.engine.begin() as db:
            db.execute(select(config).with_for_update()).first()
            plan, key = transfer_plan(db, policy, body)
            if body.preview_key != key:
                raise HTTPException(409, '配置已变化，请重新预览后导入')
            for item in plan:
                policy.save(item['userid'], item['values'], item['revision'], user.id, connection=db)
        return {'imported': len(plan)}
    except PolicyConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
