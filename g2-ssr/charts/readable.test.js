const assert = require('node:assert/strict')
const { test } = require('node:test')
const { getColumnOptions } = require('./column')
const { readableCategoryOptions } = require('./readable')

const axis = [{ type: 'x', value: 'person', name: '业务员' }, { type: 'y', value: 'amount', name: '业绩金额' }]
const data = ['测试甲', '测试乙', '测试丙', '测试丁', '测试戊', '测试己', '测试庚', '测试辛', '测试壬', '测试癸']
  .map((person, i) => ({ person, amount: [9578120.50, 4462300.25, 3891540.76, 3456120.39, 2934850.16,
    2789300.78, 2658120.57, 2416780.84, 2190560.42, 2087430.60][i] }))
function options(rows = data, type = 'column') {
  return readableCategoryOptions(getColumnOptions({ imageType: 'png' }, axis, rows), type, axis, rows,
    '年度业绩排名前 10 · 虚构数据示例')
}

test('static ranking preserves all names, values and input order', () => {
  const spec = options()
  assert.deepEqual(spec.coordinate.transform, [{ type: 'transpose' }])
  assert.deepEqual(spec.scale.x.domain, data.map(row => row.person))
  assert.equal(spec.axis.x.labelAutoHide, false)
  assert.equal(spec.axis.x.labelAutoEllipsis, false)
  assert.deepEqual(spec.labels[0].transform, [])
  for (const row of data) assert.equal(spec.labels[0].text(row), row.amount.toLocaleString('en-US', { maximumFractionDigits: 2 }))
  assert.equal(spec.axis.y.labelFormatter(10000000), '1,000')
  assert.ok(spec.title.subtitle.includes('刻度以万计'))
  assert.ok(!spec.title.subtitle.includes('元'))
})

test('time series and small comparisons retain vertical columns', () => {
  assert.deepEqual(options(data.slice(0, 3)).coordinate, {})
  const months = data.map((row, i) => ({ ...row, person: `2026-${String(i + 1).padStart(2, '0')}` }))
  assert.deepEqual(options(months).coordinate, {})
})

test('long names wrap without dropping characters and height grows', () => {
  const rows = data.map(row => ({ ...row, person: row.person + '这是完整显示且不可省略的非常长的部门名称' }))
  const spec = options(rows)
  assert.equal(spec.axis.x.labelFormatter(rows[0].person).replace(/\n/g, ''), rows[0].person)
  assert.ok(spec.height > options().height)
})

test('stacked series keep their existing encoding', () => {
  const axes = [...axis, { type: 'series', value: 'team', name: '团队' }]
  const original = getColumnOptions({}, axes, data)
  assert.equal(readableCategoryOptions(original, 'column', axes, data), original)
})

if (process.argv.includes('--render')) {
  const fs = require('node:fs')
  const path = require('node:path')
  const { createChart } = require('@antv/g2-ssr')
  const folder = path.resolve(__dirname, '../../data/chart-preview')
  fs.mkdirSync(folder, { recursive: true })
  ;(async () => {
    for (const [name, rows] of [ ['ranking', data], ['negative', data.map((row, i) => ({ ...row, amount: i < 3 ? -row.amount : row.amount }))],
      ['long-names', data.map(row => ({ ...row, person: row.person + '这是完整显示且不可省略的非常长的部门名称' }))],
      ['small', data.slice(0, 3)] ]) {
      const chart = await createChart(options(rows))
      chart.exportToFile(path.join(folder, name))
      chart.destroy()
    }
  })().catch(error => { console.error(error); process.exitCode = 1 })
}
