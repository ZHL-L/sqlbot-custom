const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const req = require('node:module').createRequire(path.resolve(__dirname, '../frontend/package.json'))
const ts = req('typescript')
const source = fs.readFileSync(path.resolve(__dirname, '../frontend/src/views/chat/component/charts/utils.ts'), 'utf8')
const mod = { exports: {} }
new Function('exports', ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText)(mod.exports)
const { checkIsPercent, processMultiQuotaData, hasMixedUnits, formatPercent } = mod.exports
const axes = [{ value: 'count', name: '数量' }, { value: 'ratio', name: '占比' }]
const data = [{ org: 'A', count: 10, ratio: '27.780000000000%' }, { org: 'B', count: 4, ratio: '11.110000000000%' }]
test('folded metrics normalize percent rows even when the first row is a count', () => {
  const folded = processMultiQuotaData([{value:'org'}], axes, ['count','ratio'], '指标', data)
  const result = checkIsPercent(folded.y, folded.data)
  assert.deepEqual(result.data.map(r=>r.sqlbot_auto_quota), [10,27.78,4,11.11])
  assert.deepEqual(result.data.map(r=>r.sqlbot_value_percent), [false,true,false,true])
  assert.equal(result.isPercent, false)
  assert.equal(data[0].ratio, '27.780000000000%')
})
test('mixed units are separated, same-unit metrics stay together', () => {
  assert.equal(hasMixedUnits(axes, data), true)
  assert.equal(hasMixedUnits(axes, [{count:10,ratio:20}]), false)
  assert.equal(hasMixedUnits(axes, [{count:'10%',ratio:'20%'}]), false)
  assert.equal(checkIsPercent([axes[1]],data).isPercent,true)
})
test('percent formatting is bounded and numeric strings are valid plotting values', () => {
  assert.equal(formatPercent('27.780000000000%'), '27.78%')
  assert.equal(formatPercent('0%'), '0%')
  assert.deepEqual(checkIsPercent([axes[0]],[{count:'4.5'},{count:null},{count:'bad'}]).data.map(r=>r.count), [4.5,null,null])
})
