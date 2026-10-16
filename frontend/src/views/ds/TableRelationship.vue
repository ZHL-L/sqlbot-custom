<script lang="ts" setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus-secondary'
import { Graph, Shape } from '@antv/x6'
import { datasourceApi } from '@/api/datasource'
import {
  exportRelations,
  importRelations,
  completeFields,
  keyOf,
  relationKey,
  relatedIds,
  serializeRelations,
  visibleFields,
  layoutRelations,
  edgeSides,
  relationVertices,
  type FieldMode,
  type RelationCell,
  type RelationField,
} from './relationship-model'

const props = withDefaults(defineProps<{ id: number | string; dragging: boolean }>(), {
  id: 0,
  dragging: false,
})
const emits = defineEmits(['getTableName', 'saved'])
const WIDTH = 300,
  HEADER = 48,
  ROW = 48
const canvas = ref<HTMLElement>()
const loading = ref(false),
  saving = ref(false),
  loadError = ref(false),
  dirty = ref(false)
const mode = ref<FieldMode>('noted'),
  showList = ref(true),
  search = ref(''),
  selected = ref('')
const nodes = ref<RelationCell[]>([]),
  edges = ref<RelationCell[]>([])
const tables = ref<RelationCell[]>([]),
  fields = ref<Record<string, RelationField[]>>({})
const dialog = ref(false),
  editingId = ref(''),
  formBusy = ref(false)
const form = reactive({ sourceTable: '', sourceField: '', targetTable: '', targetField: '' })
const tooltip = ref<{ x: number; y: number; text: string }>()
const relationItems = ref<HTMLElement>()
const fieldSearch = reactive({ source: '', target: '' })
let graph: Graph | undefined
let rendering = false,
  version = 0,
  disposed = false
const pendingFields = new Map<string, Promise<void>>()
const tableMap = computed(() => new Map(tables.value.map((table) => [keyOf(table.id), table])))
const blocked = computed(() => loading.value || saving.value || loadError.value)
const tableLabel = (id: string) =>
  tableMap.value.get(id)?.table_name ||
  nodes.value.find((node) => keyOf(node.id) === id)?.attrs?.label?.text ||
  `已移除的表 (${id})`
const nodeFields = (node: RelationCell) =>
  completeFields(node, fields.value[keyOf(node.id)] || [], edges.value)
const fieldLabel = (field: RelationField) =>
  `${field.field_name}${field.custom_comment?.trim() ? ` · ${field.custom_comment.trim()}` : ''}`
