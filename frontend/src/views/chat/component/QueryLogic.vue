<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import { useClipboard, useElementSize, useResizeObserver, useWindowSize } from '@vueuse/core'
import { ElMessage } from 'element-plus-secondary'
import SQLComponent from './SQLComponent.vue'
import { readQueryLogic, queryFlow, queryMap, stepExplanation } from './query-logic'
const props = defineProps<{ sql: string }>()
const tab = ref('logic')
const wrap = ref(true)
const logic = computed(() => readQueryLogic(props.sql))
const flow = computed(() => queryFlow(logic.value.steps))
const selected = ref(0)
const edgeId = ref(-1)
watch(flow, graph => {
  selected.value = graph.nodes.find(n => n.detail === '输出')?.id ?? 0
  edgeId.value = -1
}, { immediate: true })
const active = computed(() => flow.value.nodes[selected.value])
const edge = computed(() => flow.value.links[edgeId.value])
const allTables = ref(false)
const diagram = computed(() => queryMap(flow.value, allTables.value))
const columns = computed(() => {
  const result: (typeof diagram.value.cards)[] = []
  for (const card of diagram.value.cards) (result[card.column] ??= []).push(card)
  return result
})
const viewport = ref<HTMLElement>()
const canvas = ref<HTMLElement>()
const { width: available } = useElementSize(viewport)
const { width, height } = useElementSize(canvas, undefined, { box: 'border-box' })
const { height: windowHeight } = useWindowSize()
const manualScale = ref<number>()
const scale = computed(() => manualScale.value ?? Math.min(1.15, (available.value || 900) / (width.value || 900),
  Math.max(240, windowHeight.value * 0.66) / (height.value || 400)))
function changeScale(delta: number) {
  manualScale.value = Math.max(0.2, Math.min(2, scale.value + delta))
}
const marker = 'query-arrow-' + useId().replace(/[^\w-]/g, '')
const paths = ref<{ index: number; d: string }[]>([])
function measureLinks() {
  const elements = new Map<number, HTMLElement>()
  canvas.value?.querySelectorAll<HTMLElement>('[data-node]').forEach(el => elements.set(Number(el.dataset.node), el))
  paths.value = diagram.value.links.flatMap(e => {
    const a = elements.get(e.from), b = elements.get(e.to)
    if (!a || !b) return []
    const peers = diagram.value.links.filter(link => link.to === e.to)
      .sort((p,q) => elements.get(p.from)!.offsetTop - elements.get(q.from)!.offsetTop)
    const x = a.offsetLeft + a.offsetWidth, y = a.offsetTop + a.offsetHeight / 2
    const endX = b.offsetLeft - 3, endY = b.offsetTop + b.offsetHeight * (1 + peers.indexOf(e)) / (peers.length + 1)
    const lane = (1 + peers.indexOf(e)) / (1 + peers.length)
    const mid = x + (endX - x) * (0.25 + 0.5 * lane)
    const turn = Math.min(9, Math.abs(endY - y) / 2), dy = Math.sign(endY - y) * turn
    const d = `M ${x} ${y} H ${mid-turn} Q ${mid} ${y} ${mid} ${y+dy} V ${endY-dy} Q ${mid} ${endY} ${mid+turn} ${endY} H ${endX}`
    return [{ index: e.index, d }]
  })
}
useResizeObserver(canvas, measureLinks)
watch([diagram, canvas, tab], async () => { await nextTick(); measureLinks() }, { flush: 'post' })
watch(diagram, graph => {
  manualScale.value = undefined
  if (!graph.cards.some(c => c.id === selected.value)) selectNode(flow.value.nodes.find(n => n.detail === '输出')?.id ?? 0)
})
const related = computed(() => flow.value.links.map((e,i) => ({ ...e, i })).filter(e => e.to === selected.value || e.from === selected.value))
function selectNode(id: number) { selected.value = id; edgeId.value = -1 }
function selectEdge(i: number) { edgeId.value = i; selected.value = flow.value.links[i]!.to }
const { copy } = useClipboard({ legacy: true })
async function copySql() {
  try { await copy(props.sql); ElMessage.success('SQL 已复制') }
  catch { ElMessage.error('复制失败，请手动选择 SQL 复制') }
}
</script>

