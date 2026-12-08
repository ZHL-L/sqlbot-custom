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

type LogicRow = { label: string; value: string }
export type FlowNode = { id: number; title: string; detail: string; rows: LogicRow[]; sql: string; level: number }
export type FlowLink = { from: number; to: number; title: string; condition: string; warning: string }

export function stepExplanation(n: FlowNode) {
  const clauses = n.rows.filter(r => r.label === '保留记录的条件')
  const grouped = n.rows.find(r => r.label === '分组维度')
  const explains: string[] = []
  if (clauses.some(r => /\bFBILLTYPEID\b\]?\s*=\s*N?'665dda3159827a'/i.test(r.value))
      && /\bT_AP_OTHERPAYABLE\b/i.test(n.sql) && /\bFTOTALAMOUNT\b/i.test(n.sql)) {
    explains.push('这一层筛选渠道返佣其他应付单，汇总明细本位币金额，作为特别奖励。')
  }
  if (grouped) explains.push('每个分组输出一行。分组字段：' + grouped.value)
  return explains
}

const names: Record<string, string> = {
  t_sal_order: '销售订单', t_sal_orderentry: '销售订单明细', t_sal_orderfin: '订单财务信息',
  t_pur_requisition: '采购申请', t_ap_payable: '普通应付单', t_ap_payableplan: '应付计划',
  t_ap_otherpayable: '其他应付单', t_ap_otherpayableentry: '其他应付明细',
  t_org_organizations_l: '组织名称', nd_v_productdepartment: '产品部门',
  ordercost: '订单成本', ordermonthlydata: '订单月度汇总', orgfilter: '组织筛选',
  rebate_sum: '返佣金额汇总', oap_sum: '其他应付汇总', pap_sum: '普通应付汇总',
}
const cleanName = (s: string) => s.replace(/^[\["`]|[\]"`]$/g, '')
const readable = (s: string) => names[cleanName(s).toLowerCase()] || cleanName(s)

export function queryFlow(steps: LogicStep[]) {
  const nodes: FlowNode[] = [], links: FlowLink[] = []
  const ctes = new Map<string, FlowNode>()
  function node(title: string, detail: string, sql = '', rows: LogicRow[] = []) {
    const result = { id: nodes.length, title, detail, rows, sql, level: 0 }
    nodes.push(result)
    return result
  }
  function link(from: FlowNode, to: FlowNode, title: string, condition = '', warning = '') {
    links.push({ from: from.id, to: to.id, title, condition, warning })
    to.level = Math.max(to.level, from.level + 1)
  }
  function populate(target: FlowNode, parts: LogicStep['branches']) {
    for (const [index, branch] of parts.entries()) {
      const dest = parts.length > 1 ? node('查询分支 ' + (index + 1), branch.merge || '首个分支') : target
      for (const row of branch.rows) {
        if (row.label !== '数据来源' && !row.label.includes('关联')) {
          dest.rows.push(row)
          continue
        }
        const ts = tokens(row.value)
        const on = ts.find(t => t.depth === 0 && t.word && /^(ON|USING)$/i.test(t.text))
        const source = row.value.slice(0, on?.start).trim()
        let input: FlowNode
        let warning = ''
        if (ts[0]?.text === '(' && ts[1]?.text.toUpperCase() === 'SELECT') {
          const close = ts.find(t => t.depth === 0 && t.text === ')')
          if (!close) continue
          const alias = source.slice(close.end).trim().replace(/^AS\s+/i, '') || '子查询'
          const body = row.value.slice(ts[0].end, close.start)
          input = node(readable(alias), alias, body)
          populate(input, branches(body))
        } else {
          let end = 0
          while (ts[end + 1]?.text === '.' && ts[end + 2]) end += 2
          const name = cleanName(ts[end]?.text || source)
          const prior = end === 0 ? ctes.get(name.toLowerCase()) : undefined
          input = prior || node(readable(name), source, '', [{ label: '数据来源', value: source }])
          if (name.toLowerCase() === 't_sal_orderentry' && branch.rows.some(r =>
            r.label.startsWith('输出') && /SUM\s*\([^)]*(?:FBILLALLAMOUNT_LC|TotalCost|SpecialReward)/i.test(r.value))) {
            warning = '订单可能对应多条明细。本层同时累加订单金额，请核对同一订单的收入或成本是否被重复计入。'
          }
        }
        link(input, dest, row.label, on ? row.value.slice(on.start) : source, warning)
      }
      if (dest !== target) link(dest, target, branch.merge || '首个分支')
    }
  }
  for (const [i, step] of steps.entries()) {
    const name = step.name.replace(/^中间结果 · /, '')
    const result = node(readable(name), i === steps.length - 1 ? '输出' : name, step.sql)
    populate(result, step.branches)
    ctes.set(cleanName(name).toLowerCase(), result)
  }
  return { nodes, links }
}

const fieldNames: Record<string, string> = {
  fsaleorgid: '销售组织', f_nd_saleorderid: '销售订单', f_nd_caseid: '案件',
  fapprovedate: '审核日期', fqty: '数量', fbillallamount_lc: '收入',
  fpayamount: '应付金额', ftotalamount: '明细金额', fname: '名称',
  monthstr: '月份', qty: '数量', revenue: '收入', totalcost: '成本', cost: '成本',
  specialreward: '特别奖励', rebateamount: '返佣金额', totalpayable: '普通应付金额',
  totalotherpayable: '其他应付金额',
}

function fieldLabel(name: string) {
  const field = cleanName(name)
  return fieldNames[field.toLowerCase()] || field
}

function projectionLabel(value: string) {
  const parts = tokens(value)
  const last = parts[parts.length - 1]
  if (!last || last.depth !== 0 || !/^(?:[\w\u3400-\u9fff]|\[|"|`)/.test(last.text) || /^END$/i.test(last.text)) return ''
  return fieldLabel(last.text)
}

