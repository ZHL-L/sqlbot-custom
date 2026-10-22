const { getAxesWithFilter, checkIsPercent, formatNumber } = require('./utils')
const { getBarOptions } = require('./bar')
const { readableCategoryOptions } = require('./readable')

// A static image cannot reveal a small stacked segment through a tooltip.
// Give each category/series pair its own bar and print both names beside it.
function readableGroupedOptions(options, type, axis, data, title) {
  const axes = getAxesWithFilter(axis)
  if (!['bar', 'column'].includes(type) || axes.x.length !== 1 ||
      axes.y.length !== 1 || axes.series.length !== 1 || !data.length) return options

  const category = axes.x[0]
  const series = axes.series[0]
  const metric = axes.y[0]
  const visible = data.slice(0, 30)
  const normalized = checkIsPercent([metric], visible)
  const names = visible.map(row =>
    `${row[category.value] ?? '未填写'}\n${row[series.value] ?? '未填写'}` +
    (row[metric.value] == null ? '（无数据）' : ''))
  // Independent row IDs preserve repeated labels and avoid field-name collisions.
  const rows = normalized.data.map((row, i) => ({
    row: String(i), amount: row[metric.value],
  }))
  const flatAxis = [
    { type: 'x', value: 'row', name: category.name },
    { type: 'y', value: 'amount', name: metric.name },
  ]
  const spec = readableCategoryOptions(
    getBarOptions({ imageType: 'png', theme: options.theme }, flatAxis, rows),
    'bar', flatAxis, rows, title || `${category.name} · ${series.name} · ${metric.name}`,
  )
  const scaleNote = spec.title.subtitle.match(/刻度以[万亿]计/)?.[0]
  const wrap = spec.axis.x.labelFormatter
  const maxLines = Math.max(...names.map(name => wrap(name).split('\n').length))
  spec.height = Math.max(460, rows.length * Math.max(68, maxLines * 22 + 16) + spec.paddingTop + 70)
  spec.axis.x.labelFormatter = id => wrap(names[Number(id)])
  spec.title.subtitle = `${category.name || '分类'} / ${series.name || '分组'} · ${metric.name || '数值'}` +
    (normalized.isPercent ? '（%）' : '') +
    (scaleNote ? ` · ${scaleNote}` : '') +
    (data.length > visible.length ? `；仅展示前 ${visible.length} 项，共 ${data.length} 项` : '；每项直接标注数值')
  spec.labels[0].text = row => row.amount == null ? '—' :
    `${formatNumber(row.amount)}${normalized.isPercent ? '%' : ''}`
  spec.tooltip = false
  spec.interaction = {}
  return spec
}

module.exports = { readableGroupedOptions }
