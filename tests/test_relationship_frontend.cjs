// node --test tests/test_relationship_frontend.cjs
// Test the actual model and Vue setup; no datasource writes or live model calls.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { createRequire } = require('node:module')
const req = createRequire(path.resolve(__dirname, '../frontend/package.json'))
const ts = req('typescript'), vue = req('vue')
const { parse, compileScript } = req('@vue/compiler-sfc')
const root = path.resolve(__dirname, '../frontend/src/views/ds')
function compile(source, requireFn = req) {
  const code = ts.transpileModule(source, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS,
  } }).outputText
  const mod = { exports: {} }
  new Function('require', 'module', 'exports', code)(requireFn, mod, mod.exports)
  return mod.exports
}
const model = compile(fs.readFileSync(path.join(root, 'relationship-model.ts'), 'utf8'))
const A = '9007199254740992', B = '9007199254740993'
const edge = { id: 'e1', shape: 'edge', source: { cell: A, port: 'a' }, target: { cell: B, port: 'b' }, vertices: [{ x: 25, y: 70 }] }
const document = [
  { id: A, shape: 'er-rect', position: { x: 10, y: 20 }, ports: [{ id: 'a', attrs: { portNameLabel: { text: 'OLD_FIELD' } } }] },
  { id: B, shape: 'er-rect', position: { x: 400, y: 20 }, ports: { items: [{ id: 'b' }] } }, edge,
]
const latest = {
  [A]: [{ id: 'a', field_name: 'FID', custom_comment: '' },
    { id: 'note', field_name: 'AMOUNT', custom_comment: '业绩金额', checked: false },
    { id: 'hidden', field_name: 'UNUSED', custom_comment: '  ', comment: '原始备注' }],
  [B]: [{ id: 'b', field_name: 'ORDER_ID', custom_comment: '订单关联字段' }],
}
test('business-note filter retains endpoints, ignores original-only/whitespace notes and never alters enabled flags', () => {
  const before = structuredClone(latest)
  assert.deepEqual(model.visibleFields(latest[A], [edge], A, 'noted').map(f => f.id), ['a', 'note'])
  assert.deepEqual(model.visibleFields(latest[A], [edge], A, 'related').map(f => f.id), ['a'])
  assert.equal(model.visibleFields(latest[A], [edge], A, 'all').length, 3)
  assert.deepEqual(latest, before)
})
test('saving filtered documents preserves every edge, hidden fields, positions and 64-bit IDs; refreshes names', () => {
  for (const mode of ['noted', 'related', 'all']) {
    model.visibleFields(latest[A], [edge], A, mode)
    const saved = model.serializeRelations(document.slice(0, 2), [edge], latest)
    assert.deepEqual(saved[2], edge)
    assert.equal(saved[0].ports.length, 3)
    assert.equal(saved[0].ports[0].attrs.portNameLabel.text, 'FID')
    assert.deepEqual(saved[0].position, { x: 10, y: 20 })
    assert.notEqual(saved[0].id, saved[1].id)
  }
})
test('removed endpoint remains visible and survives save for explicit repair', () => {
  const complete = model.completeFields(document[0], [], [edge])
  assert.equal(complete[0].missing, true)
  assert.equal(complete[0].field_name, 'OLD_FIELD')
  assert.equal(model.visibleFields(complete, [edge], A, 'noted').length, 1)
  assert.equal(model.serializeRelations([document[0]], [edge], {})[0].ports[0].id, 'a')
})
test('equality deduplication handles reversed endpoints without rounding large IDs', () => {
  assert.equal(model.relationKey(edge), model.relationKey({ source: edge.target, target: edge.source }))
  assert.notEqual(model.relationKey(edge), model.relationKey({ source: { cell: B, port: 'a' }, target: edge.target }))
})

