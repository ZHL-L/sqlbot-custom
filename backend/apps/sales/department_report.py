"""Output contract for the product department summary table."""
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.lineage import lineage
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.simplify import simplify

from apps.mcp.sales_access import SalesQueryRejected
from apps.sales.tables import named_organization_ids


REPORT_COLUMNS = {
    'product_dept_name': '产品部门',
    'total_quantity': '数量',
    'total_revenue': '收入',
    'total_cost': '成本',
    'total_special_reward': '特别奖励',
    'gross_profit': '毛利润',
    'gross_profit_rate': '毛利润率',
}

ORDER_COST_RULES = (
    '以销售订单FID为主体，先按订单分别汇总销售数量、财务收入、普通应付、其他应付，'
    '把各自每单一行的结果左关联销售订单，最后按产品部门汇总。'
    '部门收入为各订单收入之和，不能取部门最大订单收入。'
    '两类应付都只累计可归属到具体订单的明细，忽略无匹配单据。'
    '只有案件键可用时，先在销售订单中确认非零案件键唯一对应一单，再关联应付；'
    '同案多单且没有更精确关联的费用直接忽略，不分摊、不另列。'
    '无应付的销售订单仍计数量和收入，对应费用计零。特别奖励已含在其他应付中，只单列一次。'
)

DEPARTMENT_GRAIN = (
    '本次报表按销售订单的产品部门汇总。用 T_SAL_ORDER.F_ND_PRODUCTDEPTID '
    '关联 ND_V_ProductDepartment.FENTRYID，使用该部门的 FName AS product_dept_name。'
    '每个产品部门一行；时间区间仅用于筛选，只有明确要求逐月等拆分时才增加时间分组。'
    '组织授权只限定可统计的订单，不作为结果分组。'
)


def uses_department_grain(question):
    text = re.sub(r'\s+', '', question or '')
    summary = bool(re.search(r'指标完成|业绩汇总', text))
    if not summary:
        return False
    if re.search(r'(?:按(?:照)?|各(?:个)?|每个)(?:销售组织|组织|机构|公司(?!事务部)|员工|业务员|客户|销售员|产品类别)', text):
        return False
    if '产品部门' in text:
        return True
    if re.search(r'员工|业务员|销售员|注册地|客户维度|机构排名|公司排名|公司维度|公司名称', text):
        return False
    if re.search(r'机构|公司(?!事务部)|销售组织', text):
        return False
    return summary


def is_department_report(question):
    return uses_department_grain(question) and not re.search(
        r'只看|只要|仅看|仅需|只显示|只统计', question)


def named_summary_question(question):
    text = re.sub(r'\s+', '', question or '')
    if not re.search(r'业绩|指标', text) or not re.search(r'公司|机构|销售组织', text):
        return False
    # Explicit dimensions and requests for individual metrics take precedence.
    return not re.search(r'员工|业务员|销售员|客户|排名|只看|只要|仅看|仅需|只显示|只统计|'
                         r'(?:按(?:照)?|各(?:个)?|每个)(?:机构|公司|销售组织)|'
                         r'业绩金额|业绩总额|数量|收入|成本|特别奖励|毛利|完成率', text)


def configured_org_columns(note):
    """Read the named-organization report projection from the order table note."""
    for paragraph in (note or '').splitlines():
        rule = re.search(r'(?:指定|点名|某个|某家)(?:公司|机构).*', paragraph)
        if not rule:
            continue
        projection = re.search(r'(?:列出|列示|输出|展示)(?:各|每个)?产品部门[的、，：:\s]+([^。；;\n]+)', rule[0])
        if projection:
            labels = re.split(r'[、，,及和\s]+', projection[1].strip())
            aliases = {label: alias for alias, label in REPORT_COLUMNS.items()}
            if labels and all(label in aliases for label in labels):
                return {alias: REPORT_COLUMNS[alias] for alias in
                        ['product_dept_name', *(aliases[label] for label in labels)]}
    return None


def org_filter_instruction(question):
    ids = sorted(named_organization_ids(question))
    if ids:
        return '本题限定订单 T_SAL_ORDER.FSALEORGID IN (' + ', '.join(map(str, ids)) + ')。'
    return '按题中机构名称精确限定销售订单的销售组织。'


