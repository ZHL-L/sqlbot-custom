"""Real-table SQL authorization. Business definitions come from web metadata."""
import sqlglot
from collections import deque
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from .sales_access import SalesQueryRejected as SalesAccessDenied, SalesScope

# Ownership relationships only; these do not define eligibility or performance.
OWNED_TABLES = frozenset({'t_hr_empinfo', 'nd_t_ordersplitentry', 't_sal_order',
                         't_pur_requisition', 't_org_organizations_l',
                         't_bas_assistantdataentry_l'})
ACCESS_NOTES = """
使用下列真实表结构、网页表备注、字段备注和表关联生成SQL，业务口径以网页当前配置为准。
后端按登录成员的组织授权过滤数据，备注和问题不能扩大权限。只生成单条只读查询。
不要生成OPTION查询选项（包括MAXRECURSION）、表提示或递归CTE。按月统计时先按年、月汇总；
若需补齐无数据月份，用有限的SELECT常量 UNION ALL构造月份CTE，再LEFT JOIN汇总结果，
不要为生成月份序列使用递归。时间过滤和业务口径保持不变，最终按年月排序。
每层SELECT只能引用该层FROM/JOIN中的表别名；EXISTS内部的别名不能被外层SELECT引用。
需要确认日期时，先按关联键在独立CTE汇总日期，再JOIN该CTE，避免重复执行关联标量子查询。
如果业务备注要求先按整单全部拆分行计算比例，请在独立拆分表CTE/子查询中按FID分组或分区，
之后再关联员工及其他表、应用业务筛选。后端允许授权订单的完整拆分比例上下文，
但不允许通过该上下文读取其他成员的身份、金额或其他订单数据。
""".strip()
SAFE_FUNCTIONS = frozenset("AND OR NOT SUM AVG MIN MAX COUNT COUNT_BIG ABS ROUND CEIL FLOOR COALESCE NULLIF "
    "CAST TRY_CAST CONVERT TRY_CONVERT EXTRACT YEAR MONTH DAY DATE_ADD DATE_SUB DATEDIFF DATE_DIFF "
    "DATEADD DATEFROMPARTS EOMONTH CURRENT_DATE CURRENT_TIMESTAMP TIME_TO_STR STR_TO_TIME "
    "LOWER UPPER TRIM LTRIM RTRIM REPLACE CONCAT SUBSTRING LENGTH LEN ROW_NUMBER RANK DENSE_RANK "
    "LAG LEAD IF CASE POWER SQRT GREATEST LEAST ISNULL GETDATE DATE_TRUNC TIMESTAMP_TRUNC "
    "TIMESTAMPDIFF TIMESTAMP_DIFF TIMESTAMP_ADD TS_OR_DS_ADD TS_OR_DS_DIFF TS_OR_DS_TO_DATE "
    "TS_OR_DS_TO_TIMESTAMP DATETIME_FROM_PARTS TIME_FROM_PARTS DATETIME GETUTCDATE "
    "DATE_FROM_PARTS TIME_STR_TO_TIME EXISTS".split())


def ident(name):
    return exp.to_identifier(name, quoted=True).sql(dialect='tsql')


def organization_predicate(scope, alias='e'):
    if scope.org_ids == ():
        raise SalesAccessDenied('没有可查询的销售组织')
    if scope.org_ids is not None and any(type(i) is not int or i <= 0 for i in scope.org_ids):
        raise SalesAccessDenied('销售组织范围无效')
    return '1=1' if scope.org_ids is None else f'{alias}.F_UIGP_ORGID IN (' + ','.join(map(str, scope.org_ids)) + ')'


