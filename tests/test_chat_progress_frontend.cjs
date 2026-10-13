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
    if (name === 'vue') return { ...vue, onMounted() {}, onBeforeUnmount() {} }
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
  return { state, events, record, aborted: () => aborted,
    send: data => stream.enqueue(new TextEncoder().encode(`data:${JSON.stringify(data)}\n\n`)),
    close: () => stream.close() }
}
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