function endpointLabel(end: any) {
  const id = keyOf(end?.cell),
    node = nodes.value.find((item) => keyOf(item.id) === id)
  const field = node ? nodeFields(node).find((item) => item.id === keyOf(end?.port)) : undefined
  return `${tableLabel(id)}.${field?.field_name || end?.port || '?'}`
}
function endpointValid(end: any) {
  return (
    tableMap.value.has(keyOf(end?.cell)) &&
    !!fields.value[keyOf(end?.cell)]?.some((field) => field.id === keyOf(end?.port))
  )
}
const relationRows = computed(() =>
  edges.value.map((edge) => ({
    id: keyOf(edge.id),
    left: endpointLabel(edge.source),
    right: endpointLabel(edge.target),
    invalid: !endpointValid(edge.source) || !endpointValid(edge.target),
  }))
)
const filteredRelations = computed(() =>
  relationRows.value.filter((row) =>
    `${row.left} ${row.right}`.toLowerCase().includes(search.value.trim().toLowerCase())
  )
)
const selectedRelation = computed(() => relationRows.value.find((row) => row.id === selected.value))
const formReady = computed(
  () => form.sourceTable && form.sourceField && form.targetTable && form.targetField
)
function fieldOptions(id: string, query = '') {
  // The form offers all fields, prioritizing business notes, regardless of the canvas filter.
  return [...(fields.value[id] || [])]
    .filter((field) => fieldLabel(field).toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => Number(!!b.custom_comment?.trim()) - Number(!!a.custom_comment?.trim()))
}
function notifyTables() {
  emits(
    'getTableName',
    nodes.value.map((node) => tableMap.value.get(keyOf(node.id))?.id ?? node.id)
  )
}
async function ensureFields(id: string) {
  if (!id || fields.value[id] || !tableMap.value.has(id)) return
  if (pendingFields.has(id)) return pendingFields.get(id)
  const token = version
  const task = (async () => {
    const result: any = await datasourceApi.fieldList(props.id as any, id as any)
    if (token === version && !disposed)
      fields.value[id] = result.map((field: any) => ({ ...field, id: keyOf(field.id) }))
  })()
  pendingFields.set(id, task)
  try {
    await task
  } finally {
    if (pendingFields.get(id) === task) pendingFields.delete(id)
  }
}
function capturePositions() {
  for (const node of nodes.value) {
    const cell = graph?.getCellById(keyOf(node.id))
    if (cell?.isNode()) node.position = cell.position()
  }
}
function newNode(id: string, position?: { x: number; y: number }) {
  return {
    id,
    shape: 'er-rect',
    position: position || { x: 50 + nodes.value.length * 60, y: 50 + nodes.value.length * 40 },
    attrs: { label: { text: tableLabel(id) } },
  }
}
function selectRelation(id: string, locate = false) {
  const previous = selected.value
  selected.value = id
  showList.value = true
  if (!filteredRelations.value.some((row) => row.id === id)) search.value = ''
  updateSelection(previous)
  nextTick(() => {
    relationItems.value
      ?.querySelector<HTMLElement>('.relation-item.selected')
      ?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  })
  if (locate) {
    const cell = graph?.getCellById(id)
    if (cell) graph?.centerCell(cell)
  }
}
function updateSelection(previous = '') {
  if (!graph) return
  for (const id of new Set([previous, selected.value])) {
    const cell = graph.getCellById(id)
    if (!cell?.isEdge()) continue
    const active = id === selected.value
    cell.attr('line/stroke', active ? '#129e7c' : '#8d9ea7')
    cell.attr('line/strokeWidth', active ? 3 : 1.5)
    cell.setZIndex(active ? 2 : 0)
    cell.removeTools()
    if (active && !blocked.value)
      cell.addTools([
        { name: 'vertices', args: { snapRadius: 12 } },
        { name: 'segments', args: { snapRadius: 12, anchor: () => 'center' } },
        {
          name: 'button-remove',
          args: { distance: '50%', offset: -20, onClick: () => removeRelation(id) },
        },
      ])
  }
  const active = edges.value.find((edge) => keyOf(edge.id) === selected.value)
  for (const node of nodes.value) {
    const id = keyOf(node.id),
      cell = graph.getCellById(id)
    if (!cell?.isNode()) continue
    const ends = [active?.source, active?.target].filter((end) => keyOf(end?.cell) === id)
    cell.attr('body/stroke', ends.length ? '#15ad89' : '#d5dce2')
    cell.attr('body/strokeWidth', ends.length ? 2 : 1)
    for (const port of cell.getPorts())
      cell.portProp(
        port.id!,
        'attrs/row/fill',
        ends.some((end) => keyOf(end.port) === port.id) ? '#e1f6ef' : '#fff'
      )
  }
}
function setLineStyle(style: 'straight' | 'orthogonal') {
  if (blocked.value) return
  const edge = edges.value.find((edge) => keyOf(edge.id) === selected.value)
  if (!edge) return
  edge.data = { ...edge.data, lineStyle: style, manualPath: false }
  edge.vertices = []
  dirty.value = true
  paint()
}
function validNewEdge(edge: RelationCell, ignoreId = '') {
  if (!endpointValid(edge.source) || !endpointValid(edge.target)) return '请选择有效的关联字段'
  if (keyOf(edge.source.cell) === keyOf(edge.target.cell)) return '请选择两张不同的表'
  if (
    edges.value.some(
      (item) => keyOf(item.id) !== ignoreId && relationKey(item) === relationKey(edge)
    )
  )
    return '这两个字段之间已有关联'
  return ''
}
function initGraph() {
  Graph.registerNode('er-rect', { inherit: 'rect' }, true)
  graph = new Graph({
    container: canvas.value!,
    autoResize: true,
    panning: true,
    mousewheel: { enabled: true, modifiers: ['ctrl', 'meta'], factor: 1.1 },
    interacting: () => !blocked.value,
    connecting: {
      allowBlank: false,
      allowLoop: false,
      allowNode: false,
      snap: { radius: 16 },
      router: { name: 'orth' },
      connector: { name: 'rounded', args: { radius: 6 } },
      validateConnection: ({ sourceCell, sourcePort, targetCell, targetPort }) =>
        !!sourcePort && !!targetPort && sourceCell?.id !== targetCell?.id,
      validateEdge: ({ edge }) => {
        const message = validNewEdge(edge.toJSON(), edge.id)
        if (message) ElMessage.warning(message)
        return !message
      },
      createEdge: () =>
        new Shape.Edge({
          attrs: { line: { stroke: '#19a887', strokeWidth: 2, targetMarker: null } },
        }),
    },
  })
  graph.on('edge:connected', ({ edge }) => {
    if (rendering) return
    const data = edge.toJSON(),
      index = edges.value.findIndex((item) => keyOf(item.id) === edge.id)
    if (index === -1) edges.value.push(data)
    else edges.value[index] = data
    dirty.value = true
    nextTick(() => { paint(); selectRelation(edge.id) })
  })
  graph.on('edge:click', ({ edge }) => selectRelation(edge.id))
  graph.on('edge:change:vertices', ({ edge }) => {
    if (rendering || blocked.value) return
    const saved = edges.value.find((item) => keyOf(item.id) === edge.id)
    if (saved) {
      saved.vertices = edge.getVertices().map((point) => ({ x: point.x, y: point.y }))
      saved.data = { ...saved.data, manualPath: true }
      dirty.value = true
    }
  })
  graph.on('blank:click', () => {
    const previous = selected.value
    selected.value = ''
    updateSelection(previous)
  })
  graph.on('node:moved', () => {
    capturePositions()
    dirty.value = true
    paint()
  })
  graph.on('node:mouseenter', ({ node }) => {
    if (!blocked.value)
      node.addTools({
        name: 'button-remove',
        args: { x: WIDTH - 14, y: 17, onClick: () => removeTable(node.id) },
      })
  })
  graph.on('node:mouseleave', ({ node }) => {
    node.removeTools()
    tooltip.value = undefined
  })
  graph.on('node:port:mouseenter', ({ e, node, port }) => {
    const source = nodes.value.find((item) => keyOf(item.id) === node.id)
    const field = source && nodeFields(source).find((item) => item.id === keyOf(port))
    if (field)
      tooltip.value = {
        x: Math.min(e.clientX + 12, window.innerWidth - 390),
        y: Math.min(e.clientY + 16, window.innerHeight - 220),
        text: `${tableLabel(node.id)}.${field.field_name}\n${field.custom_comment?.trim() || (field.missing ? '字段已移除，请检查关联' : '未填写业务备注')}`,
      }
  })
  graph.on('node:port:mouseleave', () => {
    tooltip.value = undefined
  })
}
function paint() {
  if (!graph || disposed) return
  capturePositions()
  rendering = true
  try {
    const selectedEdge = edges.value.find((edge) => keyOf(edge.id) === selected.value)
    const fieldY = new Map<string, Map<string, number>>()
    const renderedNodes = nodes.value.map((node) => {
      const id = keyOf(node.id),
        all = nodeFields(node),
        visible = visibleFields(all, edges.value, id, mode.value)
      fieldY.set(id, new Map(visible.map((field, index) => [field.id, HEADER + ROW * (index + 0.5)])))
      const related = relatedIds(id, edges.value)
      const highlighted = [selectedEdge?.source, selectedEdge?.target].filter(
        (end) => keyOf(end?.cell) === id
      )
      return graph!.createNode({
        id,
        shape: 'er-rect',
        position: node.position,
        width: WIDTH,
        height: HEADER + Math.max(1, visible.length) * ROW,
        markup: [
          { tagName: 'rect', selector: 'body' },
          { tagName: 'rect', selector: 'header' },
          { tagName: 'text', selector: 'label' },
          { tagName: 'text', selector: 'count' },
          { tagName: 'text', selector: 'empty' },
        ],
        attrs: {
          body: {
            fill: '#fff',
            stroke: highlighted.length ? '#15ad89' : '#d5dce2',
            strokeWidth: highlighted.length ? 2 : 1,
            rx: 6,
            ry: 6,
          },
          header: { width: WIDTH, height: HEADER, fill: '#eef6f3', stroke: 'none' },
          label: {
            text: tableLabel(id),
            refX: 12,
            refY: 16,
            textAnchor: 'start',
            fontSize: 12,
            fontWeight: 600,
            textWrap: { width: WIDTH - 38, height: 18, ellipsis: true },
          },
          count: {
            text: `${visible.length} / ${all.length} 个字段${tableMap.value.has(id) ? '' : ' · 表已移除'}`,
            refX: 12,
            refY: 35,
            textAnchor: 'start',
            fontSize: 11,
            fill: '#738078',
          },
          empty: {
            text: visible.length ? '' : '暂无匹配字段，可切换“全部字段”',
            refX: 12,
            refY: HEADER + 25,
            textAnchor: 'start',
            fill: '#87918b',
            fontSize: 12,
          },
        },
        ports: {
          groups: {
            list: {
              position: { name: 'absolute' },
              markup: [
                { tagName: 'rect', selector: 'row' },
                { tagName: 'text', selector: 'name' },
                { tagName: 'text', selector: 'note' },
                { tagName: 'circle', selector: 'dot' },
                { tagName: 'circle', selector: 'dotLeft' },
              ],
              attrs: {
                row: {
                  x: -WIDTH,
                  y: -ROW / 2,
                  width: WIDTH,
                  height: ROW,
                  fill: '#fff',
                  stroke: '#edf0f2',
                  strokeWidth: 0.5,
                },
                name: {
                  x: -WIDTH + 12,
                  y: -6,
                  fontSize: 12,
                  fill: '#25342e',
                  textAnchor: 'start',
                  textVerticalAnchor: 'middle',
                },
                note: {
                  x: -WIDTH + 12,
                  y: 12,
                  fontSize: 11,
                  fill: '#7a857f',
                  textAnchor: 'start',
                  textVerticalAnchor: 'middle',
                },
                dot: {
                  r: 5,
                  magnet: true,
                  fill: '#fff',
                  stroke: '#19a887',
                  strokeWidth: 2,
                  cursor: 'crosshair',
                },
                dotLeft: {
                  cx: -WIDTH,
                  r: 5,
                  magnet: true,
                  fill: '#fff',
                  stroke: '#19a887',
                  strokeWidth: 2,
                  cursor: 'crosshair',
                },
              },
            },
          },
          items: visible.map((field, index) => ({
            id: field.id,
            group: 'list',
            args: { x: WIDTH, y: HEADER + ROW * (index + 0.5) },
            attrs: {
              name: { text: shorten(field.field_name, 33) },
              note: {
                text: shorten(
                  field.missing
                    ? '⚠ 字段已移除'
                    : field.custom_comment?.trim() ||
                        (related.has(field.id) ? '已关联 · 无业务备注' : '无业务备注'),
                  44
                ),
                fill: field.missing ? '#c65c35' : '#7a857f',
              },
              row: {
                fill: highlighted.some((end) => keyOf(end.port) === field.id) ? '#e1f6ef' : '#fff',
              },
              dot: {
                magnet: !field.missing && tableMap.value.has(id),
                fill: related.has(field.id) ? '#19a887' : '#fff',
              },
              dotLeft: {
                magnet: !field.missing && tableMap.value.has(id),
                fill: related.has(field.id) ? '#19a887' : '#fff',
              },
            },
          })),
        },
      })
    })
    const ids = new Set(nodes.value.map((node) => keyOf(node.id)))
    const positions = Object.fromEntries(nodes.value.map((node) => [keyOf(node.id), node.position]))
    const renderedEdges = edges.value
      .filter((edge) => ids.has(keyOf(edge.source?.cell)) && ids.has(keyOf(edge.target?.cell)))
      .map((edge) => {
        const sides = edgeSides(edge, positions)
        const point = (end: any, side: string) => ({
          x: (positions[keyOf(end.cell)]?.x || 0) + (side === 'right' ? WIDTH : 0),
          y: (positions[keyOf(end.cell)]?.y || 0) + (fieldY.get(keyOf(end.cell))?.get(keyOf(end.port)) || HEADER),
        })
        return graph!.createEdge({
          ...edge,
          id: keyOf(edge.id),
          shape: 'edge',
          tools: [],
          labels: [],
          source: {
            cell: keyOf(edge.source.cell),
            port: keyOf(edge.source.port),
            magnet: sides.source === 'left' ? 'dotLeft' : 'dot',
            anchor: 'center',
            connectionPoint: 'anchor',
          },
          target: {
            cell: keyOf(edge.target.cell),
            port: keyOf(edge.target.port),
            magnet: sides.target === 'left' ? 'dotLeft' : 'dot',
            anchor: 'center',
            connectionPoint: 'anchor',
          },
          vertices: relationVertices(edge, point(edge.source, sides.source), point(edge.target, sides.target)),
          router: { name: 'normal' },
          connector: {
            name: edge.data?.lineStyle === 'straight' ? 'normal' : 'rounded',
            args: { radius: 6 },
          },
          zIndex: keyOf(edge.id) === selected.value ? 2 : 0,
          attrs: {
            line: {
              stroke: keyOf(edge.id) === selected.value ? '#129e7c' : '#8d9ea7',
              strokeWidth: keyOf(edge.id) === selected.value ? 3 : 1.5,
              targetMarker: null,
              strokeDasharray:
                endpointValid(edge.source) && endpointValid(edge.target) ? '' : '6 4',
            },
          },
        })
      })
    graph.resetCells([...renderedNodes, ...renderedEdges])
    updateSelection()
  } finally {
    rendering = false
  }
}
function shorten(text: string, max: number) {
  const line = text.replace(/\s+/g, ' ')
  let width = 0,
    result = ''
  for (const character of line) {
    width += character.charCodeAt(0) > 255 ? 2 : 1
    if (width > max) return result + '…'
    result += character
  }
  return result
}
async function load() {
  const token = ++version
  loading.value = true
  loadError.value = false
  selected.value = ''
  dialog.value = false
  pendingFields.clear()
  fields.value = {}
  nodes.value = []
  edges.value = []
  graph?.clearCells()
  try {
    const [saved, latest]: any[] = await Promise.all([
      datasourceApi.relationGet(props.id),
      datasourceApi.tableList(props.id as any),
    ])
    if (token !== version || disposed) return
    tables.value = latest
    nodes.value = saved.filter((cell: RelationCell) => cell.shape !== 'edge')
    edges.value = saved
      .filter((cell: RelationCell) => cell.shape === 'edge')
      .map((edge: RelationCell) => ({ ...edge, id: edge.id || `relation-${crypto.randomUUID()}` }))
    await Promise.all(nodes.value.map((node) => ensureFields(keyOf(node.id))))
    if (token !== version || disposed) return
    // Retain orphaned edges for explicit repair, rather than silently removing them.
    for (const edge of edges.value)
      for (const end of [edge.source, edge.target]) {
        const id = keyOf(end?.cell)
        if (id && !nodes.value.some((node) => keyOf(node.id) === id)) {
          nodes.value.push(newNode(id))
          await ensureFields(id)
        }
      }
    if (token !== version || disposed) return
    for (const node of nodes.value)
      node.attrs = {
        ...node.attrs,
        label: { ...node.attrs?.label, text: tableLabel(keyOf(node.id)) },
      }
    dirty.value = false
    if (nodes.value.some((node) => node.data?.relationLayoutVersion !== 2)) arrange(false)
    else paint()
    notifyTables()
    fitView()
  } catch {
    if (token === version && !disposed) loadError.value = true
  } finally {
    if (token === version) loading.value = false
  }
}
async function drop(event: DragEvent) {
  if (blocked.value) return
  try {
    const table = JSON.parse(event.dataTransfer?.getData('table') || '{}'),
      id = keyOf(table.id)
    if (!tableMap.value.has(id) || nodes.value.some((node) => keyOf(node.id) === id)) return
    loading.value = true
    const token = version
    await ensureFields(id)
    if (token !== version || disposed) return
    capturePositions()
    nodes.value.push(newNode(id, graph?.pageToLocal(event.pageX, event.pageY)))
    dirty.value = true
    paint()
    notifyTables()
  } catch {
    ElMessage.error('加载表字段失败，请重试')
  } finally {
    loading.value = false
  }
}
function openEditor(id = '') {
  fieldSearch.source = ''
  fieldSearch.target = ''
  const edge = edges.value.find((item) => keyOf(item.id) === id)
  editingId.value = id
  Object.assign(form, {
    sourceTable: keyOf(edge?.source?.cell),
    sourceField: keyOf(edge?.source?.port),
    targetTable: keyOf(edge?.target?.cell),
    targetField: keyOf(edge?.target?.port),
  })
  dialog.value = true
}
async function changeTable(side: 'source' | 'target') {
  fieldSearch[side] = ''
  form[`${side}Field`] = ''
  formBusy.value = true
  try {
    await ensureFields(form[`${side}Table`])
  } catch {
    ElMessage.error('加载字段失败，请重新选择该表')
  } finally {
    formBusy.value = false
  }
}
function applyRelation() {
  const old = edges.value.find((item) => keyOf(item.id) === editingId.value)
  const edge = {
    ...old,
    id: old?.id || `relation-${crypto.randomUUID()}`,
    shape: 'edge',
    source: { cell: form.sourceTable, port: form.sourceField },
    target: { cell: form.targetTable, port: form.targetField },
  }
  const message = validNewEdge(edge, editingId.value)
  if (message) {
    ElMessage.warning(message)
    return
  }
  capturePositions()
  for (const id of [form.sourceTable, form.targetTable])
    if (!nodes.value.some((node) => keyOf(node.id) === id)) nodes.value.push(newNode(id))
  if (old) edges.value = edges.value.map((item) => (item === old ? edge : item))
  else edges.value.push(edge)
  dirty.value = true
  dialog.value = false
  notifyTables()
  selectRelation(keyOf(edge.id))
  arrange()
  fit()
}
function removeRelation(id: string) {
  if (blocked.value || !id) return
  edges.value = edges.value.filter((edge) => keyOf(edge.id) !== id)
  if (selected.value === id) selected.value = ''
  dirty.value = true
  paint()
}
async function removeTable(id: string) {
  const count = edges.value.filter((edge) =>
    [edge.source, edge.target].some((end) => keyOf(end?.cell) === id)
  ).length
  try {
    await ElMessageBox.confirm(
      `从画布移除 ${tableLabel(id)}？${count ? `同时移除其 ${count} 条关联。` : ''}保存后生效，不会删除数据源中的表。`,
      '移除表',
      { type: 'warning', confirmButtonText: '移除', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  nodes.value = nodes.value.filter((node) => keyOf(node.id) !== id)
  edges.value = edges.value.filter(
    (edge) => ![edge.source, edge.target].some((end) => keyOf(end?.cell) === id)
  )
  dirty.value = true
  paint()
  notifyTables()
}
function fit() {
  fitView()
}
function fitView() {
  if (nodes.value.length) graph?.zoomToFit({ padding: 40, maxScale: 1 })
}
function arrange(markDirty = true) {
  capturePositions()
  const positions = layoutRelations(
    nodes.value.map((node) => {
      const visible = visibleFields(nodeFields(node), edges.value, keyOf(node.id), mode.value)
      return {
        id: keyOf(node.id),
        height: HEADER + Math.max(1, visible.length) * ROW,
        ports: visible.map((field) => field.id),
      }
    }),
    edges.value,
    WIDTH
  )
  for (const node of nodes.value) {
    node.position = positions[keyOf(node.id)]
    node.data = { ...node.data, relationLayoutVersion: 2 }
    const cell = graph?.getCellById(keyOf(node.id))
    if (cell?.isNode()) cell.setPosition(node.position)
  }
  // Manual bend points are user edits: automatic table layout must preserve them.
  if (markDirty) dirty.value = true
  paint()
}
const importInput = ref<HTMLInputElement>()
const transferring = ref(false)
async function exportFile() {
  if (blocked.value || transferring.value) return
  transferring.value = true
  try {
    await Promise.all(nodes.value.map((n) => ensureFields(keyOf(n.id))))
    capturePositions()
    const data = exportRelations(nodes.value, edges.value, tables.value, fields.value)
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
    )
    const link = document.createElement('a')
    link.href = url
    link.download = `sqlbot-relations-${props.id}.json`
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    ElMessage.success(dirty.value ? '已导出当前草稿，包含未保存修改' : '表关联已导出')
  } catch (e: any) {
    ElMessage.error(e.message || '导出失败')
  } finally {
    transferring.value = false
  }
}
async function importFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || blocked.value || transferring.value) return
  transferring.value = true
  const token = version
  try {
    if (file.size > 5 * 1024 * 1024) throw new Error('文件不能超过 5 MB')
    const data = JSON.parse(await file.text())
    await Promise.all(
      tables.value
        .filter((t) => data.tables?.some((n: any) => n.name === t.table_name))
        .map((t) => ensureFields(keyOf(t.id)))
    )
    const result = importRelations(data, tables.value, fields.value)
    await ElMessageBox.confirm(
      `已匹配 ${result.nodes.length} 张表、${result.edges.length} 条关联。将替换当前全部关联草稿（包括未保存修改），点击保存后才写入数据源。`,
      '预览导入',
      { confirmButtonText: '导入草稿', cancelButtonText: '取消' }
    )
    if (token !== version || disposed) return
    nodes.value = result.nodes.map((n: RelationCell) => ({
      ...newNode(n.id, n.position),
      data: { relationLayoutVersion: 2 },
    }))
    edges.value = result.edges.map((e: RelationCell) => ({
      ...e,
      id: `relation-${crypto.randomUUID()}`,
    }))
    dirty.value = true
    selected.value = ''
    notifyTables()
    paint()
    fitView()
    ElMessage.success('已导入草稿，请检查后保存')
  } catch (e: any) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error(e.message || '导入失败，原关联未修改')
  } finally {
    transferring.value = false
  }
}
async function save() {
  if (blocked.value) return
  capturePositions()
  saving.value = true
  try {
    await datasourceApi.relationSave(
      props.id,
      serializeRelations(nodes.value, edges.value, fields.value)
    )
    dirty.value = false
    ElMessage.success('表关联已保存')
    emits('saved')
  } catch {
    ElMessage.error('保存失败，当前修改已保留，请重试')
  } finally {
    saving.value = false
  }
}
watch(mode, () => {
  arrange(false)
  fitView()
})
watch(() => props.id, load)
onMounted(() => {
  showList.value = (canvas.value?.closest('.relation-workspace')?.clientWidth || 0) >= 700
  initGraph()
  load()
})
onBeforeUnmount(() => {
  disposed = true
  version++
  graph?.dispose()
  graph = undefined
})
</script>