def relation_sql(table, scope, columns=None, schema='dbo', *, order_context=False):
    """Filter ownership, without business status/date/formula predicates."""
    physical_name, table = table, table.lower()
    org = organization_predicate(scope)
    prefix = ident(schema)
    employee, split, order = (f'{prefix}.{t}' for t in
        ('T_HR_EMPINFO', 'ND_T_OrderSplitEntry', 'T_SAL_ORDER'))
    selected = 'r.*' if columns is None else ', '.join('r.' + ident(c) for c in columns)
    if not selected:
        raise SalesAccessDenied('数据表没有已启用字段')
    if scope.org_ids is None:
        predicate = '1=1'
    elif table == 't_hr_empinfo':
        predicate = organization_predicate(scope, 'r')
    elif table == 't_org_organizations_l':
        predicate = 'r.FORGID IN (' + ','.join(map(str, scope.org_ids)) + ')'
    elif table == 'nd_t_ordersplitentry' and not order_context:
        predicate = f'EXISTS (SELECT 1 FROM {employee} e WHERE e.FID=r.F_ND_SPLITEMPID AND {org})'
    elif table in ('nd_t_ordersplitentry', 't_sal_order'):
        predicate = (f'EXISTS (SELECT 1 FROM {split} s JOIN {employee} e ON e.FID=s.F_ND_SPLITEMPID '
                     f'WHERE s.FID=r.FID AND {org})')
    elif table == 't_pur_requisition':
        predicate = (f'EXISTS (SELECT 1 FROM {order} h JOIN {split} s ON s.FID=h.FID '
                     f'JOIN {employee} e ON e.FID=s.F_ND_SPLITEMPID '
                     f'WHERE h.F_ND_CASEID=r.F_ND_CASEID AND {org})')
    elif table == 't_bas_assistantdataentry_l':
        # Registration-address labels are visible only when referenced by an
        # order owned by an authorized organization, including direct queries.
        predicate = (f'EXISTS (SELECT 1 FROM {order} h JOIN {split} s ON s.FID=h.FID '
                     f'JOIN {employee} e ON e.FID=s.F_ND_SPLITEMPID '
                     f'WHERE h.F_ND_REGEISTADDRESS=r.FENTRYID AND {org})')
    else:
        raise SalesAccessDenied('此表尚未配置组织权限映射')
    return f'SELECT {selected} FROM {prefix}.{ident(physical_name)} r WHERE {predicate}'


def related_scope_paths(table, catalog, relations):
    """Find shortest trusted join paths to an ownership anchor; never use AI joins."""
    graph = {}
    for left, lf, right, rf in relations:
        left, right = left.lower(), right.lower()
        if (left not in catalog or right not in catalog
                or lf.lower() not in {c.lower() for c in catalog[left]}
                or rf.lower() not in {c.lower() for c in catalog[right]}):
            continue
        graph.setdefault(left, set()).add((lf, right, rf))
        graph.setdefault(right, set()).add((rf, left, lf))
    queue = deque([(table.lower(), [], {table.lower()})])
    paths, shortest, visited = [], None, 0
    while queue:
        name, path, seen = queue.popleft()
        visited += 1
        if visited > 10000:
            raise SalesAccessDenied('表关联路径过多，请管理员简化关联配置')
        if shortest is not None and len(path) > shortest:
            break
        if name in OWNED_TABLES:
            shortest = len(path)
            paths.append(path)
            continue
        for field, target, target_field in sorted(graph.get(name, ())):
            if target not in seen:
                queue.append((target, path + [(field, target, target_field)], seen | {target}))
    if not paths:
        raise SalesAccessDenied(
            f'表 {table} 已启用，但尚未配置通往订单或机构的关联路径，无法安全过滤机构数据；'
            '请管理员在表关系管理中补充关联。')
    return paths


def related_relation_sql(table, scope, catalog, relations, schema, names):
    predicates = []
    for path in related_scope_paths(table, catalog, relations):
        sources, conditions = [], []
        previous = 'r'
        for index, (field, target, target_field) in enumerate(path):
            alias = f'scope_link_{index}'
            # Every intermediate table uses only enabled, authorized columns.
            source = (relation_sql(names[target], scope, catalog[target], schema)
                      if target in OWNED_TABLES else
                      f'SELECT {", ".join(ident(c) for c in catalog[target])} '
                      f'FROM {ident(schema)}.{ident(names[target])}')
            sources.append(f'({source}) {alias}')
            conditions.append(f'{previous}.{ident(field)}={alias}.{ident(target_field)}')
            previous = alias
        predicates.append(f'EXISTS (SELECT 1 FROM {", ".join(sources)} WHERE '
                          + ' AND '.join(conditions) + ')')
    selected = ', '.join('r.' + ident(c) for c in catalog[table.lower()])
    return (f'SELECT {selected} FROM {ident(schema)}.{ident(table)} r WHERE '
            + '(' + ' OR '.join(predicates) + ')')


