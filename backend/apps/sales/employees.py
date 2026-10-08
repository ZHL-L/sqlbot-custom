"""Employee-target feedback before scoped rows can be mistaken for zero sales.

Only trusted employee identity/organization metadata is read here. It never goes
to the model or response; sales amounts still use the existing scoped relation.
"""
import re
import unicodedata

import sqlglot
from sqlglot import exp

from apps.mcp.sales_access import SalesAccessDenied, SalesQueryRejected

DIRECTORY_SQL = """SELECT FID AS employee_id, F_SHXI_TEXT_QTR AS employee_name,
    F_UIGP_ORGID AS org_id FROM dbo.T_HR_EMPINFO
    WHERE F_SHXI_TEXT_QTR IS NOT NULL"""


def normalize(value):
    return re.sub(r'[\s._-]+', ' ', unicodedata.normalize('NFKC', str(value)).casefold()).strip()


def load_directory(ds):
    from apps.db.db import _exec_sql_impl
    # Fixed SQL only: no user/model text is interpolated into this privileged read.
    return _exec_sql_impl(ds, DIRECTORY_SQL)['data']


def check_matches(rows, scope):
    if not rows:
        return  # Unknown names are not evidence of missing permission.
    identities = {int(row['employee_id']) for row in rows}
    if len(identities) > 1:
        raise SalesQueryRejected(code='sales_employee_ambiguous')
    if any(row['org_id'] is None or int(row['org_id']) not in scope.org_ids for row in rows):
        raise SalesAccessDenied(code='sales_employee_denied', allowed_orgs=scope.org_ids)


def check_employee_question(question, scope, ds):
    if scope.org_ids is None or not re.search(r'[A-Za-z]{2}', question):
        return
    rows = load_directory(ds)
    question = normalize(question)
    by_name = {}
    for row in rows:
        name = normalize(row['employee_name'] or '')
        if name:
            by_name.setdefault(name, []).append(row)
    # Prefer full names before first-name aliases (Tanya Chen vs Tanya Wang).
    for name in sorted(by_name, key=len, reverse=True):
        pattern = r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])'
        if len(name.split()) > 1 and re.search(pattern, question):
            check_matches(by_name[name], scope)
            question = re.sub(pattern, ' ', question)
    aliases = {}
    for name, members in by_name.items():
        first = name.split()[0]
        if len(first) >= 3:
            aliases.setdefault(first, []).extend(members)
    for name, members in aliases.items():
        if re.search(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])', question):
            check_matches(members, scope)


def check_employee_sql(sql, scope, ds):
    """Cover generated follow-ups and SQL edits using explicit employee filters.

    Called only after compile_scoped_sql validates the original query. This is
    extra feedback, never a substitute for row filtering. Exclusions aren't
    requests for that employee's data and must not produce a denial.
    """
    if scope.org_ids is None:
        return
    targets = []
    for node in sqlglot.parse_one(sql, read='tsql').walk():
        if node.args.get('negate') or any(isinstance(parent, exp.Not) for parent in _parents(node)):
            continue
        pairs = []
        if isinstance(node, (exp.EQ, exp.Like)):
            pairs = [(node.this, node.expression)]
            if isinstance(node, exp.EQ):
                pairs.append((node.expression, node.this))
        elif isinstance(node, exp.In):
            pairs = [(node.this, item) for item in node.expressions]
        for left, value in pairs:
            # LOWER/TRIM wrappers are common in generated employee name filters.
            while isinstance(left, (exp.Lower, exp.Upper, exp.Trim, exp.Paren)):
                left = left.this
            if (isinstance(left, exp.Column) and left.name.lower() in ('employee_name', 'employee_id')
                    and isinstance(value, (exp.Literal, exp.National))):
                targets.append((left.name.lower(), str(value.this), isinstance(node, exp.Like)))
    if not targets:
        return
    rows = load_directory(ds)
    for field, value, like in targets:
        if field == 'employee_id':
            matches = [r for r in rows if str(r[field]) == value]
        elif like:
            if '[' in value:  # T-SQL bracket patterns are not guessed here.
                continue
            pattern = re.escape(value.casefold()).replace('%', '.*').replace('_', '.')
            matches = [r for r in rows if re.fullmatch(pattern, str(r[field] or '').casefold())]
        else:
            matches = [r for r in rows if normalize(r[field] or '') == normalize(value)]
        check_matches(matches, scope)


def _parents(node):
    while node.parent is not None:
        node = node.parent
        yield node
