<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus-secondary'
import { request } from '@/utils/request'

interface TestCase {
  id: string
  name: string
  question: string
  required_columns: string[]
  excluded_column: string
  excluded_values: string[]
  ignore_name_separators: boolean
  minimum_rows: number | null
  reference_sql: string
  key_columns: string[]
  tolerance: number
}
interface Report {
  id: string
  created_at: string
  status: string
  seconds: number
  query_seconds?: number
  row_count?: number
  error?: string
  warning?: string
  sql?: string
  fields?: string[]
  sample?: Record<string, unknown>[]
  schema_fingerprint?: string
  config: TestCase
  checks: { name: string; passed: boolean; detail: string; missing_keys?: string[][];
    extra_keys?: string[][]; differences?: { key: string[]; column: string; actual: unknown; expected: unknown }[] }[]
}
const route = useRoute()
const sources = ref<{ id: string; name: string }[]>([])
const sourceId = ref('')
const cases = ref<TestCase[]>([])
const latest = ref<Record<string, Report>>({})
const loading = ref(false)
const error = ref('')
const running = ref('')
const batch = ref(false)
const stopBatch = ref(false)
const editor = ref(false)
const saving = ref(false)
const editId = ref('')
const reports = ref<Report[]>([])
const report = ref<Report>()
const detail = ref(false)
const historyLoading = ref(false)
const requiredText = ref('')
const excludedText = ref('')
const keyText = ref('')
const fresh = (): TestCase => ({ id: '', name: '', question: '', required_columns: [], excluded_column: '',
  excluded_values: [], ignore_name_separators: false, minimum_rows: null, reference_sql: '', key_columns: [], tolerance: 0.01 })
const form = ref(fresh())
const busy = computed(() => !!running.value || batch.value)
const lines = (value: string) => [...new Set(value.split(/[\n,，]/).map(v => v.trim()).filter(Boolean))]
const labels: Record<string, string> = { passed: '通过', failed: '未通过', error: '执行错误', inconclusive: '待确认' }
const tagType = (status?: string) => status === 'passed' ? 'success' : status === 'failed' || status === 'error' ? 'danger' : 'warning'
const date = (value: string) => new Date(value).toLocaleString()
const previous = computed(() => {
  const index = reports.value.findIndex(r => r.id === report.value?.id)
  return index >= 0 ? reports.value[index + 1] : undefined
})
const message = (e: unknown) => e instanceof Error ? e.message : '操作失败，请查看错误提示后重试'