<template>
  <div class="query-logic">
    <el-tabs v-model="tab">
      <el-tab-pane label="逻辑解读" name="logic">
        <template v-if="logic.supported && active">
          <header class="map-heading"><strong>查询关系图</strong>
            <div class="map-controls">
              <button :aria-pressed="!allTables" @click="allTables=false">业务总览</button>
              <button :aria-pressed="allTables" @click="allTables=true">全部关联</button>
            </div>
            <div class="map-controls zoom">
              <button aria-label="缩小" @click="changeScale(-0.15)">−</button>
              <button title="适应窗口" @click="manualScale=undefined">适应窗口</button>
              <button aria-label="放大" @click="changeScale(0.15)">＋</button>
            </div>
          </header>
          <div ref="viewport" class="map-scroll" tabindex="0" aria-label="查询关系图，选择节点或连线查看详情">
            <div class="map-frame" :style="{width:width*scale+'px',height:height*scale+'px'}">
            <div ref="canvas" class="map" :style="{transform:'scale('+scale+')'}">
              <svg width="100%" height="100%" aria-hidden="true">
                <defs><marker :id="marker" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
                  <path d="M1 1 L7 4 L1 7" fill="none" stroke="#6686a3"/>
                </marker></defs>
                <g v-for="path in paths" :key="path.index" @click="selectEdge(path.index)">
                  <path :d="path.d" class="wire" :marker-end="'url(#'+marker+')'" :class="{lit:edgeId===path.index}"/>
                  <path :d="path.d" class="hit"><title>{{ flow.links[path.index]?.condition }}</title></path>
                </g>
              </svg>
              <div v-for="(col,i) in columns" :key="i" class="map-column">
                <button v-for="n in col" :key="n.id" :data-node="n.id" class="node" :class="{chosen:selected===n.id}"
                  :title="flow.nodes[n.id]?.detail" :aria-pressed="selected===n.id" @click="selectNode(n.id)">
                  <b>{{ n.title }}</b><small>{{ n.caption }}</small>
                </button>
              </div>
            </div>
            </div>
          </div>
          <article :key="selected+'-'+edgeId" class="logic-step">
            <header><h3>{{ edge ? flow.nodes[edge.from]?.title + ' → ' + active.title : active.title }}</h3></header>
            <section class="logic-branch">
              <template v-if="edge">
                <dl><dt>{{ edge.title }}</dt><dd v-if="edge.condition">{{ edge.condition }}</dd></dl>
                <p v-if="edge.warning" class="warning">{{ edge.warning }}</p>
              </template>
              <template v-else>
                <p v-for="line in stepExplanation(active)" :key="line">{{ line }}</p>
                <div v-if="related.length" class="related"><button v-for="e in related" :key="e.i" @click="selectEdge(e.i)">
                  {{ flow.nodes[e.from]?.title }} → {{ flow.nodes[e.to]?.title }}
                </button></div>
                <p v-for="e in related.filter(e=>e.warning && e.to===selected)" :key="e.i" class="warning">{{ e.warning }}</p>
                <dl v-for="(row,i) in active.rows" :key="i"><dt>{{ row.label }}</dt><dd>{{ row.value }}</dd></dl>
              </template>
            </section>
            <details v-if="active.sql"><summary>查看此步骤 SQL</summary><SQLComponent :sql="active.sql" /></details>
          </article>
        </template>
        <p v-else>这段 SQL 暂不支持关系图解读，可切换到“原始 SQL”查看。</p>
      </el-tab-pane>
      <el-tab-pane label="原始 SQL" name="sql">
        <div class="sql-actions"><el-switch v-model="wrap" active-text="自动换行" /><el-button @click="copySql">复制 SQL</el-button></div>
        <div :class="['query-source', { wrap }]"><SQLComponent :sql="sql" /></div>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped lang="less">
