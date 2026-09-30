"""A narrow, read-only relation for organization-scoped sales questions.

LLM SQL can address only this virtual relation. Physical tables are inserted
after validation, with schema qualification so user CTEs cannot shadow them.
The database is not modified and no unrestricted sample rows are requested.
"""
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from .sales_access import SalesQueryRejected as SalesAccessDenied, SalesScope

TABLE = "wecom_sales_split"
SCHEMA = """
只可查询虚拟表 wecom_sales_split。它已按当前成员的销售组织权限过滤，不能查询任何原始表。
每行为一个销售订单的一个业务员拆分行与其关联的采购申请。不能将其理解为整单金额。
字段：
order_id bigint -- 销售订单ID
order_no nvarchar -- 销售订单号
order_date datetime -- 订单日期，仅明确要求订单日期时使用
split_id bigint -- 拆分行ID
employee_id bigint -- 员工ID
employee_name nvarchar -- 员工英文姓名
org_id bigint -- 员工当前销售组织ID
org_name nvarchar -- 销售组织中文名称
employee_status char -- A=未禁用
performance_enabled int -- 1=参与业绩计算
split_amount decimal -- 拆分本位币金额A，人民币，已分配给此业务员，不再乘权重
split_weight decimal -- p，按整张订单所有原始拆分行预先归一化后的比例，不得重新归一化
refund_share decimal -- 已按p分摊的退款条款金额p*R，不是整单退款金额
has_refund char -- 1=有退款条款；其他值或NULL为无
approval_date datetime -- 采购申请审核日期
finish_status char -- C=已结案
confirm_date datetime -- 采购申请结案确认日期
company_name nvarchar -- 订单上的客户公司名称文本

业绩默认仅计 employee_status='A' AND performance_enabled=1 的拆分行。
业绩有两个独立日期事件：审核事件在 approval_date 计入
CASE WHEN has_refund='1' THEN split_amount-refund_share ELSE split_amount END，数量=split_weight；
有退款条款且 finish_status='C' 时，再在 confirm_date 计入 refund_share，数量=0。
用 UNION ALL 合并事件并分别筛选日期后汇总，不能因当前已结案而剔除历史审核事件。
普通业绩保留负金额，不自动排除退货。业绩数量为拆分权重之和，不是COUNT(*)。
排名、组织汇总、趋势均限当前可见拆分数据。月份需要补零时用VALUES日期骨架LEFT JOIN事件汇总。
仅在明确要求排除合伙人时按employee_name规范化后匹配指定名单。
没有客户资料、产品明细等其他表的查询权限；问题需要未提供字段时应说明当前受限数据集暂不支持，不能猜测。
""".strip()


def relation_sql(scope: SalesScope):
    if scope.org_ids == ():
        raise SalesAccessDenied("没有可查询的销售组织")
    if scope.org_ids is not None and any(type(i) is not int or i <= 0 for i in scope.org_ids):
        raise SalesAccessDenied("销售组织范围无效")
    predicate = "1=1" if scope.org_ids is None else "e.F_UIGP_ORGID IN (" + ",".join(map(str, scope.org_ids)) + ")"
    return f"""
SELECT h.FID AS order_id, h.FBILLNO AS order_no, h.FDATE AS order_date,
       s.FEntryID AS split_id, e.FID AS employee_id, e.F_SHXI_TEXT_QTR AS employee_name,
       e.F_UIGP_ORGID AS org_id, o.FNAME AS org_name,
       e.FFORBIDSTATUS AS employee_status, e.F_UIGP_CHECKBOX_83G AS performance_enabled,
       s.F_ND_SPLITAMTLC AS split_amount,
       CAST(1.0*s.F_ND_SPLITRATE/NULLIF(s.total_rate,0) AS decimal(28,12)) AS split_weight,
       CAST(1.0*s.F_ND_SPLITRATE/NULLIF(s.total_rate,0)*COALESCE(h.F_UIGP_DECIMAL_83G,0) AS decimal(28,8)) AS refund_share,
       h.F_UIGP_CHECKBOX_QTR AS has_refund, p.FAPPROVEDATE AS approval_date,
       p.F_ND_FINISHSTATUS AS finish_status, p.F_ND_CONFIRMDATE AS confirm_date,
       h.F_ND_COMPANYNAME AS company_name
FROM (SELECT FID, FEntryID, F_ND_SPLITEMPID, F_ND_SPLITAMTLC, F_ND_SPLITRATE,
             SUM(F_ND_SPLITRATE) OVER (PARTITION BY FID) AS total_rate
      FROM dbo.ND_T_OrderSplitEntry) s
JOIN dbo.T_SAL_ORDER h ON h.FID=s.FID
JOIN dbo.T_HR_EMPINFO e ON e.FID=s.F_ND_SPLITEMPID
JOIN dbo.T_ORG_ORGANIZATIONS_L o ON o.FORGID=e.F_UIGP_ORGID AND o.FLOCALEID=2052
LEFT JOIN dbo.T_PUR_REQUISITION p ON p.F_ND_CASEID=h.F_ND_CASEID
WHERE {predicate}
""".strip()