async function loadCases() {
  loading.value = true
  error.value = ''
  latest.value = {}
  try {
    cases.value = await request.get(`/business-qa/sources/${sourceId.value}/cases`) as TestCase[]
  } catch (e) { cases.value = []; error.value = message(e) }
  finally { loading.value = false }
}
function edit(item?: TestCase) {
  form.value = fresh()
  if (item) {
    for (const key of Object.keys(form.value) as (keyof TestCase)[]) {
      if (item[key] !== undefined) (form.value as any)[key] = JSON.parse(JSON.stringify(item[key]))
    }
  }
  editId.value = item?.id || ''
  requiredText.value = form.value.required_columns.join('\n')
  excludedText.value = form.value.excluded_values.join('\n')
  keyText.value = form.value.key_columns.join('\n')
  editor.value = true
}
async function save() {
  const { id: _id, ...body } = form.value
  body.required_columns = lines(requiredText.value)
  body.excluded_values = lines(excludedText.value)
  body.key_columns = lines(keyText.value)
  if (!body.name.trim() || !body.question.trim()) { ElMessage.warning('请填写案例名称和标准问题'); return }
  if (body.reference_sql.trim() && !body.key_columns.length) { ElMessage.warning('请填写唯一行标识列'); return }
  if (!body.required_columns.length && !body.excluded_values.length && body.minimum_rows === null && !body.reference_sql.trim()) {
    ElMessage.warning('请至少配置一项检查'); return
  }
  saving.value = true
  try {
    if (editId.value) await request.put(`/business-qa/cases/${editId.value}`, body)
    else await request.post(`/business-qa/sources/${sourceId.value}/cases`, body)
    editor.value = false
    ElMessage.success('测试案例已保存')
    await loadCases()
  } finally { saving.value = false }
}
async function remove(item: TestCase) {
  try { await ElMessageBox.confirm(`删除“${item.name}”及其测试记录？`, '删除测试案例', { type: 'warning' }) }
  catch { return }
  await request.delete(`/business-qa/cases/${item.id}`)
  await loadCases()
}
async function showHistory(item: TestCase) {
  detail.value = true
  historyLoading.value = true
  report.value = undefined
  reports.value = []
  try {
    reports.value = await request.get(`/business-qa/cases/${item.id}/runs`) as Report[]
    report.value = reports.value[0]
    if (report.value) latest.value[item.id] = report.value
  } finally { historyLoading.value = false }
}
async function run(item: TestCase, open = true) {
  running.value = item.id
  error.value = ''
  try {
    latest.value[item.id] = await request.post(`/business-qa/cases/${item.id}/run`, {}, { timeout: 600000 }) as Report
    if (open) await showHistory(item)
  } catch (e) {
    error.value = `${item.name}：${message(e)}。请求中断时可稍后打开测试记录确认结果。`
    stopBatch.value = true
  } finally { running.value = '' }
}
async function runAll() {
  batch.value = true
  stopBatch.value = false
  try {
    for (const item of cases.value) {
      if (stopBatch.value) break
      await run(item, false)
    }
  } finally { batch.value = false }
}
onBeforeUnmount(() => { stopBatch.value = true })
onMounted(async () => {
  try {
    sources.value = await request.get('/business-metadata') as typeof sources.value
    const selected = String(route.query.datasource || '')
    sourceId.value = sources.value.some(s => s.id === selected) ? selected : sources.value[0]?.id || ''
    if (sourceId.value) await loadCases()
  } catch (e) { error.value = message(e) }
})
</script>

