// Run with Node: node --test tests/test_chat_progress_frontend.cjs
// Exercise the actual SFC setup and stream handler without a browser or live model.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { createRequire } = require('node:module')
const frontendRequire = createRequire(path.resolve(__dirname, '../frontend/package.json'))
const { parse, compileScript } = frontendRequire('@vue/compiler-sfc')
const ts = frontendRequire('typescript')
const vue = frontendRequire('vue')
const filename = path.resolve(__dirname, '../frontend/src/views/chat/answer/ChartAnswer.vue')
const { descriptor } = parse(fs.readFileSync(filename, 'utf8'), { filename })
const compiled = ts.transpileModule(compileScript(descriptor, { id: 'test' }).content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
}).outputText

function fixture({ failData = false, httpError = false } = {}) {
  const events = []
  const unmounts = []
  let stream, aborted = false
  const record = { id: 71, question: 'test' }
  const api = {
    ChatInfo: class { constructor() { this.records = [] } },
    chatApi: { get_chart_data: async () => {
      if (failData) throw new Error('data failed')
      return { data: [] }
    } },
    questionApi: { add: async (_param, controller) => {
      controller.signal.addEventListener('abort', () => {
        aborted = true
        try { stream.error(new Error('aborted')) } catch {}
      })
      return new Response(new ReadableStream({ start(value) { stream = value } }),
        { status: httpError ? 500 : 200 })
    } },
  }
  const mod = { exports: {} }
  const requireMock = (name) => {
    if (name === '@/api/chat.ts') return api
    if (name === 'vue') return { ...vue, onMounted() {}, onBeforeUnmount(fn) { unmounts.push(fn) } }
    if (name === 'vue-i18n') return { useI18n: () => ({ t: key => key }) }
    if (name.endsWith('.vue')) return {}
    return frontendRequire(name)
  }
  new Function('require', 'module', 'exports', compiled)(requireMock, mod, mod.exports)
  const props = vue.reactive({ currentChatId: 70, currentChat: { records: [record] },
    chatList: [], message: { index: 0, record }, loading: false })
  const state = mod.exports.default.setup(props, {
    expose() {}, emit: (...args) => events.push(args),
  })
  return { state, events, record, unmounts, aborted: () => aborted,
    send: data => stream.enqueue(new TextEncoder().encode(`data:${JSON.stringify(data)}\n\n`)),
    close: () => stream.close() }
}