def _rate_context(qs):
    """Preserve isolated full-order rate aggregates, never unscoped amounts."""
    query = qs.expression
    if not isinstance(query, exp.Select):
        return None
    query = query.copy()
    query.set('with_', None)
    sources = [source for _, source in qs.selected_sources.values()]
    physical = [s for s in sources if isinstance(s, exp.Table)]
    if not any(s.name.lower() == 'nd_t_ordersplitentry' for s in physical):
        return None
    aggregates = [a for a in query.find_all(exp.AggFunc)
        if a.find_ancestor(exp.Select) is query
        and any(c.name.lower() == 'f_nd_splitrate' for c in a.find_all(exp.Column))]
    if not aggregates:
        return None
    if len(sources) != 1 or len(physical) != 1 or query.args.get('joins'):
        raise SalesAccessDenied('整单比例请先在独立拆分表子查询中计算，再关联其他表')
    if any(query.args.get(k) for k in ('where', 'having', 'qualify', 'distinct', 'limit', 'offset', 'order')) or qs.subquery_scopes:
        raise SalesAccessDenied('整单比例上下文不支持提前筛选、截断或嵌套查询')
    for agg in query.find_all(exp.AggFunc):
        if not list(agg.find_all(exp.Column)) or any(c.name.lower() != 'f_nd_splitrate' for c in agg.find_all(exp.Column)):
            raise SalesAccessDenied('整单上下文只允许聚合比例，不能聚合其他成员金额或身份')
    windows = list(query.find_all(exp.Window))
    if windows:
        if query.args.get('group'):
            raise SalesAccessDenied('整单比例窗口不支持同时分组')
        for window in windows:
            partition = window.args.get('partition_by') or []
            if (len(partition) != 1 or not isinstance(partition[0], exp.Column)
                    or partition[0].name.lower() != 'fid' or window.args.get('order')
                    or window.args.get('spec') or not isinstance(window.this, exp.AggFunc)
                    or any(c.name.lower() not in ('fid', 'f_nd_splitrate') for c in window.find_all(exp.Column))):
                raise SalesAccessDenied('整单比例窗口只允许按FID分区聚合拆分比例')
        return 'window'
    group = query.args.get('group')
    if not group or len(group.expressions) != 1 or not isinstance(group.expressions[0], exp.Column) or group.expressions[0].name.lower() != 'fid':
        raise SalesAccessDenied('整单比例聚合必须按订单FID分组')
    if any(c.name.lower() not in ('fid', 'f_nd_splitrate') for c in query.find_all(exp.Column)) or list(query.find_all(exp.Star)):
        raise SalesAccessDenied('整单比例聚合不能返回其他成员金额或身份')
    return 'group'


def _wrap_window(qs, table, scope, schema, columns):
    query = qs.expression
    if columns is not None:
        allowed = {c.lower() for c in columns}
        if any(not c.is_star and c.name.lower() not in allowed for c in qs.columns):
            raise SalesAccessDenied('拆分窗口引用了未启用的字段')
    if any(a.find_ancestor(exp.Window) is None for a in query.find_all(exp.AggFunc)
           if a.find_ancestor(exp.Select) is query):
        raise SalesAccessDenied('拆分窗口不能同时进行无分组汇总')
    alias = table.alias_or_name
    names, projections = [], []
    for projection in query.expressions:
        if isinstance(projection, exp.Star) or (isinstance(projection, exp.Column) and projection.is_star):
            if columns is None:
                raise SalesAccessDenied('拆分窗口请显式列出所需字段')
            projections.extend(exp.column(c, table=alias, quoted=True) for c in columns)
            names.extend(columns)
        else:
            if not projection.alias_or_name:
                raise SalesAccessDenied('拆分窗口的计算列必须命名')
            projections.append(projection.copy())
            names.append(projection.alias_or_name)
    if len({n.lower() for n in names}) != len(names) or any(n.lower().startswith('__sqlbot_') for n in names):
        raise SalesAccessDenied('拆分窗口列名重复或使用了保留名称')
    key = '__sqlbot_employee'
    inner = query.copy()
    inner.set('expressions', projections + [exp.alias_(exp.column('F_ND_SPLITEMPID', table=alias), key)])
    # Add the ownership key privately; the outer projection never exposes it.
    raw_columns = columns
    if columns is not None and 'f_nd_splitempid' not in {c.lower() for c in columns}:
        raw_columns = list(columns) + ['F_ND_SPLITEMPID']
    raw = relation_sql(table.name, SalesScope(scope.userid, scope.datasource_id, None), raw_columns, schema)
    inner.args['from_'].this.replace(exp.Subquery(this=sqlglot.parse_one(raw, read='tsql'),
        alias=exp.TableAlias(this=exp.to_identifier(alias))))
    org = organization_predicate(scope)
    outer = sqlglot.parse_one('SELECT ' + ', '.join('v.' + ident(n) for n in names) +
        f' FROM (SELECT 1) v WHERE EXISTS (SELECT 1 FROM {ident(schema)}.T_HR_EMPINFO e '
        f'WHERE e.FID=v.{key} AND {org})', read='tsql')
    outer.args['from_'].this.set('this', inner)
    # SQL Server requires WITH at statement level, not inside a derived table.
    if inner.args.get('with_'):
        outer.set('with_', inner.args.pop('with_'))
    query.replace(outer)
    return outer