<template>
  <section class="relation-workspace" v-loading="loading">
    <div class="relation-toolbar">
      <el-select v-model="mode" aria-label="显示字段" class="field-filter" :disabled="blocked">
        <el-option label="业务备注字段（含已关联）" value="noted" /><el-option
          label="全部字段"
          value="all"
        /><el-option label="仅已关联字段" value="related" />
      </el-select>
      <el-button type="primary" plain :disabled="blocked" @click="openEditor()">新增关联</el-button>
      <el-button :disabled="blocked || !nodes.length" @click="arrange()">自动排列</el-button>
      <el-button
        :disabled="blocked || !nodes.length"
        title="缩放显示全图，保留当前表的位置"
        @click="fit"
        >适应画布</el-button
      >
      <el-button class="zoom-button" aria-label="缩小" @click="graph?.zoom(-0.1)">−</el-button
      ><el-button class="zoom-button" aria-label="放大" @click="graph?.zoom(0.1)">＋</el-button>
      <el-button @click="showList = !showList">关系列表 {{ edges.length }}</el-button>
      <input
        ref="importInput"
        type="file"
        accept=".json,application/json"
        style="display: none"
        @change="importFile"
      />
      <el-button :disabled="blocked || transferring" @click="exportFile">导出关联</el-button>
      <el-button :disabled="blocked || transferring" @click="importInput?.click()"
        >导入关联</el-button
      >
      <span class="save-state">{{ dirty ? '有未保存的修改' : '修改后请保存' }}</span>
      <el-button type="primary" :disabled="blocked" :loading="saving" @click="save">保存</el-button>
    </div>
    <p class="relation-hint">
      仅按自定义业务备注筛选；已关联的无备注字段保留显示。可拖动绿色圆点连线，或使用“新增关联”选择字段。Ctrl
      / ⌘ + 滚轮缩放。
      选中连线后可拖动线段或折点，双击折点移除；“拉直”清除折点。手动路径保存后保留。
    </p>
    <div v-if="loadError" class="load-error">
      表关联或最新字段加载失败，暂不能编辑或保存。<el-button link type="primary" @click="load"
        >重新加载</el-button
      >
    </div>
    <div class="relation-body">
      <div class="canvas-wrap">
        <div ref="canvas" class="relation-canvas"></div>
        <div v-if="!nodes.length && !loading && !loadError" class="canvas-empty">
          从左侧拖入表，或点击“新增关联”直接选择两张表
        </div>
        <div v-if="selectedRelation" class="selected-relation">
          <span>{{ selectedRelation.left }} = {{ selectedRelation.right }}</span>
          <el-button link :disabled="blocked" @click="setLineStyle('orthogonal')"
            >直角重置</el-button
          >
          <el-button link :disabled="blocked" @click="setLineStyle('straight')">拉直</el-button>
          <el-button link type="primary" :disabled="blocked" @click="openEditor(selected)"
            >编辑</el-button
          >
          <el-button link type="danger" :disabled="blocked" @click="removeRelation(selected)"
            >删除关联</el-button
          >
        </div>
        <div
          v-show="dragging"
          class="drag-mask"
          @dragover.prevent.stop
          @drop.prevent.stop="drop"
        ></div>
      </div>
      <aside v-if="showList" class="relation-list">
        <div class="list-title">
          已配置关联 <b>{{ edges.length }}</b>
        </div>
        <el-input
          v-model="search"
          clearable
          placeholder="搜索表名或字段名"
          aria-label="搜索表关联"
        />
        <div ref="relationItems" class="relation-items">
          <div
            v-for="row in filteredRelations"
            :key="row.id"
            class="relation-item"
            :class="{ selected: selected === row.id }"
          >
            <button class="relation-label" @click="selectRelation(row.id, true)">
              {{ row.left }}<span>=</span>{{ row.right }}
            </button>
            <small v-if="row.invalid" class="invalid">表或字段已移除，请编辑或删除此关联</small>
            <div class="relation-actions">
              <el-button link type="primary" @click="selectRelation(row.id, true)">定位</el-button>
              <el-button link type="primary" :disabled="blocked" @click="openEditor(row.id)"
                >编辑</el-button
              >
              <el-popconfirm
                title="删除这条关联？保存后生效。"
                confirm-button-text="删除"
                cancel-button-text="取消"
                @confirm="removeRelation(row.id)"
              >
                <template #reference
                  ><el-button link type="danger" :disabled="blocked">删除</el-button></template
                >
              </el-popconfirm>
            </div>
          </div>
          <p v-if="!filteredRelations.length" class="list-empty">
            {{ edges.length ? '没有匹配的关联' : '暂无关联' }}
          </p>
        </div>
      </aside>
    </div>
    <el-dialog
      v-model="dialog"
      :title="editingId ? '编辑表关联' : '新增表关联'"
      width="660px"
      append-to-body
      :close-on-click-modal="false"
    >
      <p class="dialog-hint">
        选择两张表的对应字段，建立等值关联。字段可按名称或业务备注搜索；这里可选择全部字段。
      </p>
      <el-form label-position="top">
        <div class="endpoint-form" v-for="side in ['source', 'target'] as const" :key="side">
          <el-form-item :label="side === 'source' ? '来源表' : '目标表'">
            <el-select
              v-model="form[`${side}Table`]"
              filterable
              :fit-input-width="true"
              placeholder="搜索并选择表"
              :disabled="formBusy"
              @change="changeTable(side)"
            >
              <el-option
                v-for="table in tables"
                :key="keyOf(table.id)"
                :value="keyOf(table.id)"
                :label="table.table_name"
              />
            </el-select>
          </el-form-item>
          <el-form-item :label="side === 'source' ? '来源字段' : '目标字段'">
            <el-select
              v-model="form[`${side}Field`]"
              filterable
              :fit-input-width="true"
              popper-class="relation-field-options"
              :filter-method="(query: string) => (fieldSearch[side] = query)"
              @visible-change="fieldSearch[side] = ''"
              :disabled="!form[`${side}Table`] || formBusy"
              :loading="formBusy"
              placeholder="搜索字段名或业务备注"
            >
              <el-option
                v-for="field in fieldOptions(form[`${side}Table`], fieldSearch[side])"
                :key="field.id"
                :value="field.id"
                :label="field.field_name"
                :title="fieldLabel(field)"
              >
                <div class="field-option-name">{{ field.field_name }}</div>
                <div class="field-option-note">
                  {{ field.custom_comment?.trim() || '暂无业务备注' }}
                </div>
              </el-option>
            </el-select>
            <p v-if="form[`${side}Field`]" class="field-note-preview">
              {{
                fields[form[`${side}Table`]]
                  ?.find((field) => field.id === form[`${side}Field`])
                  ?.custom_comment?.trim() || '暂无业务备注'
              }}
            </p>
          </el-form-item>
        </div>
      </el-form>
      <template #footer
        ><el-button @click="dialog = false">取消</el-button
        ><el-button
          type="primary"
          :disabled="!formReady || formBusy || blocked"
          @click="applyRelation"
          >{{ editingId ? '应用修改' : '添加关联' }}</el-button
        ></template
      >
    </el-dialog>
    <Teleport to="body"
      ><div
        v-if="tooltip"
        class="relation-tooltip"
        :style="{ left: tooltip.x + 'px', top: tooltip.y + 'px' }"
      >
        {{ tooltip.text }}
      </div></Teleport
    >
  </section>
