<script setup lang="ts">
import ChartComponent from '@/views/chat/component/ChartComponent.vue'
import type { ChatMessage } from '@/api/chat.ts'
import { computed, nextTick, ref } from 'vue'
import type { ChartTypes } from '@/views/chat/component/BaseChart.ts'
import { useI18n } from 'vue-i18n'
import { hasMixedUnits } from './charts/utils'

const props = withDefaults(
  defineProps<{
    id?: number | string
    chartType: ChartTypes
    message: ChatMessage
    data: Array<{ [key: string]: any }>
    loadingData?: boolean
    showLabel?: boolean
    thousandsSeparatorList?: Array<string>
  }>(),
  {
    id: 'default_chat_id',
    thousandsSeparatorList: () => [],
  }
)

const { t } = useI18n()

const chartObject = computed<{
  type: ChartTypes
  title: string
  axis: {
    x: { name: string; value: string }
    y: { name: string; value: string } | Array<{ name: string; value: string }>
    series: { name: string; value: string }
    'multi-quota': {
      name: string
      value: Array<string>
    }
  }
  columns: Array<{ name: string; value: string }>
}>(() => {
  if (props.message?.record?.chart) {
    return JSON.parse(props.message.record.chart)
  }
  return {}
})

const xAxis = computed(() => {
  const axis = chartObject.value?.axis
  if (axis?.x) {
    return [axis.x]
  }
  return []
})
const yAxis = computed(() => {
  const axis = chartObject.value?.axis
  if (!axis?.y) {
    return []
  }

  const y = axis.y
  const multiQuotaValues = axis['multi-quota']?.value || []

  // 统一处理为数组
  const yArray = Array.isArray(y) ? [...y] : [{ ...y }]

  // 标记 multi-quota
  return yArray.map((item) => ({
    ...item,
    'multi-quota': multiQuotaValues.includes(item.value),
  }))
})
const series = computed(() => {
  const axis = chartObject.value?.axis
  if (axis?.series) {
    return [axis.series]
  }
  return []
})

const multiQuotaName = computed(() => {
  return chartObject.value?.axis?.['multi-quota']?.name
})

const chartRef = ref()
const selectedMetric = ref('')
const separateMetrics = computed(() =>
  props.chartType !== 'table' && hasMixedUnits(yAxis.value, props.data))
const visibleYAxis = computed(() => {
  if (!separateMetrics.value) return yAxis.value
  return [yAxis.value.find(axis => axis.value === selectedMetric.value) || yAxis.value[0]!]
    .map(axis => ({ ...axis, 'multi-quota': false }))
})
function selectMetric(value: string) {
  selectedMetric.value = value
  onTypeChange()
}

function onTypeChange() {
  nextTick(() => {
    chartRef.value?.destroyChart()
    chartRef.value?.renderChart()
  })
}
function getViewInfo() {
  return {
    chart: {
      columns: chartObject.value?.columns,
      type: props.chartType,
      xAxis: xAxis.value,
      yAxis: visibleYAxis.value,
      series: series.value,
      title: chartObject.value.title,
    },
    data: { data: props.data },
  }
}
function getExcelData() {
  return chartRef.value?.getExcelData()
}

defineExpose({
  onTypeChange,
  getViewInfo,
  getExcelData,
  getBaseAxis: () => {
    return chartRef.value?.getBaseAxis() ?? []
  },
})
</script>

<template>
  <div v-if="message.record?.chart" class="chart-base-container">
    <div v-if="separateMetrics" class="metric-selector">
      <span>数量与占比单位不同，分开查看</span>
      <el-radio-group :model-value="visibleYAxis[0]?.value" @change="(value: string | number | boolean | undefined) => selectMetric(String(value))">
        <el-radio-button v-for="metric in yAxis" :key="metric.value" :value="metric.value">{{ metric.name }}</el-radio-button>
      </el-radio-group>
    </div>
    <div class="chart-body">
    <ChartComponent
      v-if="message.record.id && data?.length > 0"
      :id="id ?? 'default_chat_id'"
      ref="chartRef"
      :type="chartType"
      :columns="chartObject?.columns"
      :x="xAxis"
      :y="visibleYAxis"
      :series="series"
      :data="data"
      :multi-quota-name="multiQuotaName"
      :show-label="showLabel"
      :thousands-separator-list="thousandsSeparatorList"
    />
    <el-empty v-else :description="loadingData ? t('chat.loading_data') : t('chat.no_data')" />
    </div>
  </div>
</template>

<style scoped lang="less">
.chart-base-container {
  display: flex;
  flex-direction: column;
  height: 100%;
  width: 100%;
  border-radius: 12px;
  background: rgba(224, 224, 226, 0.29);
}
.chart-body { flex: 1; min-height: 0; }
.metric-selector { display:flex; flex-wrap:wrap; align-items:center; gap:12px; padding:8px 16px; background:white; font-size:12px; color:#646a73; }
</style>
