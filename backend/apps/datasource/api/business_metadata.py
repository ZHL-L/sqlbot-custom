"""One management view of the existing schema notes; no duplicate rule store."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from apps.datasource.models.datasource import CoreDatasource, CoreTable, CoreField
from apps.system.models.user import UserModel
from common.core.deps import CurrentUser, CurrentAssistant, SessionDep


def administrator(request: Request, session: SessionDep, user: CurrentUser, assistant: CurrentAssistant):
    account = session.get(UserModel, user.id)
    if (assistant or request.headers.get('X-SQLBOT-ASK-TOKEN') or int(user.id) != 1
            or not account or account.status != 1):
        raise HTTPException(403, '仅系统管理员可以管理业务口径')


router = APIRouter(prefix='/business-metadata', tags=['Business metadata'],
                   dependencies=[Depends(administrator)])


def datasource(session, user, ds_id):
    ds = session.get(CoreDatasource, ds_id)
    if not ds or ds.oid != user.oid:
        raise HTTPException(404, '当前工作空间中不存在该数据源')
    return ds


@router.get('')
def sources(session: SessionDep, user: CurrentUser):
    rows = session.execute(select(CoreDatasource.id, CoreDatasource.name)
                           .where(CoreDatasource.oid == user.oid).order_by(CoreDatasource.name))
    return [dict(id=str(row.id), name=row.name) for row in rows]


@router.get('/{ds_id}')
def overview(ds_id: int, session: SessionDep, user: CurrentUser):
    ds = datasource(session, user, ds_id)
    tables = session.execute(select(CoreTable).where(CoreTable.ds_id == ds_id)
                             .order_by(CoreTable.table_name)).scalars().all()
    fields = session.execute(select(CoreField).where(CoreField.ds_id == ds_id)
                             .order_by(CoreField.table_id, CoreField.field_index, CoreField.id)).scalars().all()
    return dict(id=str(ds.id), name=ds.name, relations=ds.table_relation or [],
                tables=[dict(id=str(t.id), name=t.table_name, checked=t.checked,
                             original_comment=t.table_comment, custom_comment=t.custom_comment) for t in tables],
                fields=[dict(id=str(f.id), table_id=str(f.table_id), name=f.field_name,
                             type=f.field_type, checked=f.checked,
                             original_comment=f.field_comment, custom_comment=f.custom_comment) for f in fields])


class NoteUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    custom_comment: str = Field(max_length=50000)
    expected_comment: str | None


@router.put('/{ds_id}/{kind}/{item_id}')
def save_note(ds_id: int, kind: Literal['table', 'field'], item_id: int, body: NoteUpdate,
              session: SessionDep, user: CurrentUser):
    datasource(session, user, ds_id)
    model = CoreTable if kind == 'table' else CoreField
    item = session.get(model, item_id)
    if not item or item.ds_id != ds_id:
        raise HTTPException(404, '该表或字段不属于当前数据源')
    table_id = item.id if kind == 'table' else item.table_id
    # Compare and update atomically, including edits made in the original datasource page.
    result = session.execute(update(model).where(model.id == item_id, model.ds_id == ds_id,
        model.custom_comment == body.expected_comment).values(custom_comment=body.custom_comment))
    if result.rowcount != 1:
        session.rollback()
        raise HTTPException(409, '该备注已被其他页面修改，请刷新后重新编辑')
    session.commit()
    from apps.datasource.crud.datasource import run_save_table_embeddings, run_save_ds_embeddings
    run_save_table_embeddings([table_id])
    run_save_ds_embeddings([ds_id])
    return dict(custom_comment=body.custom_comment)