// Render the real cache SFC using Vue's host-independent renderer. A pending
// actual ChartAnswer stream must survive route deactivation and end on disposal.
const cacheFile = path.resolve(__dirname, '../frontend/src/components/layout/SessionRouteCache.vue')
const cacheDescriptor = parse(fs.readFileSync(cacheFile, 'utf8'), { filename: cacheFile }).descriptor
const cacheCode = ts.transpileModule(compileScript(cacheDescriptor, { id: 'cache', inlineTemplate: true }).content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText
const cacheModule = { exports: {} }
new Function('require', 'module', 'exports', cacheCode)(frontendRequire, cacheModule, cacheModule.exports)
const RouteCache = cacheModule.exports.default
function cacheHarness(f) {
  const make = () => ({ children: [], parent: null })
  const renderer = vue.createRenderer({
    createElement: make, createText: make, createComment: make,
    setText() {}, setElementText() {}, patchProp() {},
    parentNode: n => n.parent, nextSibling: n => n.parent?.children[n.parent.children.indexOf(n) + 1] || null,
    insert(n, p, anchor) {
      if (n.parent) n.parent.children.splice(n.parent.children.indexOf(n), 1)
      n.parent = p
      const index = anchor ? p.children.indexOf(anchor) : -1
      if (index < 0) p.children.push(n); else p.children.splice(index, 0, n)
    },
    remove(n) { if (n.parent) n.parent.children.splice(n.parent.children.indexOf(n), 1); n.parent = null },
  })
  const route = vue.ref('chat'), scope = vue.ref('admin:workspace1')
  let mounts = 0
  const Chat = vue.defineComponent({ name: 'SQLBotChat', setup() {
    mounts++
    vue.onBeforeUnmount(() => f.unmounts.forEach(fn => fn()))
    return () => vue.h('span', f.state.progressStatus.value)
  } })
  const Other = vue.defineComponent({ setup: () => () => vue.h('div') })
  const Workspace = vue.defineComponent({ name: 'SQLBotWorkspace', setup: () => () =>
    vue.h(RouteCache, { scope: 'workspace', include: ['SQLBotChat'], view: route.value === 'chat' ? Chat : Other }) })
  const app = renderer.createApp({ setup: () => () => vue.h(RouteCache,
    { scope: scope.value, include: ['SQLBotWorkspace'], view: route.value === 'canvas' ? Other : Workspace }) })
  app.mount(make())
  return { route, scope, app, mounts: () => mounts }
}

test('navigating away keeps the query alive; returning reuses its completed result', async () => {
  const f = fixture(), h = cacheHarness(f), task = f.state.sendMessage()
  await tick(); h.route.value = 'datasource'; await vue.nextTick()
  assert.equal(f.aborted(), false)
  h.route.value = 'canvas'; await vue.nextTick()
  assert.equal(f.aborted(), false)
  f.send({ type: 'sql', content: 'SELECT 1' }); f.send({ type: 'finish' }); f.close()
  await task
  h.route.value = 'chat'; await vue.nextTick()
  assert.equal(h.mounts(), 1)
  assert.equal(f.state.progressStatus.value, 'complete')
  assert.equal(f.record.sql, 'SELECT 1')
  h.app.unmount()
})

test('changing identity while the chat is cached disposes and aborts the old query', async () => {
  const f = fixture(), h = cacheHarness(f), task = f.state.sendMessage()
  await tick(); h.route.value = 'settings'; await vue.nextTick()
  h.scope.value = 'other:workspace2'; await vue.nextTick(); await task
  assert.equal(f.aborted(), true)
  assert.equal(f.state.progressStatus.value, 'stopped')
  h.app.unmount()
})
const tick = () => new Promise(resolve => setImmediate(resolve))

test('stages advance; completion waits for stream EOF and results', async () => {
  const f = fixture(), task = f.state.sendMessage()
  await tick()
  for (const stage of ['prepare', 'sql', 'query', 'chart']) {
    f.send({ type: 'progress', stage }); await tick()
    assert.equal(f.state.progressStage.value, stage)
  }
  f.send({ type: 'sql-data' }); f.send({ type: 'finish' }); await tick()
  assert.equal(f.events.some(e => e[0] === 'finish'), false)
  f.close(); await task
  assert.equal(f.state.progressStatus.value, 'complete')
  assert.equal(f.events.filter(e => e[0] === 'finish').length, 1)
})

test('stop aborts the reader and never emits successful completion', async () => {
  const f = fixture(), task = f.state.sendMessage()
  await tick(); f.state.stop(); await task
  assert.equal(f.aborted(), true)
  assert.equal(f.state.progressStatus.value, 'stopped')
  assert.equal(f.events.some(e => e[0] === 'finish' || e[0] === 'error'), false)
})

for (const scenario of ['disconnect', 'server-error', 'http-error', 'data-error']) {
  test(`${scenario} ends in error rather than spinning or reporting success`, async () => {
    const f = fixture({ failData: scenario === 'data-error', httpError: scenario === 'http-error' })
    const task = f.state.sendMessage(); await tick()
    if (scenario === 'server-error') f.send({ type: 'error', content: 'query failed' })
    else if (scenario === 'data-error') {
      f.send({ type: 'sql-data' }); f.send({ type: 'finish' }); f.close()
    } else if (scenario === 'disconnect') f.close()
    await task
    assert.equal(f.state.progressStatus.value, 'error')
    assert.equal(f.events.some(e => e[0] === 'error'), true)
    assert.equal(f.events.some(e => e[0] === 'finish'), false)
    const expected = { disconnect: 'interrupted', 'server-error': 'query failed',
      'http-error': 'request_failed', 'data-error': 'result_failed' }
    assert.ok(f.record.error.includes(expected[scenario]), f.record.error)
  })
}
