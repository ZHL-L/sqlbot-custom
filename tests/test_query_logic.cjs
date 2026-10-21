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
