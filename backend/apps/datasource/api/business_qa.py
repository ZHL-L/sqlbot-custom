"""Admin-only regression cases. Each run uses current web-configured semantics."""
import datetime
import threading
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select, insert, update, delete

from apps.datasource.api.business_metadata import administrator, datasource
from apps.datasource.qa_checks import CaseInput
from apps.datasource.qa_tables import cases, runs
from common.core.deps import SessionDep, CurrentUser

router = APIRouter(prefix='/business-qa', tags=['Business Q&A tests'], dependencies=[Depends(administrator)])
# One expensive test at a time per application worker; frontend batch runs sequentially.
execution_slot = threading.Lock()


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def owned_case(session, user, case_id):
    row = session.execute(select(cases).where(cases.c.id == case_id,
        cases.c.workspace_id == user.oid)).mappings().first()
    if not row:
        raise HTTPException(404, '测试案例不存在')
    ds = datasource(session, user, row['datasource_id'])
    return row, ds


@router.get('/sources/{ds_id}/cases')
def list_cases(ds_id: int, session: SessionDep, user: CurrentUser):
    datasource(session, user, ds_id)
    return [dict(id=r['id'], **r['config'], updated_at=r['updated_at']) for r in session.execute(
        select(cases).where(cases.c.datasource_id == ds_id, cases.c.workspace_id == user.oid)
        .order_by(cases.c.updated_at.desc())).mappings()]


@router.post('/sources/{ds_id}/cases')
def add_case(ds_id: int, body: CaseInput, session: SessionDep, user: CurrentUser):
    ds = datasource(session, user, ds_id)
    validate_reference(body, ds)
    case_id = uuid.uuid4().hex
    session.execute(insert(cases).values(id=case_id, workspace_id=user.oid, datasource_id=ds_id,
        config=body.model_dump(), updated_at=now()))
    session.commit()
    return dict(id=case_id)


def validate_reference(body, ds):
    if body.reference_sql:
        from apps.db.db import check_sql_read
        safe, reason = check_sql_read(body.reference_sql, ds)
        if not safe:
            raise HTTPException(422, '标准 SQL 必须为只读查询：' + reason)


@router.put('/cases/{case_id}')
def edit_case(case_id: str, body: CaseInput, session: SessionDep, user: CurrentUser):
    _, ds = owned_case(session, user, case_id)
    validate_reference(body, ds)
    session.execute(update(cases).where(cases.c.id == case_id).values(config=body.model_dump(), updated_at=now()))
    session.commit()
    return dict(id=case_id)


@router.delete('/cases/{case_id}')
def remove_case(case_id: str, session: SessionDep, user: CurrentUser):
    owned_case(session, user, case_id)
    session.execute(delete(runs).where(runs.c.case_id == case_id))
    session.execute(delete(cases).where(cases.c.id == case_id))
    session.commit()
    return dict(success=True)


@router.get('/cases/{case_id}/runs')
def history(case_id: str, session: SessionDep, user: CurrentUser):
    _, ds = owned_case(session, user, case_id)
    from apps.chat.models.chat_model import Chat
    from apps.sales.guards import web_context, web_scope
    from apps.sales.policy import get_policy
    if get_policy().protects(ds.id):
        web_scope(session, user, ds.id)
    results = []
    for row in session.execute(select(runs).where(runs.c.case_id == case_id,
        runs.c.workspace_id == user.oid).order_by(runs.c.created_at.desc()).limit(20)).mappings():
        result = row['result']
        if result.get('chat_id'):
            chat = session.get(Chat, int(result['chat_id']))
            if not chat:
                continue
            # Revalidate saved conversation scope before returning stored results.
            web_context(session, user, chat)
        results.append(dict(id=row['id'], created_at=row['created_at'], **result))
    return results


@router.post('/cases/{case_id}/run')
def execute(case_id: str, session: SessionDep, user: CurrentUser):
    row, ds = owned_case(session, user, case_id)
    if not execution_slot.acquire(blocking=False):
        raise HTTPException(409, '已有测试正在运行，请稍后再试')
    started = time.monotonic()
    run_id, created = uuid.uuid4().hex, now()
    try:
        from apps.datasource.qa_runner import run_case
        try:
            report = run_case(session, user, ds, CaseInput(**row['config']))
        except Exception as exc:
            session.rollback()
            report = dict(status='error', error=str(exc), checks=[])
        report.update(config=row['config'], seconds=round(time.monotonic() - started, 2))
        report = jsonable_encoder(report)
        session.execute(insert(runs).values(id=run_id, case_id=case_id, workspace_id=user.oid,
            datasource_id=ds.id, created_at=created, result=report))
        session.commit()
        return dict(id=run_id, created_at=created, **report)
    finally:
        execution_slot.release()
