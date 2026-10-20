"""Fresh web-managed metadata shared by web and WeCom questions."""
from apps.mcp.sales_dataset import OWNED_TABLES, ACCESS_NOTES
from apps.mcp.sales_access import SalesQueryRejected
import re


def prompt_fields(objects, relations):
    """Reduce model context only; execution authorization keeps the full catalog."""
    endpoints = {(str(e.get(side, {}).get('cell')), str(e.get(side, {}).get('port')))
                 for e in relations if e.get('shape') == 'edge' for side in ('source', 'target')}
    notes = '\n'.join([obj.table.custom_comment or '' for obj in objects] +
                      [f.custom_comment or '' for obj in objects for f in obj.fields])
    references = set(re.findall(r'[A-Za-z_][A-Za-z_0-9]*', notes.lower()))
    return {str(obj.table.id): [f for f in obj.fields if
            (f.custom_comment or '').strip() or
            (str(obj.table.id), str(f.id)) in endpoints or f.field_name.lower() in references]
            for obj in objects}


def metadata(session, user, ds, scope):
    from apps.datasource.crud.datasource import get_table_obj_by_ds
    objects = get_table_obj_by_ds(session, user, ds)
    return [obj for obj in objects if obj.fields and
            (scope.org_ids is None or obj.table.table_name.lower() in OWNED_TABLES)]


def build_schema(session, user, ds, scope):
    from apps.datasource.models.datasource import CoreDatasource
    # Relations can be edited while a chat object still holds an old datasource.
    ds = session.get(CoreDatasource, ds.id, populate_existing=True)
    if ds is None:
        raise SalesQueryRejected('数据源不存在')
    objects = metadata(session, user, ds, scope)
    if not objects:
        raise SalesQueryRejected('没有已启用且具有权限映射的数据表')
    lines, tables, fields = [ACCESS_NOTES], {}, {}
    selected = prompt_fields(objects, ds.table_relation or [])
    from .tables import ORGANIZATIONS
    labels = dict(ORGANIZATIONS)
    scope_text = '全部已授权组织' if scope.org_ids is None else '、'.join(
        f'{labels.get(i, "组织")}（{i}）' for i in scope.org_ids)
    lines.append(f'本次查询范围：{scope_text}。未指定机构的排名、前十、后十、零业绩等问题，均在此范围内统计；不要追问用户选择机构。后端强制执行权限过滤。')
    for obj in objects:
        table = obj.table
        kept = selected[str(table.id)]
        if not kept:
            continue
        tables[str(table.id)] = table.table_name
        lines.append(f'# Table: {obj.schema}.{table.table_name}\n{table.custom_comment or table.table_comment or ""}')
        for field in kept:
            fields[str(field.id)] = (str(table.id), field.field_name)
            lines.append(f'({field.field_name}:{field.field_type}, {field.custom_comment or field.field_comment or ""})')
    for edge in ds.table_relation or []:
        if edge.get('shape') != 'edge':
            continue
        source, target = edge.get('source', {}), edge.get('target', {})
        left, right = fields.get(str(source.get('port'))), fields.get(str(target.get('port')))
        if left and right and left[0] == str(source.get('cell')) and right[0] == str(target.get('cell')):
            lines.append(f'{tables[left[0]]}.{left[1]}={tables[right[0]]}.{right[1]}')
    if not tables:
        raise SalesQueryRejected('请先在网页配置业务字段备注或表关联')
    # Prompt field reduction must not redefine the execution allowlist. These
    # objects have already passed enabled-table and organization-mapping checks.
    return '\n'.join(lines), [obj.table.table_name for obj in objects]


def load_query_catalog(ds, context):
    from common.core.db import engine
    from sqlmodel import Session
    from apps.datasource.models.datasource import CoreDatasource
    from apps.sales.conversations import account_user
    with Session(engine) as session:
        stored = session.get(CoreDatasource, ds.id)
        if not stored:
            raise SalesQueryRejected('数据源不存在')
        user = account_user(session, context.sqlbot_user, stored.oid)
        objects = metadata(session, user, stored, context.scope)
        if not objects:
            raise SalesQueryRejected('没有已启用且具有权限映射的数据表')
        return ({obj.table.table_name: [f.field_name for f in obj.fields] for obj in objects},
                objects[0].schema or 'dbo')