const { descriptor } = parse(fs.readFileSync(path.join(root, 'TableRelationship.vue'), 'utf8'))
const component = compileScript(descriptor, { id: 'relation-test' }).content
function fixture({ failFields = false, failSave = false, empty = false } = {}) {
  const saves = [], messages = [], events = [], mounts = [], unmounts = [], graphs = []
  class Cell {
    constructor(data, node) { this.data = JSON.parse(JSON.stringify(data)); this.id = String(data.id); this.node = node }
    isNode() { return this.node }
    isEdge() { return !this.node }
    attr() {} setZIndex() {} portProp() {}
    getPorts() { return this.data.ports?.items || [] }
    getVertices() { return this.data.vertices || [] }
    position() { return this.data.position }
    setPosition(value) { this.data.position = value }
    toJSON() { return this.data }
    addTools() {} removeTools() {}
  }
  class Graph {
    static registerNode() {}
    constructor(options) { this.options = options; this.cells = []; this.handlers = {}; graphs.push(this) }
    on(name, fn) { this.handlers[name] = fn }
    clearCells() { this.cells = [] }
    createNode(data) { return new Cell(data, true) }
    createEdge(data) { return new Cell(data, false) }
    resetCells(cells) { this.cells = cells }
    getCellById(id) { return this.cells.find(cell => cell.id === id) }
    zoomToFit() {} centerCell() {} dispose() { this.disposed = true }
  }
  const api = {
    relationGet: async () => structuredClone(empty ? [] : document),
    tableList: async () => [{ id: A, table_name: 'Orders' }, { id: B, table_name: 'Splits' }],
    fieldList: async (_ds, id) => { if (failFields) throw new Error('offline'); return structuredClone(latest[id]) },
    relationSave: async (id, cells) => { if (failSave) throw new Error('offline'); saves.push({ id, cells: JSON.parse(JSON.stringify(cells)) }) },
  }
  const module = compile(component, name => {
    if (name === 'vue') return { ...vue, onMounted: cb => mounts.push(cb), onBeforeUnmount: cb => unmounts.push(cb) }
    if (name === '@/api/datasource') return { datasourceApi: api }
    if (name === './relationship-model') return model
    if (name === '@antv/x6') return { Graph, Shape: { Edge: Cell } }
    if (name === 'element-plus-secondary') return { ElMessage: {
      error: m => messages.push(m), warning: m => messages.push(m), success: m => messages.push(m),
    }, ElMessageBox: { confirm: async () => {} } }
    return req(name)
  })
  const state = module.default.setup(vue.reactive({ id: '1', dragging: false }), { expose() {}, emit: (...args) => events.push(args) })
  state.initGraph()
  return { state, saves, messages, events, graphs, unmounts }
}
test('editor loads current metadata, paints filtered fields, and saves the complete document in every mode', async () => {
  const f = fixture(); await f.state.load()
  assert.equal(f.state.loadError.value, false)
  assert.equal(f.graphs[0].getCellById(A).data.ports.items.length, 2)
  assert.equal(f.state.nodeFields(f.state.nodes.value[0])[0].field_name, 'FID')
  for (const mode of ['noted', 'related', 'all']) {
    f.state.mode.value = mode; await vue.nextTick(); await f.state.save()
    const saved = f.saves.at(-1).cells
    assert.deepEqual(saved.filter(c => c.shape === 'edge'), [edge])
    assert.equal(saved.find(c => c.id === A).ports.length, 3)
  }
  f.unmounts.forEach(fn => fn())
  assert.equal(f.graphs[0].disposed, true)
})
test('form can add unnoted fields, rejects reverse duplicates, edits and deletes without losing other relations', async () => {
  const f = fixture(); await f.state.load()
  Object.assign(f.state.form, { sourceTable: B, sourceField: 'b', targetTable: A, targetField: 'a' })
  f.state.applyRelation()
  assert.equal(f.state.edges.value.length, 1)
  assert.match(f.messages.at(-1), /已有关联/)
  Object.assign(f.state.form, { sourceTable: A, sourceField: 'hidden', targetTable: B, targetField: 'b' })
  f.state.applyRelation()
  assert.equal(f.state.edges.value.length, 2)
  assert.equal(f.graphs[0].getCellById(A).data.ports.items.length, 3)
  const newId = f.state.edges.value[1].id
  f.state.openEditor(newId); f.state.form.sourceField = 'note'; f.state.applyRelation()
  assert.equal(f.state.edges.value[1].source.port, 'note')
  f.state.removeRelation(newId); await f.state.save()
  assert.deepEqual(f.saves[0].cells.filter(c => c.shape === 'edge'), [edge])
})
test('field load failure blocks saving, preventing overwrite with partial metadata', async () => {
  const f = fixture({ failFields: true }); await f.state.load(); await f.state.save()
  assert.equal(f.state.loadError.value, true)
  assert.equal(f.saves.length, 0)
})
test('save failure keeps edits and does not emit success', async () => {
  const f = fixture({ failSave: true }); await f.state.load(); f.state.removeRelation('e1'); await f.state.save()
  assert.equal(f.state.dirty.value, true)
  assert.equal(f.events.some(e => e[0] === 'saved'), false)
})
test('empty canvas form adds both tables and saves endpoints; graph validation uses the same duplicate rule', async () => {
  const f = fixture({ empty: true }); await f.state.load()
  f.state.form.sourceTable = A; await f.state.changeTable('source'); f.state.form.sourceField = 'a'
  f.state.form.targetTable = B; await f.state.changeTable('target'); f.state.form.targetField = 'b'
  f.state.applyRelation(); await f.state.save()
  assert.equal(f.saves[0].cells.length, 3)
  assert.deepEqual(f.saves[0].cells[2].source, edge.source)
  const reverse = { ...edge, id: 'duplicate', source: edge.target, target: edge.source }
  assert.equal(f.graphs[0].options.connecting.validateEdge({ edge: { id: reverse.id, toJSON: () => reverse } }), false)
})
test('automatic layout changes the real node position API and persists new positions', async () => {
  const f = fixture(); await f.state.load(); f.state.arrange(); await f.state.save()
  const first = f.graphs[0].getCellById(A).position(), second = f.graphs[0].getCellById(B).position()
  assert.equal(Math.abs(first.x - second.x), 480)
  assert.deepEqual(f.saves[0].cells[0].position, first)
  assert.equal(f.saves[0].cells[0].data.relationLayoutVersion, 2)
})

