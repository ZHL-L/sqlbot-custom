"""Safe, actionable notices shared by web and authenticated MCP responses."""
import re
from apps.mcp.sales_access import SalesAccessDenied
from .tables import ORGANIZATIONS

MESSAGES = {
    'sales_access_denied': ('暂未开通销售问数权限',
        '当前账号或当前入口尚未开通销售问数权限。请联系管理员核对账号绑定、可用入口和销售组织授权，开通后再提问。'),
    'sales_scope_changed': ('查询权限已更新',
        '为了按最新权限查询，请新建对话后重新提问。若仍无法查询，请联系管理员确认你的销售组织范围。'),
    'sales_org_denied': ('这个问题超出了当前查询范围',
        '问题涉及尚未授权的销售组织，本次没有查询这些组织的数据。请改问已授权组织，或联系管理员申请访问。'),
    'sales_employee_denied': ('暂时无法查询这位业务员的业绩',
        '该业务员所属的销售组织不在你的授权范围内，本次未查询其业绩。这不表示该业务员的业绩为 0。请改问已授权组织的业务员，或联系管理员申请访问。'),
    'sales_employee_ambiguous': ('请补充业务员的完整姓名',
        '当前姓名或简称无法唯一确定业务员，本次未查询业绩。请使用完整姓名；如果仍有重名，请联系管理员核对员工信息。'),
    'sales_query_unsupported': ('这个问题暂时无法完成',
        '生成的查询未通过校验，本次没有执行该查询。请稍后重试；如果持续失败，请联系管理员排查查询生成规则。这不代表你的组织权限被取消。'),
    'sales_query_failed': ('这次查询暂未完成',
        '请稍后重新提问，或把时间范围和统计指标说得更具体。如果仍然失败，请联系管理员协助排查。'),
    'sales_model_unavailable': ('暂时无法连接模型服务',
        '模型服务连接失败或超时，暂时无法继续处理查询。请稍后重试；如果持续失败，请管理员检查模型服务及代理连接。无需修改问题描述。'),
}


def sales_notice(exc=None, *, code=None):
    key = code or getattr(exc, 'code', 'sales_access_denied')
    key = key if key in MESSAGES else 'sales_access_denied'
    title, message = MESSAGES[key]
    allowed = getattr(exc, 'allowed_orgs', None)
    if allowed is not None:
        names = dict(ORGANIZATIONS)
        labels = [names.get(i, f'组织 {i}') for i in allowed]
        message += '\n当前可查询：' + ('、'.join(labels) if labels else '暂无') + '。'
    return dict(type='sales-notice', code=key, title=title, message=message)


def failure_response(exc=None, *, code=None):
    notice = sales_notice(exc, code=code)
    return dict(success=False, error=notice['code'], notice=notice)


def check_question_scope(question, scope):
    # UX-only early feedback for explicit organization names. This is deliberately
    # conservative (e.g. customer cities are not organization requests). SQL row
    # filtering remains the security boundary for all other phrasings and aliases.
    if scope.org_ids is None:
        return
    requested = {oid for oid, name in ORGANIZATIONS if re.search(
        re.escape(name.removesuffix('公司')) + r'\s*(?:销售组织|分公司|公司|机构|组织)', question)}
    if requested - set(scope.org_ids):
        raise SalesAccessDenied(code='sales_org_denied', allowed_orgs=scope.org_ids)
