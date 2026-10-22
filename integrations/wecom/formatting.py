def clip(text, limit=12000):
    """UTF-8 byte limit, preserving characters and stating truncation."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    note = "\n\n（内容已截断，请缩小查询范围。）"
    return raw[:limit - len(note.encode("utf-8"))].decode("utf-8", errors="ignore") + note


def plain(value):
    # Data is text, not links, mentions, HTML or Markdown instructions.
    value = str(value if value is not None else "—")
    for old, new in [("&", "＆"), ("<", "＜"), (">", "＞"), ("@", "＠"),
                     ("[", "［"), ("]", "］"), ("*", "＊"), ("_", "＿"),
                     ("`", "｀"), ("|", "｜"), ("\n", " "), ("\r", " ")]:
        value = value.replace(old, new)
    return value[:200]


def format_result(result):
    data = result.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError("missing_result_rows")
    rows = data["data"]
    fields = data.get("fields") or (list(rows[0]) if rows and isinstance(rows[0], dict) else [])
    if not all(isinstance(f, str) for f in fields):
        raise ValueError("invalid_fields")
    names = {f: f for f in fields}
    chart = result.get("chart") or {}
    axis = chart.get("axis") or {}
    # Table columns and grouping dimensions carry display names too.
    # Both MCP chart schemas (role mapping / flat axis list) are accepted.
    axes = list(chart.get("columns") or [])
    if isinstance(axis, list):
        axes.extend(axis)
    elif isinstance(axis, dict):
        for role in ("x", "y", "series"):
            items = axis.get(role) or []
            axes.extend([items] if isinstance(items, dict) else items)
    for item in axes:
        if isinstance(item, dict) and item.get("value") in names and item.get("name"):
            names[item["value"]] = item["name"]
    lines = [plain(result.get("title") or "查询结果"), f"本次查询返回 {len(rows)} 条记录。"]
    if not rows:
        lines.append("未找到符合条件的数据。")
    for index, row in enumerate(rows[:20], 1):
        if not isinstance(row, dict):
            raise ValueError("invalid_row")
        cells = [f"{plain(names[f])}：{plain(row.get(f))}" for f in fields[:8]]
        lines.append(f"{index}. " + "；".join(cells))
    if len(rows) > 20 or len(fields) > 8:
        lines.append("消息最多显示前 20 行、8 列，请缩小查询范围查看其余数据。")
    return clip("\n\n".join(lines))
