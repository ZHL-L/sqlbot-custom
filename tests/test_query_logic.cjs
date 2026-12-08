const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const req = require('node:module').createRequire(path.resolve(__dirname, '../frontend/package.json'))
const ts = req('typescript')
const source = fs.readFileSync(path.resolve(__dirname, '../frontend/src/views/chat/component/query-logic.ts'), 'utf8')
const mod = { exports: {} }
new Function('exports', ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText)(mod.exports)
const { readQueryLogic } = mod.exports
test('CTEs, window functions, EXISTS and union branches keep their original SQL boundaries', () => {
  const sql = `WITH [split_base] AS (SELECT id, amount / NULLIF(SUM(amount) OVER (PARTITION BY id),0) p FROM orders), events AS (SELECT id FROM split_base WHERE EXISTS (SELECT 1 FROM items WHERE name LIKE N'%公司注册%') UNION ALL SELECT id FROM other WHERE date >= '2026-07-01') SELECT id, SUM(p) FROM events GROUP BY id ORDER BY id`
  const out = readQueryLogic(sql)
  assert.equal(out.supported, true)
  assert.equal(out.steps.length, 3)
  assert.equal(out.steps[0].branches[0].rows.length, 3)
  assert.match(out.steps[0].branches[0].rows[1].label, /窗口计算/)
  assert.equal(out.steps[1].branches.length, 2)
  assert.match(out.steps[1].branches[1].merge, /保留重复/)
  assert.match(out.steps[1].branches[0].rows.at(-1).value, /EXISTS \(SELECT/)
  assert.equal(out.steps[2].branches[0].rows.at(-2).label, '分组维度')
})
test('strings, comments and quoted names cannot create clauses or branches', () => {
  const out = readQueryLogic(`SELECT 'UNION SELECT WHERE ''x''' AS [FROM] /* UNION SELECT */ FROM t -- WHERE fake\nWHERE x = 'GROUP BY'`)
  assert.equal(out.steps.length, 1)
  assert.equal(out.steps[0].branches.length, 1)
  assert.equal(out.steps[0].branches[0].rows.length, 3)
})
test('join types and optional CTE columns retain exact source expressions', () => {
  const out = readQueryLogic('WITH a(x) AS (SELECT id FROM t) SELECT a.x FROM a LEFT OUTER JOIN b ON a.x=b.x WHERE b.x IS NULL')
  assert.equal(out.steps[1].branches[0].rows[1].value, 'a')
  assert.match(out.steps[1].branches[0].rows[2].label, /保留左侧/)
  assert.equal(out.steps[1].branches[0].rows[2].value, 'b ON a.x=b.x')
})
test('unsupported statements and multiple statements fall back instead of guessing', () => {
  for (const sql of ['', 'UPDATE t SET x=1', 'WITH a AS (SELECT 1', 'SELECT 1; DELETE FROM t', 'WITH RECURSIVE a AS (SELECT 1) SELECT * FROM a']) assert.equal(readQueryLogic(sql).supported, false)
})

test('graph links derived rebate inputs and CTE references to their consumers', () => {
  const {queryFlow, stepExplanation} = mod.exports
  const sql = "WITH OrderCost AS (SELECT r.amt FROM (SELECT h.FID, SUM(d.FTOTALAMOUNT) amt FROM dbo.T_AP_OTHERPAYABLE h JOIN dbo.T_AP_OTHERPAYABLEENTRY d ON h.FID=d.FID WHERE h.FBILLTYPEID='665dda3159827a' GROUP BY h.FID) rebate_sum JOIN orders r ON r.id=rebate_sum.FID) SELECT * FROM OrderCost"
  const { nodes, links } = queryFlow(readQueryLogic(sql).steps)
  const rebate = nodes.find(n => n.detail === 'rebate_sum')
  const order = nodes.find(n => n.detail === 'OrderCost')
  assert.match(stepExplanation(rebate).join(' '), /渠道返佣/)
  assert.ok(links.some(e => e.from === rebate.id && e.to === order.id))
  assert.ok(links.some(e => e.from === order.id && nodes[e.to].detail === '输出'))
  assert.ok(links.some(e => e.condition === 'ON h.FID=d.FID'))
})
test('possible fanout warning belongs to the order-entry join with an amount sum', () => {
  const graph = mod.exports.queryFlow(readQueryLogic('SELECT SUM(f.FBILLALLAMOUNT_LC) revenue FROM T_SAL_ORDERFIN f JOIN T_SAL_ORDERENTRY e ON e.FID=f.FID').steps)
  assert.match(graph.links.find(e => e.condition.startsWith('ON')).warning, /重复/)
})

test('overview folds private source tables but preserves original joins and the full graph', () => {
  const sql = "WITH OrgFilter AS (SELECT FORGID FROM T_ORG_ORGANIZATIONS_L WHERE FNAME LIKE N'%深圳%') SELECT SUM(f.FBILLALLAMOUNT_LC) AS [收入] FROM T_SAL_ORDERFIN f JOIN OrgFilter o ON f.FORGID=o.FORGID"
  const flow = mod.exports.queryFlow(readQueryLogic(sql).steps)
  const overview = mod.exports.queryMap(flow, false)
  const full = mod.exports.queryMap(flow, true)
  assert.equal(full.cards.length, flow.nodes.length)
  assert.equal(full.links.length, flow.links.length)
  assert.equal(overview.cards.length, full.cards.length - 1)
  assert.equal(overview.cards.find(n => n.title === '组织筛选').caption, '名称包含「深圳」')
  assert.equal(overview.cards.find(n => n.title === '订单财务信息').caption, '收入')
  for (const e of overview.links) {
    assert.ok(overview.cards.find(n => n.id === e.from).column < overview.cards.find(n => n.id === e.to).column)
    assert.equal(e.condition, flow.links[e.index].condition)
  }
})