.query-logic { color: #1f2937; }
.logic-summary { padding: 18px; background: #eef8f5; border-radius: 10px; margin-bottom: 24px; line-height: 1.7; p { margin: 6px 0; } span { color: #657681; font-size: 12px; } }
.logic-step { border: 1px solid #e2e7eb; border-radius: 10px; margin-bottom: 20px; overflow: hidden; header { display:flex; align-items:center; gap:12px; padding:16px; background:#f7f9fa; } h3 { margin:0; font-size:15px; overflow-wrap:anywhere; } }
.step-number { background:#138e79; color:white; border-radius:50%; width:26px; height:26px; display:grid; place-items:center; flex-shrink:0; }
.logic-branch { padding: 0 18px; h4 { font-size:13px; color:#657681; } }
dl { margin:16px 0; } dt { font-size:12px; color:#657681; margin-bottom:6px; } dd { margin:0; white-space:pre-wrap; overflow-wrap:anywhere; font:13px/1.8 ui-monospace, Consolas, monospace; }
.merge-note { margin: 16px -18px; padding:10px 18px; background:#fff7e8; color:#865916; font-size:13px; }
details { padding:12px 18px; border-top:1px solid #edf0f2; summary { cursor:pointer; color:#138e79; font-size:13px; } :deep(.hljs) { white-space:pre-wrap; overflow-wrap:anywhere; font-size:13px; } }
.sql-actions { display:flex; justify-content:space-between; align-items:center; margin-bottom:12px; }
.query-source :deep(.hljs) { margin:0; font:13px/1.8 ui-monospace, Consolas, monospace; }
.query-source.wrap :deep(.hljs) { white-space:pre-wrap; overflow-wrap:anywhere; }
.map-heading {display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:14px 0;color:#213e36}
.map-controls {display:inline-flex;border:1px solid #d5dfe7;border-radius:7px;padding:2px;gap:2px}
.map-controls button {border:0;border-radius:4px;background:white;padding:5px 9px;cursor:pointer;color:#496078}
.map-controls button:hover,.map-controls button[aria-pressed=true] {background:#e5f1fc;color:#114e82}
.zoom {margin-left:auto}
.map-scroll {border:1px solid #d9e4ed;border-radius:12px;overflow:auto;max-height:72vh;background:white;margin-bottom:14px}
.map-frame {position:relative;overflow:hidden;margin-inline:auto}
.map {position:absolute;top:0;left:0;transform-origin:top left;display:flex;gap:52px;width:max-content;padding:18px;box-sizing:border-box}
.map-column {display:flex;flex-direction:column;align-items:stretch;justify-content:center;gap:18px;width:194px}
.map svg {position:absolute;inset:0}
.wire,.hit {fill:none}
.wire {stroke:#8aa1b6;stroke-width:1.4}
.wire.lit {stroke:#22659c;stroke-width:2.4}
.hit {stroke:transparent;stroke-width:14;cursor:pointer}
.node {z-index:1;box-sizing:border-box;width:100%;min-height:64px;border:1px solid #bfd4e5;border-radius:14px;background:#e7f3fe;text-align:center;padding:10px 12px;cursor:pointer;color:#164e7a}
.node b,.node small {display:block;white-space:normal;overflow-wrap:anywhere;text-wrap:pretty}
.node b {font-size:15px;font-weight:600;line-height:1.45}
.node small {margin-top:3px;font-size:13px;line-height:1.45;color:#365e81}
.node:hover,.node.chosen {border-color:#5285ad;background:#d8ecfc}
.node.chosen {box-shadow:inset 0 0 0 1px #5285ad}
.related {display:flex;gap:6px;flex-wrap:wrap;margin:12px 0}
.related button {background:#f3f7f5;border:1px solid #d5e2da;border-radius:5px;color:#296953;padding:4px 8px;cursor:pointer}
.warning {padding:10px;background:#fff4d9;color:#775420}
</style>