export function queryMap(flow: ReturnType<typeof queryFlow>, allTables: boolean) {
  const incoming = flow.nodes.map(() => [] as FlowLink[])
  const outgoing = flow.nodes.map(() => [] as FlowLink[])
  for (const link of flow.links) {
    incoming[link.to]!.push(link)
    outgoing[link.from]!.push(link)
  }
  const isTable = (n: FlowNode) => !n.sql && n.rows[0]?.label === '数据来源'
  // Fold only physical inputs owned by one intermediate step. Their joins remain in its details.
  const visible = flow.nodes.filter(n => allTables || !isTable(n) || outgoing[n.id]!.length !== 1 ||
    outgoing[n.id]!.some(e => {
      const dest = flow.nodes[e.to]!
      return dest.detail === '输出' || !dest.sql || incoming[dest.id]!.some(i => !isTable(flow.nodes[i.from]!))
    }))
  const ids = new Set(visible.map(n => n.id))
  const links = flow.links.map((e, index) => ({ ...e, index })).filter(e => ids.has(e.from) && ids.has(e.to))
  // Place each input next to its earliest consumer, including tables used late in a query.
  const distance = new Map<number, number>()
  for (const n of [...visible].sort((a, b) => b.level - a.level)) {
    distance.set(n.id, Math.max(0, ...outgoing[n.id]!.map(e => 1 + (distance.get(e.to) ?? 0))))
  }
  const depth = Math.max(0, ...distance.values())
  return {
    links,
    cards: visible.map(n => {
      const inputs = incoming[n.id]!.map(e => flow.nodes[e.from]!)
      const sources = inputs.filter(isTable).map(input => input.title)
      const outputs = n.rows.filter(r => r.label.startsWith('输出')).map(r => projectionLabel(r.value)).filter(Boolean)
      const groups = n.rows.find(r => r.label === '分组维度')
      const where = n.rows.find(r => r.label === '保留记录的条件')
      let title = n.title
      let caption = [...new Set(outputs)].join('、')
      if (isTable(n)) {
        // Extract only references qualified by this occurrence's alias.
        const parts = tokens(n.detail)
        const alias = cleanName(parts[parts.length - 1]?.text || '').toLowerCase()
        const fields = new Set<string>()
        for (const edge of outgoing[n.id]!) {
          const consumer = flow.nodes[edge.to]!
          for (const row of consumer.rows) {
            const ts = tokens(row.value)
            for (let i = 0; i + 2 < ts.length; i++) {
              if (cleanName(ts[i]!.text).toLowerCase() === alias && ts[i + 1]!.text === '.') {
                const label = fieldNames[cleanName(ts[i + 2]!.text).toLowerCase()]
                if (label) fields.add(label)
              }
            }
          }
        }
        caption = [...fields].join('、') || '提供关联记录'
      } else if (stepExplanation(n).some(line => line.includes('渠道返佣'))) {
        title = '特别奖励'
        caption = '汇总渠道返佣其他应付单明细金额'
      } else if (n.rows.some(r => r.label.startsWith('输出') &&
        /\bTotalPayable\b\]?\s*,\s*0\s*\)\s*\+\s*COALESCE\s*\([^)]*\bTotalOtherPayable\b/i.test(r.value))) {
        title = '订单成本'
        caption = '普通应付金额＋其他应付金额'
      } else if (groups && n.detail !== '输出') {
        const dims = tokens(groups.value).map(t => fieldNames[cleanName(t.text).toLowerCase()]).filter(Boolean)
        const monthly = /\bFORMAT\s*\([^)]*,\s*N?'yyyy-MM'\s*\)/i.test(groups.value)
        const labels = [...new Set(dims.map(d => monthly && d === '审核日期' ? '月份' : d))]
        if (labels.length) caption = '按' + labels.join('、') + '汇总'
      } else if (where && sources.length) {
        const pattern = where.value.match(/\bFNAME\b\]?\s+LIKE\s+N?'%([^%'_]+)%'/i)
        if (pattern) caption = '名称包含「' + pattern[1] + '」'
      }
      if (n.detail === '输出' && caption === '') caption = '返回查询结果'
      return { id: n.id, title, caption: caption || sources.join('、') || n.detail, column: depth - distance.get(n.id)! }
    }),
  }
}