def annual_order_source(question, current_year):
    """Canonical order population for a single whole calendar year."""
    years = re.findall(r'今年|本年(?:度)?|去年|明年|(?!0000)\d{4}年', question)
    ids = sorted(named_organization_ids(question))
    if len(years) != 1 or not ids or re.search(r'月|季度|半年|截至|至今|以来|同期|同比|环比|年初|年末|至|到|之前|之后', question):
        return None
    term = years[0]
    year = int(term[:4]) if term[0].isdigit() else current_year + {'去年': -1, '明年': 1}.get(term, 0)
    if not 1 <= year < 9999:
        return None
    return f"""SELECT o.FID, o.F_ND_CASEID, o.F_ND_PRODUCTDEPTID
FROM dbo.T_SAL_ORDER AS o
WHERE o.FSALEORGID IN ({', '.join(map(str, ids))})
  AND o.F_ND_CASEID <> 0
  AND EXISTS (
    SELECT 1 FROM dbo.T_PUR_REQUISITION AS pr
    WHERE pr.F_ND_CASEID = o.F_ND_CASEID
    GROUP BY pr.F_ND_CASEID
    HAVING MIN(pr.FAPPROVEDATE) >= '{year:04}-01-01'
       AND MAX(pr.FAPPROVEDATE) < '{year + 1:04}-01-01'
       AND MONTH(MIN(pr.FAPPROVEDATE)) = MONTH(MAX(pr.FAPPROVEDATE))
  )"""


def _normalized_order_source(source):
    # Work on a copy: the model's SQL is what gets executed and shown in the UI.
    tree = qualify(source.copy(), dialect='tsql', canonicalize_table_aliases=True)
    for test in list(tree.find_all(exp.In)):
        if len(test.expressions) == 1 and isinstance(test.expressions[0], exp.Literal):
            test.replace(exp.EQ(this=test.this.copy(), expression=test.expressions[0].copy()))
    return simplify(tree, dialect='tsql').sql(dialect='tsql', normalize=True, identify=True, comments=False)


def validate_annual_source(query, source_sql):
    source = query.args.get('from_') or query.args.get('from')
    table = source.this if source else None
    ctes = [cte for cte in query.ctes if cte.alias_or_name.lower() == 'report_orders']
    if not isinstance(table, exp.Table) or table.db or table.name.lower() != 'report_orders' or len(ctes) != 1:
        raise SalesQueryRejected('年度报表的最终 SELECT 必须直接 FROM report_orders，再关联部门和每单金额。')
    expected = sqlglot.parse_one(source_sql, read='tsql')
    if _normalized_order_source(ctes[0].this) != _normalized_order_source(expected):
        raise SalesQueryRejected('年度订单范围与配置不一致，请核对销售组织、订单与采购申请的案件关联、审核日期起止及归月条件。')
    for col in query.find_all(exp.Column):
        if col.name.lower() in {'fdate', 'fapprovedate', 'fsaleorgid'} and col.find_ancestor(exp.CTE) is not ctes[0]:
            if col.find_ancestor(exp.Predicate):
                raise SalesQueryRejected('年度报表只在 report_orders 限定机构和期间，案件唯一性按全部订单判断。')


def _column_origins(query, alias):
    root = lineage(alias, query, schema={}, dialect='tsql')
    # sqlglot renders lineage leaf paths in its own SQL dialect, including quotes.
    return {(node.expression.name.lower(), exp.to_column(node.name).name.lower())
            for node in root.walk() if not node.downstream}


def validate_department_sql(sql, full_table, columns=REPORT_COLUMNS, annual_source=None):
    department_name = ('nd_v_productdepartment', 'fname')
    department_keys = {department_name, ('nd_v_productdepartment', 'fentryid'),
                       ('t_sal_order', 'f_nd_productdeptid')}
    try:
        query = sqlglot.parse_one(sql, read='tsql')
        if full_table:
            report_table([name.lower() for name in query.named_selects], '', columns)
        if annual_source:
            validate_annual_source(query, annual_source)
        if _column_origins(query, 'product_dept_name') != {department_name}:
            raise SalesQueryRejected('结果列必须来源于产品部门名称。' + DEPARTMENT_GRAIN)
        group = query.args.get('group')
        if group and isinstance(query, exp.Select):
            keys = set()
            for expr in group.expressions:
                probe = query.select(expr.copy().as_('_report_group_key'))
                keys.update(_column_origins(probe, '_report_group_key'))
            if not keys.intersection(department_keys) or any(
                    table == 't_org_organizations_l' or field == 'fsaleorgid' for table, field in keys):
                raise SalesQueryRejected('汇总分组与销售订单的产品部门不一致。' + DEPARTMENT_GRAIN)
    except SqlglotError as exc:
        raise SalesQueryRejected('无法核对产品部门结果列。' + DEPARTMENT_GRAIN) from exc


def report_table(fields, title, columns=REPORT_COLUMNS):
    missing = [label for field, label in columns.items() if field not in fields]
    if missing:
        raise SalesQueryRejected('产品部门报表缺少结果列：' + '、'.join(missing))
    ordered = [*columns, *(field for field in fields if field not in columns)]
    return {'type': 'table', 'title': title, 'columns': [
        {'name': REPORT_COLUMNS.get(field, field), 'value': field} for field in ordered]}
