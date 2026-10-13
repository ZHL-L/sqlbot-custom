"""Fresh web-managed metadata shared by web and WeCom questions."""
from apps.mcp.sales_dataset import OWNED_TABLES, ACCESS_NOTES
from apps.mcp.sales_access import SalesQueryRejected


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
    for obj in objects:
        table = obj.table
        tables[str(table.id)] = table.table_name
        lines.append(f'# Table: {obj.schema}.{table.table_name}\n{table.custom_comment or table.table_comment or ""}')
        for field in obj.fields:
            fields[str(field.id)] = (str(table.id), field.field_name)
            lines.append(f'({field.field_name}:{field.field_type}, {field.custom_comment or field.field_comment or ""})')
    for edge in ds.table_relation or []:
        if edge.get('shape') != 'edge':
            continue
        source, target = edge.get('source', {}), edge.get('target', {})
        left, right = fields.get(str(source.get('port'))), fields.get(str(target.get('port')))
        if left and right and left[0] == str(source.get('cell')) and right[0] == str(target.get('cell')):
            lines.append(f'{tables[left[0]]}.{left[1]}={tables[right[0]]}.{right[1]}')
    return '\n'.join(lines), list(tables.values())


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