<template>
  <div class="qa-page">
    <header>
      <div><h2>问数测试</h2><p>改完业务备注，用固定问题检查结果是否仍符合预期。</p></div>
      <el-button @click="$router.push('/system/business-metadata')">返回业务口径</el-button>
    </header>
    <el-alert title="仅 admin 可用。每次按最新配置新建测试对话，运行到 SQL 查询结果，不生成图表。测试会调用模型；通过仅代表已配置的检查项通过，不代表所有业务逻辑或其他用户权限均已验证。" type="info" :closable="false" />
    <div class="toolbar">
      <el-select v-model="sourceId" aria-label="测试数据源" placeholder="选择数据源" :disabled="busy" @change="loadCases">
        <el-option v-for="s in sources" :key="s.id" :label="s.name" :value="s.id" />
      </el-select>
      <el-button type="primary" :disabled="!sourceId || busy" @click="edit()">新增测试案例</el-button>
      <el-button :disabled="!cases.length || busy" @click="runAll">运行全部 {{ cases.length }} 项</el-button>
      <el-button v-if="batch" :disabled="stopBatch" @click="stopBatch = true">完成当前项后停止</el-button>
      <span v-if="busy" class="hint">正在测试：{{ cases.find(c => c.id === running)?.name }}，请勿重复提交</span>
    </div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-table v-loading="loading" :data="cases" empty-text="还没有测试案例。先保存一个常用问题，并填写预期检查项。">
      <el-table-column label="案例 / 标准问题" min-width="270"><template #default="{ row }">
        <strong>{{ row.name }}</strong><p class="question">{{ row.question }}</p>
      </template></el-table-column>
      <el-table-column label="检查内容" min-width="180"><template #default="{ row }">
        <div>必需列 {{ row.required_columns.length }} 项 · 排除值 {{ row.excluded_values.length }} 项</div>
        <div class="hint">{{ row.reference_sql ? '对照标准 SQL' : '未配置金额 / 明细基准' }}</div>
      </template></el-table-column>
      <el-table-column label="本次页面结果" width="150"><template #default="{ row }">
        <span v-if="running === row.id">运行中…</span>
        <template v-else-if="latest[row.id]"><el-tag :type="tagType(latest[row.id].status)">{{ labels[latest[row.id].status] }}</el-tag>
          <div class="hint">{{ latest[row.id].seconds }} 秒 · {{ latest[row.id].row_count ?? '—' }} 行</div></template>
        <span v-else class="hint">查看测试记录</span>
      </template></el-table-column>
      <el-table-column label="操作" width="265"><template #default="{ row }">
        <el-button link type="primary" :disabled="busy" @click="run(row)">运行</el-button>
        <el-button link type="primary" :disabled="busy" @click="edit(row)">编辑</el-button>
        <el-button link @click="showHistory(row)">测试记录</el-button>
        <el-button link type="danger" :disabled="busy" @click="remove(row)">删除</el-button>
      </template></el-table-column>
    </el-table>

    <el-dialog v-model="editor" :title="editId ? '编辑测试案例' : '新增测试案例'" width="760px" :close-on-click-modal="false">
      <el-form label-position="top">
        <div class="two"><el-form-item label="案例名称"><el-input v-model="form.name" maxlength="120" placeholder="例如：七月零业绩人员" /></el-form-item>
          <el-form-item label="最少结果行数（可选）"><el-input-number v-model="form.minimum_rows" :min="0" :max="100000" :precision="0" controls-position="right" /></el-form-item></div>
        <el-form-item label="标准问题"><el-input v-model="form.question" type="textarea" :rows="2" maxlength="4000" placeholder="填写平时会向问数页面提出的问题，建议明确年月" /></el-form-item>
        <el-form-item label="必须返回的 SQL 列名（每行一项或逗号分隔）"><el-input v-model="requiredText" type="textarea" :rows="3" placeholder="例如 employee_number、employee_name、org_name、performance_amount；填写 SQL 别名，而非图表中文标题" /></el-form-item>
        <div class="two"><el-form-item label="排除名单对应列（可选）"><el-input v-model="form.excluded_column" placeholder="例如 employee_name" /></el-form-item>
          <el-form-item label="不得出现的值（每行一项）"><el-input v-model="excludedText" type="textarea" :rows="3" placeholder="仅对此案例生效；忽略大小写与首尾空格" /></el-form-item></div>
        <el-checkbox v-model="form.ignore_name_separators">排除值匹配时忽略空格和英文句点（例如 Steven Gong 与 steven.gong）</el-checkbox>
        <el-divider content-position="left">标准 SQL 对比（可选）</el-divider>
        <p class="hint">填入你确认正确的只读 SQL，每次执行后按唯一行标识比较缺行、多行和各列数值。两段 SQL 的列别名和时间范围需一致；对比标准 SQL 返回的所有列，忽略行顺序。</p>
        <el-form-item label="标准 SQL"><el-input v-model="form.reference_sql" type="textarea" :rows="7" placeholder="SELECT ...（保持为空时，只检查上方规则）" /></el-form-item>
        <div class="two"><el-form-item label="唯一行标识列"><el-input v-model="keyText" placeholder="例如 employee_number；组合键用逗号分隔" /></el-form-item>
          <el-form-item label="数值容差（绝对差，不超过此值视为相同）"><el-input-number v-model="form.tolerance" :min="0" :max="100" :precision="6" :step="0.01" /></el-form-item></div>
      </el-form>
      <template #footer><el-button @click="editor = false">取消</el-button><el-button type="primary" :loading="saving" @click="save">保存案例</el-button></template>
    </el-dialog>

    <el-drawer v-model="detail" title="测试记录与差异" size="85%">
      <div v-loading="historyLoading" class="report">
        <el-empty v-if="!historyLoading && !reports.length" description="尚无可查看的测试记录" />
        <template v-if="report">
          <el-select :model-value="report.id" aria-label="历史测试记录" style="width: 100%" @change="(id: string) => report = reports.find(r => r.id === id)">
            <el-option v-for="r in reports" :key="r.id" :value="r.id" :label="`${date(r.created_at)} · ${r.config.name} · ${labels[r.status]}`" />
          </el-select>
          <div class="summary"><el-tag :type="tagType(report.status)">{{ labels[report.status] }}</el-tag><span>总耗时 {{ report.seconds }} 秒</span><span>问数 {{ report.query_seconds ?? '—' }} 秒</span><span>{{ report.row_count ?? '—' }} 行</span></div>
          <p>{{ report.config.question }}</p>
          <p v-if="previous" class="hint">上次：{{ labels[previous.status] }} · {{ previous.row_count ?? '—' }} 行 · {{ previous.seconds }} 秒。{{ previous.sql === report.sql ? 'SQL 未变化' : 'SQL 已变化' }}；{{ previous.schema_fingerprint === report.schema_fingerprint ? '表备注 / 关联指纹相同' : '表备注 / 关联指纹变化' }}。数据会变化，正确性以当次检查为准。</p>
          <el-alert v-if="report.error" :title="report.error" type="error" :closable="false" />
          <el-alert v-if="report.warning" :title="report.warning" type="warning" :closable="false" />
          <div v-for="(check, i) in report.checks" :key="i" class="check">
            <strong>{{ check.passed ? '✓' : '✗' }} {{ check.name }}</strong><p>{{ check.detail }}</p>
            <p v-if="check.missing_keys?.length">缺少的行标识（最多 20 项）：{{ check.missing_keys }}</p>
            <p v-if="check.extra_keys?.length">多出的行标识（最多 20 项）：{{ check.extra_keys }}</p>
            <el-table v-if="check.differences?.length" :data="check.differences">
              <el-table-column prop="key" label="行标识" /><el-table-column prop="column" label="列" /><el-table-column prop="actual" label="问数结果" /><el-table-column prop="expected" label="标准结果" />
            </el-table>
          </div>
          <el-collapse>
            <el-collapse-item title="本次生成的 SQL" name="sql"><pre>{{ report.sql || '未生成 SQL' }}</pre></el-collapse-item>
            <el-collapse-item title="本次测试配置（保存时的快照）" name="config"><pre>{{ JSON.stringify(report.config, null, 2) }}</pre></el-collapse-item>
          </el-collapse>
          <h3>结果预览 <small>最多展示 100 行</small></h3>
          <el-table :data="report.sample || []" max-height="400" border>
            <el-table-column v-for="field in report.fields" :key="field" :prop="field" :label="field" min-width="160" show-overflow-tooltip />
          </el-table>
          <p class="hint">保留配置快照与结果预览，列表展示最近 20 次。标准 SQL 和问数依次执行，业务数据若在两次查询间更新，也可能出现差异。</p>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped lang="less">
.qa-page { height: 100%; overflow: auto; background: #fff; padding: 24px;
  header { display: flex; justify-content: space-between; align-items: center; gap: 16px; margin-bottom: 20px; }
  h2 { margin: 0 0 8px; font-size: 22px; }
  header p, .hint, small { color: #737b89; font-size: 13px; }
  .toolbar { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin: 20px 0; .el-select { width: 220px; } }
  .question { color: #606773; margin: 8px 0; white-space: pre-wrap; }
}
// Dialog and drawer are teleported outside the page container.
.two { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.hint, small { color: #737b89; font-size: 13px; line-height: 1.6; }
.report {
  .summary { display: flex; flex-wrap: wrap; gap: 20px; align-items: center; margin: 20px 0; }
  .check { padding: 16px; border: 1px solid #e4e7ed; border-radius: 8px; margin: 12px 0; }
  p { line-height: 1.7; margin: 10px 0; }
  h3 { margin: 20px 0 12px; }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; background: #f6f8fa; padding: 16px; max-height: 420px; overflow: auto; }
}
@media (max-width: 800px) { .qa-page { padding: 12px; } .two { grid-template-columns: 1fr; } }
</style>
