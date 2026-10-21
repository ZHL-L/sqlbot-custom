import type { ChartAxis, ChartData } from '@/views/chat/component/BaseChart.ts'

/**
 * 为数值添加千分符，保持原有小数位数不变
 * 纯字符串处理，避免精度丢失
 * 支持：正负整数、小数、字符串格式的数值
 */
export function formatNumber(value: any): string | number {
  if (value === null || value === undefined || value === '') {
    return value
  }

  let str: string
  if (typeof value === 'string') {
    str = value.trim()
  } else if (typeof value === 'number') {
    str = String(value)
  } else {
    return value
  }

  const match = str.match(/^([+-])?(\d+)(\.(\d+))?$/)
  if (!match) {
    return value
  }

  const sign = match[1] || ''
  const intPart = match[2]
  const decPart = match[3] || ''

  const formattedInt = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ',')

  return sign + formattedInt + decPart
}

interface CheckedData {
  isPercent: boolean
  data: Array<ChartData>
}

export function isPercentValue(value: unknown): boolean {
  return typeof value === 'string' && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*%$/.test(value.trim())
}

export function formatPercent(value: unknown): string {
  const number = Number(String(value).trim().replace(/%$/, '').trim())
  return Number.isFinite(number)
    ? `${new Intl.NumberFormat('en-US', { maximumFractionDigits: 2, useGrouping: false }).format(number)}%`
    : String(value)
}

export function hasMixedUnits(axes: Array<{ value: string }>, data: ChartData[]): boolean {
  const units = axes.map(axis => data.some(row => isPercentValue(row[axis.value])))
  return units.some(Boolean) && units.some(unit => !unit)
}

export function getAxesWithFilter(axes: ChartAxis[]): {
  x: ChartAxis[]
  y: ChartAxis[] // 过滤后的 y
  series: ChartAxis[]
  multiQuota: string[] // series 为空时返回 multi-quota 为 true 的 y 轴 value 列表
  multiQuotaName?: string
} {
  const groups = {
    x: [] as ChartAxis[],
    y: [] as ChartAxis[],
    series: [] as ChartAxis[],
    multiQuota: [] as string[],
    multiQuotaName: undefined as string | undefined,
  }

  // 分组
  axes.forEach((axis) => {
    if (axis.type === 'x') groups.x.push(axis)
    else if (axis.type === 'y') groups.y.push(axis)
    else if (axis.type === 'series') groups.series.push(axis)
    else if (axis.type === 'other-info') groups.multiQuotaName = axis.value
  })

  // 应用过滤规则
  if (groups.series.length > 0) {
    groups.y = groups.y.slice(0, 1)
  } else {
    const multiQuotaY = groups.y.filter((item) => item['multi-quota'] === true)
    groups.multiQuota = multiQuotaY.map((item) => item.value)
    if (multiQuotaY.length > 0) {
      groups.y = multiQuotaY
    }
  }

  return groups
}

export function processMultiQuotaData(
  x: Array<ChartAxis>,
  y: Array<ChartAxis>,
  multiQuota: Array<string>,
  multiQuotaName: string = 'sqlbot_auto_series',
  data: Array<ChartData>
) {
  const _list: Array<ChartData> = []
  const _map: { [propName: string]: ChartAxis } = {}
  y.forEach((axis) => {
    _map[axis.value] = axis
  })
  for (const datum of data) {
    multiQuota.forEach((quota) => {
      const _data: { [propName: string]: any } = {}
      for (const xAxis of x) {
        _data[xAxis.value] = datum[xAxis.value]
      }
      _data['sqlbot_auto_quota'] = datum[quota]
      _data['sqlbot_auto_series'] = _map[quota].name
      _data['sqlbot_axis_format'] = _map[quota].formatNumber
      _list.push(_data)
    })
  }

  return {
    data: _list,
    y: [{ name: 'sqlbot_auto_quota', value: 'sqlbot_auto_quota', type: 'y' } as ChartAxis],
    series: [{ name: multiQuotaName, value: 'sqlbot_auto_series', type: 'series' } as ChartAxis],
  }
}

export function checkIsPercent(valueAxes: Array<ChartAxis>, data: Array<ChartData>): CheckedData {
  const values = data.flatMap(row => valueAxes.map(axis => row[axis.value]))
    .filter(value => value !== null && value !== undefined && value !== '')
  return {
    isPercent: values.length > 0 && values.every(isPercentValue),
    data: data.map(row => {
      const copy = { ...row }
      for (const axis of valueAxes) {
        const value = row[axis.value]
        const percent = isPercentValue(value)
        copy.sqlbot_value_percent = percent
        if (value === null || value === undefined || value === '') continue
        const number = Number(percent ? String(value).trim().slice(0, -1) : value)
        copy[axis.value] = Number.isFinite(number) ? number : null
      }
      return copy
    }),
  }
}
