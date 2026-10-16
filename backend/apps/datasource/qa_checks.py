"""Configurable result assertions. No sales/business formula lives here."""
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CaseInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=1, max_length=4000)
    required_columns: list[str] = Field(default_factory=list, max_length=100)
    excluded_column: str = Field(default='', max_length=128)
    excluded_values: list[str] = Field(default_factory=list, max_length=500)
    ignore_name_separators: bool = False
    minimum_rows: int | None = Field(default=None, ge=0, le=100000)
    reference_sql: str = Field(default='', max_length=50000)
    key_columns: list[str] = Field(default_factory=list, max_length=20)
    tolerance: float = Field(default=0.01, ge=0, le=100, allow_inf_nan=False)

    @model_validator(mode='after')
    def valid_checks(self):
        for values in (self.required_columns, self.key_columns, self.excluded_values):
            if any(not value.strip() or len(value) > 256 for value in values):
                raise ValueError('检查项不能为空，单项不能超过 256 个字符')
        if self.excluded_values and not self.excluded_column:
            raise ValueError('请填写排除名单对应的 SQL 列名')
        if self.reference_sql and not self.key_columns:
            raise ValueError('标准 SQL 对比需要唯一行标识列，例如 employee_number')
        if not (self.required_columns or self.excluded_values or self.minimum_rows is not None or self.reference_sql):
            raise ValueError('请至少配置一项检查，避免仅执行成功就判定正确')
        if self.question.startswith('/'):
            raise ValueError('请填写普通问数问题，不使用快捷指令')
        return self


def normalized(value, ignore_separators=False):
    text = str(value).strip().casefold()
    return ''.join(text.split()).replace('.', '') if ignore_separators else text


def equal_value(left, right, tolerance):
    if left is None or right is None:
        return left is right
    try:
        a, b = Decimal(str(left)), Decimal(str(right))
        return a.is_finite() and b.is_finite() and abs(a - b) <= Decimal(str(tolerance))
    except InvalidOperation:
        return str(left) == str(right)


def evaluate(case: CaseInput, actual: dict, reference: dict | None = None):
    checks = []
    rows = actual.get('data') or []
    fields = set(actual.get('fields') or [])

    def add(name, passed, detail):
        checks.append(dict(name=name, passed=passed, detail=detail))

    missing = sorted(set(case.required_columns) - fields)
    if case.required_columns:
        add('必需列', not missing, '缺少：' + '、'.join(missing) if missing else '列名齐全')
    if case.minimum_rows is not None:
        add('最少结果行数', len(rows) >= case.minimum_rows, f'实际 {len(rows)} 行，要求至少 {case.minimum_rows} 行')
    if case.excluded_values:
        excluded = {normalized(v, case.ignore_name_separators) for v in case.excluded_values}
        found = sorted({str(r.get(case.excluded_column)) for r in rows
                        if normalized(r.get(case.excluded_column), case.ignore_name_separators) in excluded})
        add('排除名单', case.excluded_column in fields and not found,
            '缺少检查列：' + case.excluded_column if case.excluded_column not in fields
            else ('仍包含：' + '、'.join(found) if found else '结果中未出现名单内的值'
                  + ('（忽略大小写、空格和英文句点）' if case.ignore_name_separators else '（忽略大小写及首尾空格）')))

    # Both the persisted chat result and generated SQL may have a 1000-row cap.
    incomplete = bool(actual.get('limit')) or len(rows) >= 1000
    if reference is not None:
        expected = reference.get('data') or []
        incomplete = incomplete or bool(reference.get('limit')) or len(expected) >= 1000
        columns = set(reference.get('fields') or [])
        keys = case.key_columns
        absent = (columns - fields) | (set(keys) - columns) | (set(keys) - fields)
        if absent:
            add('标准 SQL 对比', False, '缺少对比列：' + '、'.join(sorted(absent)))
        else:
            def index(data):
                result = {}
                for row in data:
                    key = tuple(str(row.get(k)) for k in keys)
                    if any(row.get(k) is None for k in keys) or key in result:
                        raise ValueError('行标识含 NULL 或重复值，请调整唯一行标识列')
                    result[key] = row
                return result
            try:
                left, right = index(rows), index(expected)
                absent_keys, extra_keys = right.keys() - left.keys(), left.keys() - right.keys()
                differences = []
                difference_count = 0
                for key in sorted(left.keys() & right.keys()):
                    for column in sorted(columns - set(keys)):
                        if not equal_value(left[key].get(column), right[key].get(column), case.tolerance):
                            difference_count += 1
                            if len(differences) < 20:
                                differences.append(dict(key=list(key), column=column,
                                    actual=left[key].get(column), expected=right[key].get(column)))
                passed = not (absent_keys or extra_keys or difference_count)
                add('标准 SQL 对比', passed,
                    f'缺少 {len(absent_keys)} 行，多出 {len(extra_keys)} 行，{difference_count} 处值不同；数值容差 {case.tolerance}')
                checks[-1].update(missing_keys=[list(k) for k in sorted(absent_keys)[:20]],
                                 extra_keys=[list(k) for k in sorted(extra_keys)[:20]], differences=differences)
            except ValueError as exc:
                add('标准 SQL 对比', False, str(exc))
    failed = any(not c['passed'] for c in checks)
    return dict(status='failed' if failed else 'inconclusive' if incomplete else 'passed', checks=checks,
                warning='结果达到 1000 行或被截断，不能确认完整结果通过；请缩小问题范围。' if incomplete else '',
                row_count=len(rows), fields=list(actual.get('fields') or []), sample=rows[:100])