# Unknown functions (including UDFs, table-valued functions, metadata and file
# access functions) are denied, rather than relying on a dangerous-function list.
# Names include SQLGlot's canonical AST names: DATEFROMPARTS becomes
# DATE_FROM_PARTS; DATEDIFF's datetime casts can become TIME_STR_TO_TIME.
SAFE_FUNCTIONS = frozenset("AND OR NOT SUM AVG MIN MAX COUNT COUNT_BIG ABS ROUND CEIL FLOOR COALESCE NULLIF "
    "CAST TRY_CAST CONVERT TRY_CONVERT EXTRACT YEAR MONTH DAY DATE_ADD DATE_SUB DATEDIFF DATE_DIFF "
    "DATEADD DATEFROMPARTS EOMONTH CURRENT_DATE CURRENT_TIMESTAMP TIME_TO_STR STR_TO_TIME "
    "LOWER UPPER TRIM LTRIM RTRIM REPLACE CONCAT SUBSTRING LENGTH LEN ROW_NUMBER RANK DENSE_RANK "
    "LAG LEAD IF CASE POWER SQRT GREATEST LEAST ISNULL GETDATE DATE_TRUNC TIMESTAMP_TRUNC "
    "TIMESTAMPDIFF TIMESTAMP_DIFF TIMESTAMP_ADD TS_OR_DS_ADD TS_OR_DS_DIFF TS_OR_DS_TO_DATE "
    "TS_OR_DS_TO_TIMESTAMP DATETIME_FROM_PARTS TIME_FROM_PARTS DATETIME GETUTCDATE "
    "DATE_FROM_PARTS TIME_STR_TO_TIME".split())


def compile_scoped_sql(sql: str, scope: SalesScope):
    try:
        statements = sqlglot.parse(sql, read="tsql")
        if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            raise SalesAccessDenied("只允许单条只读销售查询")
        tree = statements[0]
        forbidden = {"into", "command", "insert", "update", "delete", "merge", "create", "drop", "alter",
                     "transaction", "commit", "rollback", "parameter", "placeholder", "sessionparameter",
                     "execute", "dot", "lock", "queryoption", "tablehint", "hint"}
        for node in tree.walk():
            if node.key in forbidden:
                raise SalesAccessDenied("销售查询包含不支持的语法")
            if isinstance(node, exp.Func):
                name = node.name.upper() if isinstance(node, exp.Anonymous) else node.sql_name().upper()
                if name not in SAFE_FUNCTIONS:
                    raise SalesAccessDenied("销售查询包含未允许的函数")
            if isinstance(node, exp.Column) and (node.catalog or node.db):
                raise SalesAccessDenied("不允许跨库或跨架构引用")
        physical = []
        for query_scope in traverse_scope(tree):
            for _, source in query_scope.sources.items():
                if isinstance(source, exp.Table):
                    if (not isinstance(source.this, exp.Identifier) or source.name.lower() != TABLE
                            or source.db or source.catalog or source.args.get("hints")):
                        raise SalesAccessDenied("只允许查询已授权的销售拆分数据集")
                    physical.append(source)
        # Every table expression must be accounted for by the scope resolver.
        allowed_ids = {id(t) for t in physical}
        cte_refs = set()
        for query_scope in traverse_scope(tree):
            for table in query_scope.tables:
                source = query_scope.sources.get(table.alias_or_name)
                if source is not None and not isinstance(source, exp.Table):
                    cte_refs.add(id(table))
        if any(id(t) not in allowed_ids | cte_refs for t in tree.find_all(exp.Table)) or not physical:
            raise SalesAccessDenied("销售查询数据来源无法验证")
        for table in physical:
            alias = table.args.get("alias")
            if alias and alias.args.get("columns"):
                raise SalesAccessDenied("不支持重命名数据集列")
            trusted = sqlglot.parse_one(relation_sql(scope), read="tsql")
            replacement = exp.Subquery(this=trusted,
                alias=alias.copy() if alias else exp.TableAlias(this=exp.to_identifier(table.name)))
            table.replace(replacement)
        return tree.sql(dialect="tsql")
    except SalesAccessDenied:
        raise
    except Exception:
        raise SalesAccessDenied("销售查询语法无法安全解析，已拒绝执行") from None
