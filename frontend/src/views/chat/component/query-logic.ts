// Structural reading only: never execute SQL or infer business meaning from identifiers.
type Token = { text: string; start: number; end: number; depth: number; word: boolean }
export type LogicStep = { name: string; sql: string; branches: { rows: { label: string; value: string }[]; merge: string }[] }
function tokens(sql: string): Token[] {
  const pattern = /--[^\r\n]*|\/\*[\s\S]*?\*\/|'(?:''|[^'])*'|"(?:""|[^"])*"|\[(?:\]\]|[^\]])*\]|`(?:``|[^`])*`|[a-zA-Z_][\w$]*|[^\s]/g
  const out: Token[] = []
  let depth = 0
  for (const m of sql.matchAll(pattern)) {
    const text = m[0]
    if (text.startsWith('--') || text.startsWith('/*')) continue
    if (text === ')') depth--
    out.push({ text, start: m.index!, end: m.index! + text.length, depth, word: /^[a-zA-Z_]\w*$/.test(text) })
    if (text === '(') depth++
  }
  return out
}
function branches(sql: string): LogicStep['branches'] {
  const ts = tokens(sql)
  const top = ts.filter(t => t.depth === 0)
  const cuts = top.filter(t => t.word && /^(UNION|INTERSECT|EXCEPT)$/i.test(t.text))
  const result: LogicStep['branches'] = []
  let start = 0, merge = ''
  for (const cut of [...cuts, { start: sql.length, end: sql.length, text: '' }]) {
    const part = sql.slice(start, cut.start).trim()
    const words = tokens(part).filter(t => t.depth === 0)
    const labels: Record<string, string> = { SELECT: '输出字段 / 计算公式', FROM: '数据来源', WHERE: '保留记录的条件', HAVING: '汇总后筛选', LIMIT: '限制返回数量', OFFSET: '跳过记录', FETCH: '取数范围' }
    const clauses: { start: number; end: number; label: string }[] = []
    for (let i = 0; i < words.length; i++) {
      const t = words[i], key = t.text.toUpperCase(), next = words[i + 1]?.text.toUpperCase()
      if (!t.word) continue
      if (labels[key]) clauses.push({ ...t, label: labels[key] })
      else if ((key === 'GROUP' || key === 'ORDER') && next === 'BY') {
        clauses.push({ start: t.start, end: words[++i]!.end, label: key === 'GROUP' ? '分组维度' : '结果排序' })
      } else if (key === 'JOIN') {
        const prev = words[i - 1], before = words[i - 2]
        const kind = prev?.text.toUpperCase() === 'OUTER' ? before : prev
        const type = kind?.text.toUpperCase() || ''
        const names: Record<string, string> = { LEFT: '左关联 · 保留左侧记录', RIGHT: '右关联 · 保留右侧记录', FULL: '全关联 · 保留两侧记录', CROSS: '交叉关联 · 组合两侧记录', INNER: '内关联 · 只保留匹配记录' }
        clauses.push({ start: names[type] ? kind!.start : t.start, end: t.end, label: names[type] || '内关联 · 只保留匹配记录' })
      }
    }
    const rows = clauses.flatMap((c, i) => {
      const value = part.slice(c.end, clauses[i + 1]?.start ?? part.length).trim()
      if (c.label !== '输出字段 / 计算公式') return [{ label: c.label, value }]
      const commas = tokens(value).filter(t => t.depth === 0 && t.text === ',')
      let from = 0
      return [...commas, { start: value.length, end: value.length }].map(comma => {
        const expression = value.slice(from, comma.start).trim()
        from = comma.end
        const words = tokens(expression).filter(t => t.word).map(t => t.text.toUpperCase())
        const hints = [words.includes('SUM') ? '求和' : '', words.includes('COUNT') ? '计数' : '', words.includes('AVG') ? '平均值' : '', words.includes('OVER') ? '窗口计算，按 OVER 内范围执行' : '', words.includes('DISTINCT') ? '去重' : ''].filter(Boolean)
        return { label: hints.length ? `输出 / ${hints.join(' · ')}` : '输出字段 / 计算公式', value: expression }
      })
    })
    result.push({ merge, rows })
    const after = top.find(t => t.start >= cut.end)
    const all = after?.text.toUpperCase() === 'ALL'
    merge = cut.text.toUpperCase() === 'UNION' ? (all ? '合并上一路结果，保留重复（UNION ALL）' : '合并上一路结果并去重（UNION）') : cut.text.toUpperCase() === 'INTERSECT' ? '与上一路结果取交集' : '从上一路结果中排除本路结果'
    start = all ? after!.end : cut.end
  }
  return result
}
export function readQueryLogic(sql: string): { steps: LogicStep[]; supported: boolean } {
  const ts = tokens(sql), steps: LogicStep[] = []
  let i = ts.findIndex(t => t.text !== ';')
  if (i < 0) return { steps, supported: false }
  if (ts[i]!.text.toUpperCase() === 'WITH') {
    i++
    if (ts[i]?.text.toUpperCase() === 'RECURSIVE') return { steps, supported: false }
    while (i < ts.length) {
      const name = ts[i++]!.text
      // Optional CTE column aliases.
      if (ts[i]?.text === '(') { i++; while (i < ts.length && !(ts[i]!.text === ')' && ts[i]!.depth === 0)) i++; i++ }
      if (ts[i++]?.text.toUpperCase() !== 'AS' || ts[i]?.text !== '(') return { steps: [], supported: false }
      const open = ts[i++]!
      while (i < ts.length && !(ts[i]!.text === ')' && ts[i]!.depth === 0)) i++
      if (!ts[i]) return { steps: [], supported: false }
      const body = sql.slice(open.end, ts[i++]!.start)
      steps.push({ name: `中间结果 · ${name}`, sql: body, branches: branches(body) })
      if (ts[i]?.text !== ',') break
      i++
    }
  }
  if (ts[i]?.text.toUpperCase() !== 'SELECT') return { steps: [], supported: false }
  if (ts.slice(i).some((t, n, arr) => t.depth === 0 && t.text === ';' && n < arr.length - 1)) return { steps: [], supported: false }
  const body = sql.slice(ts[i]!.start)
  steps.push({ name: '最终查询结果', sql: body, branches: branches(body) })
  return { steps, supported: true }
}
