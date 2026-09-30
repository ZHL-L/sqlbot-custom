const { getAxesWithFilter, formatNumber } = require('./utils')

// Static images have no hover tooltips: reserve space instead of hiding labels.
function readableCategoryOptions(options, type, axis, data, title) {
  const axes = getAxesWithFilter(axis)
  if (!['bar', 'column'].includes(type) || axes.x.length !== 1 || axes.y.length !== 1 ||
      axes.series.length || axes.multiQuota.length || !data.length || data.length > 50) return options
  const category = axes.x[0]
  const metric = axes.y[0]
  const names = data.map(row => String(row[category.value] ?? ''))
  // Keep stacked/multi-series and repeated categories on their existing path.
  if (new Set(names).size !== names.length) return options
  const temporal = names.every(name => /^\d{4}([-/.年]\d{1,2})?([-/.月]\d{1,2}日?)?$/.test(name))
  const horizontal = type === 'bar' || (!temporal && names.length > 5)
  const wrap = (text, limit) => {
    const lines = ['']
    let width = 0
    for (const char of String(text)) {
      const size = /[\x00-\x7F]/.test(char) ? 0.6 : 1
      if (char === '\n' || width + size > limit) { lines.push(''); width = 0 }
      if (char !== '\n') { lines[lines.length - 1] += char; width += size }
    }
    return lines.join('\n')
  }
  const titleText = wrap(title || `${category.name || category.value} · ${metric.name || metric.value}`, 36)
  const maxLines = Math.max(...names.map(name => wrap(name, 9).split('\n').length))
  const rowHeight = Math.max(46, maxLines * 22 + 16)
  const maxValue = Math.max(...options.data.map(row => Math.abs(Number(row[metric.value]) || 0)))
  const divisor = maxValue >= 1e8 ? 1e8 : maxValue >= 1e4 ? 1e4 : 1
  const scaleNote = divisor === 1e8 ? '刻度以亿计' : divisor === 1e4 ? '刻度以万计' : '原始数值'
  const titleLines = titleText.split('\n').length
  const result = {
    ...options,
    data: options.data.map(row => ({ ...row, [category.value]: String(row[category.value] ?? '') })),
    width: horizontal ? 860 : Math.max(860, names.length * 130 + 160),
    height: horizontal ? Math.max(420, names.length * rowHeight + 170 + (titleLines - 1) * 30) : 580,
    paddingLeft: horizontal ? 190 : 100,
    paddingRight: horizontal ? 170 : 45,
    paddingTop: 105 + (titleLines - 1) * 30,
    paddingBottom: horizontal ? 60 : 100,
    title: {
      size: 85 + (titleLines - 1) * 30,
      title: titleText, subtitle: `${metric.name || metric.value} · ${scaleNote}；标签显示完整数值`,
      titleFontSize: 25, titleFontWeight: 600, titleFill: '#182B49',
      subtitleFontSize: 15, subtitleFill: '#607087', subtitleFillOpacity: 1, spacing: 12,
    },
    coordinate: horizontal ? { transform: [{ type: 'transpose' }] } : {},
    style: { ...options.style, fill: '#3578D4', maxWidth: horizontal ? 28 : 56 },
    axis: {
      x: {
        title: false, tick: false, line: false,
        labelFontSize: 18, labelFill: '#24364B', labelOpacity: 1, labelSpacing: 14,
        labelAutoHide: false, labelAutoEllipsis: false, labelAutoRotate: false,
        labelAutoWrap: false, labelFormatter: value => wrap(value, horizontal ? 9 : 7),
      },
      y: {
        title: false, tick: false, line: false, grid: true,
        gridStroke: '#E7EDF4', gridLineDash: [3, 4],
        labelFontSize: 14, labelFill: '#67768B', labelOpacity: 1,
        labelFormatter: value => String(formatNumber(Number((Number(value) / divisor).toPrecision(8)))),
      },
    },
    scale: {
      ...options.scale,
      x: { domain: names, padding: 0.35 },
      y: { ...options.scale.y, zero: true, tickCount: 5 },
    },
    labels: [{
      ...options.labels[0],
      position: horizontal ? 'right' : 'top',
      fontSize: 17, fontWeight: 500, fill: '#24364B', fillOpacity: 1,
      dy: horizontal ? 0 : -10, dx: horizontal ? 10 : 0,
      textBaseline: horizontal ? 'middle' : 'bottom',
      textAlign: horizontal ? 'left' : 'center',
      transform: [],
    }],
    animate: false,
  }
  return result
}

module.exports = { readableCategoryOptions }