</template>

<style lang="less" scoped>
.relation-workspace {
  container-type: inline-size;
  height: 100%;
  width: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
}
.relation-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 12px;
  border-bottom: 1px solid #e4e8eb;
  .ed-button + .ed-button {
    margin-left: 0;
  }
}
.field-filter {
  width: 230px;
}
.save-state {
  font-size: 12px;
  color: #77817c;
  margin-left: auto;
}
.relation-hint {
  margin: 0;
  padding: 8px 12px;
  font-size: 12px;
  color: #738078;
  line-height: 1.6;
}
.relation-body {
  position: relative;
  display: flex;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.canvas-wrap {
  flex: 1;
  min-width: 0;
  position: relative;
  overflow: hidden;
  background: #f6f8fa;
}
.relation-canvas {
  width: 100%;
  height: 100%;
}
.canvas-empty {
  position: absolute;
  inset: 0;
  display: flex;
  justify-content: center;
  align-items: center;
  padding: 32px;
  text-align: center;
  color: #7a857f;
  pointer-events: none;
}
.drag-mask {
  position: absolute;
  inset: 0;
  z-index: 10;
  background: #19a8870b;
  border: 2px dashed #19a887;
}
.selected-relation {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  span {
    flex: 1 1 100%;
    min-width: 0;
  }
  .ed-button { min-width: 0; margin-left: 0; padding: 0; }
  position: absolute;
  left: 12px;
  right: 12px;
  bottom: 12px;
  background: #fffffff2;
  border: 1px solid #c6e7dc;
  padding: 10px;
  border-radius: 6px;
  overflow-wrap: anywhere;
  font-size: 12px;
}
.relation-list {
  width: 300px;
  flex-shrink: 0;
  border-left: 1px solid #e4e8eb;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.list-title {
  font-size: 14px;
  font-weight: 600;
  display: flex;
  justify-content: space-between;
}
.relation-items {
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}
.relation-item {
  padding: 10px;
  margin-bottom: 10px;
  border: 1px solid #e4e8eb;
  border-radius: 6px;
  &.selected {
    border-color: #19a887;
    background: #f1faf6;
  }
}
.relation-label {
  display: block;
  background: none;
  border: none;
  text-align: left;
  width: 100%;
  overflow-wrap: anywhere;
  font-size: 12px;
  line-height: 1.6;
  color: #34463c;
  cursor: pointer;
  span {
    display: block;
    color: #19a887;
  }
}
.relation-actions {
  display: flex;
  gap: 12px;
  margin-top: 8px;
  .ed-button {
    min-width: 0;
    margin-left: 0;
    padding: 0;
  }
}
.zoom-button {
  min-width: 32px;
  width: 32px;
  padding: 0;
}
@container (max-width: 700px) {
  .relation-list {
    position: absolute;
    right: 0;
    top: 0;
    bottom: 0;
    width: 260px;
    max-width: 85%;
    background: white;
    z-index: 2;
    box-shadow: -3px 0 12px #263a3020;
  }
}
.invalid {
  color: #bf592f;
  display: block;
  margin-top: 8px;
}
.list-empty {
  color: #87918b;
  text-align: center;
}
.load-error {
  padding: 12px;
  color: #bf592f;
  background: #fff5eb;
}
.endpoint-form {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 16px;
  .ed-select {
    width: 100%;
  }
}
.field-note-preview {
  margin: 8px 0 0;
  max-height: 90px;
  overflow: auto;
  overflow-wrap: anywhere;
  color: #738078;
  font-size: 12px;
  line-height: 1.6;
}
.dialog-hint {
  margin: 0 0 20px;
  color: #738078;
  font-size: 13px;
}
.relation-tooltip {
  position: fixed;
  z-index: 4000;
  pointer-events: none;
  background: #283c33;
  color: #fff;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-width: 370px;
  max-height: 200px;
  overflow: hidden;
  padding: 10px 12px;
  border-radius: 6px;
}
@media (max-width: 1200px) {
  .relation-list {
    width: 240px;
  }
}
</style>

<style lang="less">
.relation-field-options {
  max-width: calc(100vw - 32px);
  .ed-select-dropdown__item {
    height: auto;
    padding: 9px 12px;
    line-height: 20px;
    border-bottom: 1px solid #f0f3f2;
  }
  .field-option-name,
  .field-option-note {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .field-option-name {
    font-weight: 500;
    color: #25342e;
  }
  .field-option-note {
    font-size: 12px;
    color: #7a857f;
    font-weight: 400;
  }
}
</style>