function noOverlap(tables, positions) {
  for (let i = 0; i < tables.length; i++) for (let j = i + 1; j < tables.length; j++) {
    const a = positions[tables[i].id], b = positions[tables[j].id]
    assert.ok(a.x + 300 <= b.x || b.x + 300 <= a.x || a.y + tables[i].height <= b.y || b.y + tables[j].height <= a.y,
      `overlap: ${tables[i].id} / ${tables[j].id}`)
  }
}
test('hub layout balances branches on both sides, respects field heights and preserves topology', () => {
  const tables = [{ id: 'hub', height: 624, ports: ['h'] }, ...Array.from({ length: 8 }, (_, i) => ({ id: `leaf${i}`, height: 96 + i * 48, ports: ['p'] }))]
  const relations = tables.slice(1).map((t, i) => ({ id: `r${i}`, source: { cell: 'hub', port: 'h' }, target: { cell: t.id, port: 'p' } }))
  const before = JSON.stringify(relations), positions = model.layoutRelations(tables, relations)
  noOverlap(tables, positions)
  assert.ok(tables.some(t => positions[t.id].x < positions.hub.x))
  assert.ok(tables.some(t => positions[t.id].x > positions.hub.x))
  assert.equal(new Set(Object.values(positions).map(p => p.x)).size, 3)
  assert.equal(JSON.stringify(relations), before)
  assert.deepEqual(model.layoutRelations([...tables].reverse(), [...relations].reverse()), positions)
})
test('cycles, parallel edges, orphaned references and disconnected tables have stable non-overlapping layouts', () => {
  const tables = ['a', 'b', 'c', 'isolated', 'd', 'e'].map((id, i) => ({ id, height: i * 120 + 96, ports: ['p'] }))
  const relations = [['a','b'], ['b','c'], ['c','a'], ['a','b'], ['d','e'], ['e','missing']].map(([a,b]) => ({ source: { cell: a, port: 'p' }, target: { cell: b, port: 'p' } }))
  const positions = model.layoutRelations(tables, relations)
  assert.equal(Object.keys(positions).length, 6)
  noOverlap(tables, positions)
  const tall = tables.map(t => ({ ...t, height: t.height * 5 }))
  noOverlap(tall, model.layoutRelations(tall, relations))
})
test('edge terminals face each other and use orthogonal routing and preserve vertices without labels', async () => {
  const f = fixture(); await f.state.load(); f.state.fit()
  const rendered = f.graphs[0].getCellById('e1').data
  assert.equal(rendered.router.name, 'normal')
  assert.equal(rendered.connector.name, 'rounded')
  assert.deepEqual(rendered.labels, [])
  assert.deepEqual(rendered.vertices, edge.vertices)
  assert.notEqual(rendered.source.magnet, rendered.target.magnet)
  assert.equal(rendered.source.port, 'a')
  assert.equal(rendered.target.port, 'b')
  assert.deepEqual(model.edgeSides(edge, { [A]: { x: 0, y: 0 }, [B]: { x: 480, y: 0 } }), { source: 'right', target: 'left' })
})

