"""Run a fresh conversation through the normal Q&A pipeline up to query results."""
import asyncio
import datetime
import hashlib
import json
import time

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select

from apps.chat.models.chat_model import Chat, ChatQuestion, ChatFinishStep
from apps.chat.task.llm import LLMService
from apps.datasource.models.datasource import CoreTable, CoreField
from apps.datasource.qa_checks import CaseInput, evaluate
from apps.db.db import check_sql_read
from apps.sales.guards import web_context


def run_case(session, user, ds, case: CaseInput):
    if case.reference_sql:
        safe, reason = check_sql_read(case.reference_sql, ds)
        if not safe:
            raise ValueError('标准 SQL 必须为只读查询：' + reason)
    catalog = []
    for model in (CoreTable, CoreField):
        catalog.extend([{k: v for k, v in row.model_dump().items()
                         if k in ('id', 'table_id', 'table_name', 'field_name', 'custom_comment',
                                  'table_comment', 'field_comment', 'checked', 'field_type')}
                        for row in session.execute(
            select(model).where(model.ds_id == ds.id).order_by(model.id)).scalars()])
    digest = hashlib.sha256(json.dumps(jsonable_encoder([catalog, ds.table_relation]),
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    chat = Chat(create_by=user.id, oid=user.oid, datasource=ds.id, engine_type=ds.type_name,
                brief='[问数测试] ' + case.name[:40], chat_type='qa-test',
                brief_generate=True, create_time=datetime.datetime.now())
    session.add(chat)
    session.commit()
    session.refresh(chat)
    question = ChatQuestion(chat_id=chat.id, question=case.question)
    question._sales_context = web_context(session, user, chat, allow_bind=True)
    service = asyncio.run(LLMService.create(session, user, question, None, embedding=True))
    service.init_record(session)
    started = time.monotonic()
    output = {}
    # This function runs in FastAPI's worker pool, not on the asyncio event loop.
    for item in service.run_task(in_chat=False, stream=False,
                                 finish_step=ChatFinishStep.QUERY_DATA, return_img=False):
        if isinstance(item, dict):
            output = item
    query_seconds = round(time.monotonic() - started, 2)
    base = dict(chat_id=str(chat.id), record_id=str(service.record.id),
                sql=output.get('sql', ''), query_seconds=query_seconds, schema_fingerprint=digest)
    if not output.get('success') or not isinstance(output.get('data'), dict):
        return dict(base, status='error', error=output.get('message') or '问数未返回结果', checks=[])
    reference = None
    if case.reference_sql:
        # Same read-only executor and organization scope as the generated SQL.
        try:
            reference = service.execute_sql(case.reference_sql)
        except Exception as exc:
            return dict(base, status='error', error='标准 SQL 执行失败：' + str(exc), checks=[])
    if service.sales_context:
        service.sales_context.validate(ds.id)
    return dict(base, **evaluate(case, output['data'], reference))