def compile_scoped_sql(sql, scope, *, catalog=None, schema='dbo'):
    """Validate and scope every real table read, including nested SQL branches."""
    organization_predicate(scope)
    relations = getattr(catalog, 'scope_relations', ())
    names = {k.lower(): k for k in catalog} if catalog is not None else {}
    catalog = {k.lower(): v for k, v in catalog.items()} if catalog is not None else None
    try:
        statements = sqlglot.parse(sql, read='tsql')
        if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            raise SalesAccessDenied('只允许单条只读销售查询')
        tree = statements[0]
        forbidden = {'into', 'command', 'insert', 'update', 'delete', 'merge', 'create', 'drop', 'alter',
                     'transaction', 'commit', 'rollback', 'parameter', 'placeholder', 'sessionparameter',
                     'execute', 'dot', 'lock', 'queryoption', 'tablehint', 'hint'}
        for node in tree.walk():
            if node.key in forbidden:
                raise SalesAccessDenied('销售查询包含不支持的语法')
            if isinstance(node, exp.Func):
                name = node.name.upper() if isinstance(node, exp.Anonymous) else node.sql_name().upper()
                if name not in SAFE_FUNCTIONS:
                    raise SalesAccessDenied('销售查询包含未允许的函数')
            if isinstance(node, exp.Column) and (node.catalog or node.db):
                raise SalesAccessDenied('字段请使用表别名，不能跨库引用')
        scopes = list(traverse_scope(tree))
        for qs in scopes:
            # Subquery-local aliases must never escape into the outer SELECT.
            # Only genuinely correlated subqueries may reference a parent scope.
            for column in qs.columns:
                if not column.table:
                    continue
                visible = qs
                while visible is not None:
                    source = next((source for alias, (_, source) in visible.selected_sources.items()
                                   if alias.lower() == column.table.lower()), None)
                    if source is not None:
                        if catalog is not None and isinstance(source, exp.Table):
                            fields = catalog.get(source.name.lower())
                            if fields is not None and column.name.lower() not in {f.lower() for f in fields}:
                                raise SalesAccessDenied(
                                    f'{source.name}.{column.name} 不在已启用字段中，请按该表字段清单修正')
                        break
                    visible = visible.parent if visible.can_be_correlated else None
                else:
                    raise SalesAccessDenied('字段引用了当前查询层不可见的表别名；请先关联对应表或CTE再引用字段')
        physical, cte_refs = [], set()
        for qs in scopes:
            for table in qs.tables:
                source = qs.sources.get(table.alias_or_name)
                if source is not None and not isinstance(source, exp.Table):
                    cte_refs.add(id(table))
            for source in qs.sources.values():
                if not isinstance(source, exp.Table):
                    continue
                name = source.name.lower()
                if (catalog is not None and isinstance(source.this, exp.Identifier)
                        and not source.catalog and (not source.db or source.db.lower() == schema.lower())
                        and name not in catalog and source.name.isidentifier() and len(name) <= 128):
                    if source.db and any(cte.alias_or_name.lower() == name for cte in tree.find_all(exp.CTE)):
                        raise SalesAccessDenied(
                            f'{source.name} 已在 WITH 中定义；引用该临时结果时请去掉 {schema}. 前缀')
                    raise SalesAccessDenied(f'表 {source.name} 不在当前账号可查询的表清单中，请核对表名、启用状态和访问权限')
                if (not isinstance(source.this, exp.Identifier) or source.catalog
                        or (source.db and source.db.lower() != schema.lower()) or source.args.get('hints')
                        or (source.args.get('alias') and source.args['alias'].args.get('columns'))
                        or (catalog is not None and name not in catalog)
                        or (catalog is None and name not in OWNED_TABLES)):
                    raise SalesAccessDenied('只允许查询当前数据源中已启用且有访问权限的真实表')
                physical.append((qs, source))
        allowed_ids = {id(t) for _, t in physical}
        if not physical or any(id(t) not in allowed_ids | cte_refs for t in tree.find_all(exp.Table)):
            raise SalesAccessDenied('销售查询数据来源无法验证')
        modes = {id(qs): _rate_context(qs) if scope.org_ids is not None else None for qs, _ in physical}
        for qs, table in physical:
            columns = catalog[table.name.lower()] if catalog is not None else None
            mode = modes[id(qs)]
            if mode == 'window':
                outer = _wrap_window(qs, table, scope, schema, columns)
                if qs.expression is tree:
                    tree = outer
                continue
            scoped_source = (
                related_relation_sql(table.name, scope, catalog, relations, schema, names)
                if scope.org_ids is not None and table.name.lower() not in OWNED_TABLES
                else relation_sql(table.name, scope, columns, schema, order_context=mode == 'group'))
            trusted = sqlglot.parse_one(scoped_source, read='tsql')
            alias = table.args.get('alias')
            table.replace(exp.Subquery(this=trusted, alias=alias.copy() if alias else
                                      exp.TableAlias(this=exp.to_identifier(table.name))))
        return tree.sql(dialect='tsql')
    except SalesAccessDenied:
        raise
    except Exception:
        raise SalesAccessDenied('销售查询语法无法安全解析，已拒绝执行') from None
