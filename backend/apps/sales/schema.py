"""Fresh web-managed metadata shared by web and WeCom questions."""
from apps.mcp.sales_dataset import ACCESS_NOTES
from apps.mcp.sales_access import SalesQueryRejected
import re


OUTPUT_GRAIN_RULES = """
【统计结果的输出粒度】
先根据当前问题确定指标、时间范围和最终分组维度，再生成SQL；关联表的粒度、字段备注中的业务员计算示例和历史SQL，不决定最终输出粒度。
指标完成情况、业绩汇总未指定机构和业务维度时，默认按销售订单的产品部门汇总。比如“1~5月份指标完成情况及业绩汇总”是该期间每个产品部门一行。
指定机构的筛选方式和默认分组维度以当前数据源的销售订单表备注为准。
“每个机构/各机构/按机构的业绩统计、业绩总额”默认以机构为最终分组，一家机构一行，输出机构名称和业绩金额；不要输出员工编号、员工姓名，也不要在最终结果按员工ID分组。
业务员和拆分表可以参与机构归属、金额计算或权限过滤，也可以先在CTE中按业务员汇总，但最终必须再按机构稳定ID及名称汇总金额。机构同名不能合并为同一个机构。
示例：“7月份每个机构的业绩统计”→按现有业务口径计算七月业绩，最终按机构汇总SUM(金额)；不是列出七月各业务员业绩后重复显示机构名称。
只有用户要求“每个业务员、员工排名、人员明细、机构内各业务员”等人员维度时，才以人员为输出粒度；如要求“每个注册地内按机构统计”，则以注册地和机构组合为粒度，不能丢掉注册地。
分组要求不改变业务指标、审核/确认日期口径、员工资格规则或机构权限，不自动引入公司注册产品筛选。业绩金额采用已有金额口径；公司注册数量采用已有数量口径，两者不能混用。
汇总金额应先SUM再ROUND，避免逐人舍入导致总额误差；预先汇总的金额不可再关联一对多订单明细导致重复累计。
输出前核对最外层SELECT和GROUP BY：每行是否对应用户要求的维度，是否意外带入了人员或订单明细。仅隐藏员工列、依赖图表再次聚合或使用DISTINCT，都不能代替正确的机构汇总。
""".strip()


def prompt_fields(objects, relations, question=''):
    """Reduce model context only; execution authorization keeps the full catalog."""
    endpoints = {(str(e.get(side, {}).get('cell')), str(e.get(side, {}).get('port')))
                 for e in relations if e.get('shape') == 'edge' for side in ('source', 'target')}
    notes = '\n'.join([obj.table.custom_comment or '' for obj in objects] +
                      [f.custom_comment or '' for obj in objects for f in obj.fields or []])
    if not notes.strip() and not endpoints:
        return {str(obj.table.id): obj.fields or [] for obj in objects}
    references = set(re.findall(r'[a-z_][a-z_0-9]*', (notes + '\n' + (question or '')).lower()))
    return {str(obj.table.id): [f for f in obj.fields or [] if
            (f.custom_comment or '').strip() or
            (str(obj.table.id), str(f.id)) in endpoints or f.field_name.lower() in references]
            for obj in objects}


def metadata(session, user, ds, scope):
    from apps.datasource.crud.datasource import get_table_obj_by_ds
    objects = get_table_obj_by_ds(session, user, ds)
    # Organization grants restrict records, not the enabled table catalog.
    return [obj for obj in objects if obj.fields]


class QueryCatalog(dict):
    """Enabled/column-authorized metadata plus administrator-saved joins."""
    def __init__(self, objects, relations):
        super().__init__({obj.table.table_name: [f.field_name for f in obj.fields]
                          for obj in objects})
        endpoints = {(str(obj.table.id), str(f.id)): (obj.table.table_name, f.field_name)
                     for obj in objects for f in obj.fields}
        self.scope_relations = []
        for edge in relations or []:
            if edge.get('shape') != 'edge':
                continue
            source, target = edge.get('source', {}), edge.get('target', {})
            left = endpoints.get((str(source.get('cell')), str(source.get('port'))))
            right = endpoints.get((str(target.get('cell')), str(target.get('port'))))
            if left and right and left[0] != right[0]:
                self.scope_relations.append((*left, *right))


def build_schema(session, user, ds, scope, question=''):
    from apps.datasource.models.datasource import CoreDatasource
    # Relations can be edited while a chat object still holds an old datasource.
    ds = session.get(CoreDatasource, ds.id, populate_existing=True)
    if ds is None:
        raise SalesQueryRejected('数据源不存在')
    objects = metadata(session, user, ds, scope)
    if not objects:
        raise SalesQueryRejected('没有已启用且有访问权限的数据表')
    lines, tables, fields = [ACCESS_NOTES, OUTPUT_GRAIN_RULES], {}, {}
    selected = prompt_fields(objects, ds.table_relation or [], question)
    from .tables import ORGANIZATIONS
    labels = dict(ORGANIZATIONS)
    scope_text = '全部已授权组织' if scope.org_ids is None else '、'.join(
        f'{labels.get(i, "组织")}（{i}）' for i in scope.org_ids)
    lines.append(f'本次查询范围：{scope_text}。未指定机构的排名、前十、后十、零业绩等问题，均在此范围内统计；不要追问用户选择机构。后端强制执行权限过滤。')
    for obj in objects:
        table = obj.table
        kept = selected[str(table.id)]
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
    # objects have already passed enabled-table and column permission checks.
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
            raise SalesQueryRejected('没有已启用且有访问权限的数据表')
        return (QueryCatalog(objects, stored.table_relation),
                objects[0].schema or 'dbo')