test('selecting an edge reveals its filtered list entry and deletion clears selection', async () => {
  const f = fixture(); await f.state.load()
  f.state.search.value = 'no-match'; f.state.showList.value = false
  let scrolled = false
  f.state.relationItems.value = { querySelector: () => ({ scrollIntoView: () => { scrolled = true } }) }
  f.state.selectRelation('e1'); await vue.nextTick()
  assert.equal(f.state.showList.value, true)
  assert.equal(f.state.search.value, '')
  assert.equal(f.state.filteredRelations.value[0].id, 'e1')
  assert.equal(scrolled, true)
  f.state.removeRelation('e1')
  assert.equal(f.state.selected.value, '')
  assert.equal(f.state.edges.value.length, 0)
})

test('fit preserves manually arranged positions and does not mark the document dirty', async () => {
  const f = fixture(); await f.state.load()
  f.graphs[0].getCellById(A).setPosition({ x: 123, y: 456 })
  f.state.fit()
  assert.deepEqual(f.graphs[0].getCellById(A).position(), { x: 123, y: 456 })
  assert.equal(f.state.dirty.value, false)
  assert.deepEqual(f.state.fieldOptions(A, '业绩').map(field => field.id), ['note'])
})

test('selection is incremental; manual bend points survive layout, filters, saving and style reset', async () => {
  const f = fixture(); await f.state.load()
  const rendered = f.graphs[0].getCellById('e1')
  f.state.selectRelation('e1')
  assert.equal(f.graphs[0].getCellById('e1'), rendered)
  rendered.data.vertices = [{ x: 400, y: 200 }, { x: 400, y: 300 }]
  f.graphs[0].handlers['edge:change:vertices']({ edge: rendered })
  f.state.arrange(); f.state.mode.value = 'all'; await vue.nextTick()
  await f.state.save()
  assert.deepEqual(f.saves[0].cells.find(c => c.id === 'e1').vertices, rendered.data.vertices)
  f.state.setLineStyle('straight'); await f.state.save()
  const saved = f.saves[1].cells.find(c => c.id === 'e1')
  assert.deepEqual(saved.vertices, [])
  assert.equal(saved.data.lineStyle, 'straight')
  assert.equal(f.graphs[0].getCellById('e1').data.router.name, 'normal')
})

test('layout aligns connected field rows even when their indices differ', () => {
  const positions = model.layoutRelations([
    { id: 'a', height: 192, ports: ['x', 'y', 'z'] },
    { id: 'b', height: 96, ports: ['p'] },
  ], [{ source: { cell: 'a', port: 'z' }, target: { cell: 'b', port: 'p' } }])
  assert.equal(positions.a.y + 2 * 48, positions.b.y)
})

test('automatic right-angle paths use explicit editable bends and respect manually removed bends', () => {
  const a = { x: 300, y: 72 }, b = { x: 480, y: 120 }
  assert.deepEqual(model.relationVertices({}, a, b), [{ x: 390, y: 72 }, { x: 390, y: 120 }])
  assert.deepEqual(model.relationVertices({ data: { lineStyle: 'straight' } }, a, b), [])
  assert.deepEqual(model.relationVertices({ data: { manualPath: true }, vertices: [] }, a, b), [])
  const vertices = [{ x: 400, y: 72 }, { x: 400, y: 160 }, { x: 460, y: 160 }]
  assert.deepEqual(model.relationVertices({ vertices }, a, b), vertices)
})

test('portable relation backup remaps IDs, preserves hidden edges and coordinates', () => {
  const tables = [{id:A,table_name:'ORDERS'},{id:B,table_name:'DETAILS'}]
  const backup = model.exportRelations(document.slice(0,2), [edge], tables, latest)
  const restored = model.importRelations(backup, [{id:'new-a',table_name:'ORDERS'},{id:'new-b',table_name:'DETAILS'}], {
    'new-a':[{id:'new-f1',field_name:'FID'}], 'new-b':[{id:'new-f2',field_name:'ORDER_ID'}],
  })
  assert.deepEqual(restored.edges[0].source,{cell:'new-a',port:'new-f1'})
  assert.deepEqual(restored.nodes[0].position,{x:10,y:20})
  assert.equal(restored.edges.length,1)
  assert.deepEqual(restored.edges[0].vertices, edge.vertices)
  assert.throws(()=>model.importRelations(backup,tables,{[A]:[],[B]:latest[B]}),/字段缺失/)
  assert.throws(()=>model.importRelations({...backup,version:99},tables,latest),/版本/)
  assert.throws(()=>model.importRelations({...backup,relations:[...backup.relations,...backup.relations]},tables,latest),/重复关联/)
})
