const assert = require('node:assert/strict')
const { test } = require('node:test')
const { getColumnOptions } = require('./column')
const { readableGroupedOptions } = require('./grouped')

const axes = [
  { type: 'x', value: 'location', name: '注册地' },
  { type: 'y', value: 'count', name: '注册数量' },
  { type: 'series', value: 'org_name', name: '机构' },
]
const data = [
  ['香港', '广州公司', 4.5], ['香港', '济南公司', 1],
  ['香港', '青岛公司', 3], ['香港', '深圳公司', 8.5],
  ['英属维尔京', '上海公司', 3], ['英属维尔京', '深圳公司', 1],
].map(([location, org_name, count]) => ({ location, org_name, count }))
function options(rows = data) {
  return readableGroupedOptions(getColumnOptions({}, axes, rows), 'column', axes, rows,
    '7月公司注册数量 · 按注册地和机构')
}

test('every pair has its own named bar and exact value, without stacking or a legend', () => {
  const original = JSON.stringify(data)
  const spec = options()
  assert.equal(spec.data.length, 6)
  assert.equal(spec.encode.color, undefined)
  assert.equal(spec.transform, undefined)
  spec.data.forEach((row, i) => {
    assert.equal(spec.axis.x.labelFormatter(row.row), `${data[i].location}\n${data[i].org_name}`)
    assert.equal(spec.labels[0].text(row), String(data[i].count))
  })
  assert.equal(JSON.stringify(data), original)
})

test('duplicate pairs, zero, negative and null retain their rows and labels', () => {
  const rows = [0, -1.5, null].map(count => ({ ...data[0], count }))
  const spec = options(rows)
  assert.equal(new Set(spec.scale.x.domain).size, 3)
  assert.deepEqual(spec.data.map(row => spec.labels[0].text(row)), ['0', '-1.5', '—'])
})

test('percent values keep units and long results disclose the display limit', () => {
  const spec = options(Array.from({ length: 40 }, () => ({ ...data[0], count: '12.5%' })))
  assert.equal(spec.data.length, 30)
  assert.match(spec.title.subtitle, /前 30 项，共 40 项/)
  assert.equal(spec.labels[0].text(spec.data[0]), '12.5%')
})

test('large value scale remains explicit and unrelated charts keep their configuration', () => {
  assert.match(options([{ ...data[0], count: 20000 }]).title.subtitle, /刻度以万计/)
  const original = { untouched: true }
  assert.equal(readableGroupedOptions(original, 'line', axes, data), original)
})

if (process.argv.includes('--render')) {
  const fs = require('node:fs')
  const path = require('node:path')
  const { createChart } = require('@antv/g2-ssr')
  const folder = path.resolve(__dirname, '../../data/chart-preview')
  fs.mkdirSync(folder, { recursive: true })
  ;(async () => {
    for (const [name, rows] of [ ['registration', data],
      ['registration-edge', [0, -1.5, null, 20000].map(count => ({ ...data[0], count }))] ]) {
      const chart = await createChart(options(rows))
      try { await chart.exportToFile(path.join(folder, name)) } finally { chart.destroy() }
    }
  })().catch(error => { console.error(error); process.exitCode = 1 })
}
