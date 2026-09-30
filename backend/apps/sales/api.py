from typing import Literal
from fastapi import APIRouter, HTTPException, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select, or_
from apps.system.models.user import UserModel
from apps.system.models.system_model import UserWsModel
from common.core.deps import CurrentUser, CurrentAssistant, SessionDep
from .policy import get_policy, PolicyConflict
from .tables import ORGANIZATIONS, audit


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
def overview(session: SessionDep):
    policy = get_policy()
    cfg = policy.configuration()
    accounts = session.execute(select(UserModel.id, UserModel.account, UserModel.name, UserModel.status)
        .outerjoin(UserWsModel, UserWsModel.uid == UserModel.id)
        .where(or_(UserWsModel.oid == cfg['workspace_id'], UserModel.id == 1))
        .distinct().order_by(UserModel.account)).mappings()
    users = [dict(r, id=str(r['id'])) for r in accounts]
    entries = policy.list_members()
    for entry in entries:
        if entry['web_user_id'] is not None:
            entry['web_user_id'] = str(entry['web_user_id'])
    return dict(config=cfg, members=entries, accounts=users,
                organizations=[dict(id=i, name=n) for i, n in ORGANIZATIONS])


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
