<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

const props = defineProps<{
  stage: 'prepare' | 'sql' | 'query' | 'chart'
  status: 'idle' | 'running' | 'complete' | 'error' | 'stopped'
  durations?: Partial<Record<'prepare' | 'sql' | 'query' | 'chart', number>>
}>()
const { t } = useI18n()
const stages = ['prepare', 'sql', 'query', 'chart'] as const
const currentIndex = computed(() => stages.indexOf(props.stage))
const elapsed = ref(0)
let timer: ReturnType<typeof setInterval> | undefined
watch(
  () => props.status,
  (status) => {
    clearInterval(timer)
    if (status === 'running') {
      const started = performance.now()
      elapsed.value = 0
      timer = setInterval(() => {
        elapsed.value = Math.floor((performance.now() - started) / 1000)
      }, 1000)
    }
  },
  { immediate: true }
)
onBeforeUnmount(() => clearInterval(timer))

function duration(stage: (typeof stages)[number]) {
  const value = props.durations?.[stage]
  return typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(2)} s` : '—'
}
</script>

<template>
  <div
    v-if="status !== 'idle'"
    class="query-progress"
    :class="status"
    :aria-busy="status === 'running'"
  >
    <div class="progress-heading" role="status" aria-live="polite">
      <span v-if="status === 'running'" class="spinner" aria-hidden="true"></span>
      <span>{{
        t(`qa.query_progress.${status === 'running' ? 'running_' + stage : status}`)
      }}</span>
      <span v-if="status === 'running'" class="elapsed">{{
        t('qa.query_progress.waited', { seconds: elapsed })
      }}</span>
    </div>
    <ol class="stages" :aria-label="t('qa.query_progress.stages')">
      <li
        v-for="(item, index) in stages"
        :key="item"
        :class="{
          active: status === 'running' && item === stage,
          done: durations?.[item] !== undefined || (status === 'running' && index < currentIndex),
        }"
      >
        <span class="step-number">{{ index + 1 }}</span>
        <span>{{ t(`qa.query_progress.${item}`) }}</span>
        <span v-if="status !== 'running'" class="duration">{{ duration(item) }}</span>
      </li>
    </ol>
    <div v-if="status !== 'running'" class="timing-note">
      {{ t('qa.query_progress.timing_note') }}
    </div>
  </div>
</template>

<style scoped lang="less">
.query-progress {
  margin: 8px 0 12px;
  padding: 12px 16px;
  border: 1px solid var(--ed-border-color-lighter, #e8ebee);
  border-radius: 8px;
  font-size: 13px;
  line-height: 20px;
  background: var(--ed-fill-color-light, #f7f9fa);
  color: var(--ed-text-color-regular, #606266);
}
.progress-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-weight: 500;
}
.elapsed {
  margin-left: auto;
  font-weight: 400;
  color: var(--ed-text-color-secondary, #909399);
}
.stages {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 20px;
  padding: 0;
  margin: 10px 0 0;
  list-style: none;
}
li {
  display: flex;
  align-items: center;
  gap: 6px;
}
.step-number {
  display: inline-flex;
  justify-content: center;
  align-items: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #e5e8eb;
  font-size: 11px;
}
.active,
.done .step-number {
  color: var(--ed-color-primary, #1bb991);
}
.active {
  font-weight: 600;
}
.duration {
  font-variant-numeric: tabular-nums;
}
.timing-note {
  margin-top: 8px;
  font-size: 12px;
  color: var(--ed-text-color-secondary, #909399);
}
.error .progress-heading {
  color: var(--ed-color-danger, #f56c6c);
}
.spinner {
  width: 12px;
  height: 12px;
  border: 2px solid #d5e9e3;
  border-top-color: var(--ed-color-primary, #1bb991);
  border-radius: 50%;
  animation: spin 1s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .spinner {
    animation: none;
  }
}
</style>
