<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus-secondary'
import { request } from '@/utils/request'
import TableRelationship from '@/views/ds/TableRelationship.vue'

interface Note {
  id: string
  name: string
  checked: boolean
  original_comment: string | null
  custom_comment: string | null
}
interface FieldNote extends Note {
  table_id: string
  type: string
}
interface Catalog {
  id: string
  name: string
  tables: Note[]
  fields: FieldNote[]
  relations: any[]
}
interface Row extends Note {
  kind: 'table' | 'field'
  table_id: string
  table_name: string
  enabled: boolean
}
const sources = ref<{ id: string; name: string }[]>([])
const sourceId = ref('')
const catalog = ref<Catalog>()
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const keyword = ref('')
const tableId = ref('')
const kind = ref('all')
const onlyEnabled = ref(false)
const tab = ref('notes')
const page = ref(1)
const editVisible = ref(false)
const editing = ref<Row>()
const draft = ref('')
const relationVisible = ref(false)
const dragging = ref(false)
const graphTables = ref<string[]>([])
let requestVersion = 0
const tablesById = computed(() => new Map(catalog.value?.tables.map((t) => [t.id, t]) || []))
const rows = computed<Row[]>(() => [
  ...(catalog.value?.tables || []).map((t) => ({
    ...t,
    kind: 'table' as const,
    table_id: t.id,
    table_name: t.name,
    enabled: t.checked,
  })),
  ...(catalog.value?.fields || []).map((f) => ({
    ...f,
    kind: 'field' as const,
    table_name: tablesById.value.get(f.table_id)?.name || '未知表',
    enabled: f.checked && !!tablesById.value.get(f.table_id)?.checked,
  })),
])
const filtered = computed(() =>
  rows.value.filter(
    (r) =>
      (!tableId.value || r.table_id === tableId.value) &&
      (kind.value === 'all' || r.kind === kind.value) &&
      (!onlyEnabled.value || r.enabled) &&
      `${r.table_name} ${r.name} ${r.custom_comment || ''} ${r.original_comment || ''}`
        .toLowerCase()
        .includes(keyword.value.trim().toLowerCase())
  )
)
const visibleRows = computed(() => filtered.value.slice((page.value - 1) * 20, page.value * 20))
const configured = computed(() => rows.value.filter((r) => r.custom_comment?.trim()).length)
const relations = computed(() => {
  const fields = new Map(catalog.value?.fields.map((f) => [f.id, f]) || [])
  return (catalog.value?.relations || [])
    .filter((e) => e.shape === 'edge')
    .map((e) => {
      const a = fields.get(String(e.source?.port)),
        b = fields.get(String(e.target?.port))
      const left = tablesById.value.get(String(e.source?.cell)),
        right = tablesById.value.get(String(e.target?.cell))
      const valid = !!(a && b && left && right && a.table_id === left.id && b.table_id === right.id)
      return {
        id: e.id,
        left: `${left?.name || '已移除表'}.${a?.name || '已移除字段'}`,
        right: `${right?.name || '已移除表'}.${b?.name || '已移除字段'}`,
        enabled: valid && !!(a?.checked && b?.checked && left?.checked && right?.checked),
        valid,
      }
    })
})
const preview = computed(() => {
  const lines: string[] = []
  for (const table of catalog.value?.tables || []) {
    if (!table.checked) continue
    lines.push(`# ${table.name}`, table.custom_comment || table.original_comment || '（无表备注）')
    for (const field of catalog.value?.fields || []) {
      if (field.table_id === table.id && field.checked)
        lines.push(
          `- ${field.name} (${field.type}): ${field.custom_comment || field.original_comment || '（无字段备注）'}`
        )
    }
    lines.push('')
  }
  lines.push(
    '# 表关联',
    ...relations.value.filter((r) => r.enabled).map((r) => `${r.left} = ${r.right}`)
  )
  return lines.join('\n')
})
function messageOf(e: any) {
  return String(e?.response?.data?.detail || e?.message || '操作失败，请重试')
}
async function load() {
  const version = ++requestVersion
  catalog.value = undefined
  error.value = ''
  if (!sourceId.value) return
  loading.value = true
  try {
    const result = (await request.get(`/business-metadata/${sourceId.value}`)) as Catalog
    if (version === requestVersion) catalog.value = result
  } catch (e) {
    if (version === requestVersion) error.value = messageOf(e)
  } finally {
    if (version === requestVersion) loading.value = false
  }
}
function edit(row: Row) {
  editing.value = { ...row }
  draft.value = row.custom_comment ?? ''
  editVisible.value = true
}
async function save() {
  if (!editing.value) return
  saving.value = true
  try {
    await request.put(
      `/business-metadata/${sourceId.value}/${editing.value.kind}/${editing.value.id}`,
      {
        custom_comment: draft.value,
        expected_comment: editing.value.custom_comment,
      }
    )
    editVisible.value = false
    ElMessage.success('已保存，后续问数将读取新备注')
    await load()
  } catch (e) {
    ElMessage.error(messageOf(e))
  } finally {
    saving.value = false
  }
}
function dragTable(event: DragEvent, table: Note) {
  event.dataTransfer?.setData(
    'table',
    JSON.stringify({ id: table.id, ds_id: sourceId.value, table_name: table.name })
  )
  dragging.value = true
}
function openRelations() {
  graphTables.value = []
  relationVisible.value = true
}
async function relationSaved() {
  relationVisible.value = false
  await load()
}
watch(sourceId, () => {
  tableId.value = ''
  page.value = 1
  void load()
})
watch([keyword, tableId, kind, onlyEnabled], () => {
  page.value = 1
})
onMounted(async () => {
  loading.value = true
  try {
    sources.value = (await request.get('/business-metadata')) as typeof sources.value
    sourceId.value = sources.value[0]?.id || ''
  } catch (e) {
    error.value = messageOf(e)
  } finally {
    if (!sourceId.value) loading.value = false
  }
})
</script>

<template>
  <div class="business-page" v-loading="loading">
    <header>
      <div>
        <h2>业务口径</h2>
        <p>集中维护表备注、字段备注和表关联，与数据源页面使用同一份配置。</p>
      </div>
      <div class="source-tools">
        <el-select v-model="sourceId" placeholder="选择数据源" aria-label="数据源" filterable>
          <el-option
            v-for="source in sources"
            :key="source.id"
            :label="source.name"
            :value="source.id"
          />
        </el-select>
        <el-button :disabled="!sourceId || loading" @click="load">刷新配置</el-button>
        <el-button :disabled="!sourceId" @click="$router.push({ path: '/system/business-qa', query: { datasource: sourceId } })">运行问数测试</el-button>
      </div>
    </header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-empty v-else-if="!loading && !sources.length" description="当前工作空间暂无数据源" />
    <template v-if="catalog">
      <el-alert
        title="保存后无需重启，后续问数读取新配置；已有答案不自动重算。问数只使用启用的表和字段，并遵循查询者的组织权限。"
        type="info"
        :closable="false"
        show-icon
      />
      <div class="summary">
        <span
          ><b>{{ catalog.tables.length }}</b> 张表</span
        ><span
          ><b>{{ catalog.fields.length }}</b> 个字段</span
        >
        <span
          ><b>{{ configured }}</b> 条自定义备注</span
        ><span
          ><b>{{ relations.length }}</b> 条表关联</span
        >
      </div>
      <el-tabs v-model="tab">
        <el-tab-pane label="表备注与字段备注" name="notes">
          <div class="filters">
            <el-input
              v-model="keyword"
              placeholder="搜索口径、表名、字段名，如：业绩、退款、合伙人"
              clearable
              aria-label="搜索业务口径"
            />
            <el-select
              v-model="tableId"
              placeholder="全部表"
              clearable
              filterable
              aria-label="筛选表"
            >
              <el-option
                v-for="table in catalog.tables"
                :key="table.id"
                :label="table.name"
                :value="table.id"
              />
            </el-select>
            <el-select v-model="kind" aria-label="备注类型"
              ><el-option label="全部备注" value="all" /><el-option
                label="表备注"
                value="table" /><el-option label="字段备注" value="field"
            /></el-select>
            <el-checkbox v-model="onlyEnabled">仅启用</el-checkbox>
          </div>
          <el-table
            :data="visibleRows"
            border
            empty-text="未找到符合条件的备注"
            :row-key="(r: Row) => `${r.kind}-${r.id}`"
          >
            <el-table-column label="配置位置" min-width="250"
              ><template #default="{ row }">
                <div class="location">{{ row.table_name }}</div>
                <div class="muted">{{ row.kind === 'table' ? '表备注' : row.name }}</div>
              </template></el-table-column
            >
            <el-table-column label="当前备注" min-width="420"
              ><template #default="{ row }">
                <div class="note-text">
                  {{ row.custom_comment || row.original_comment || '暂无备注' }}
                </div>
                <span class="muted">{{
                  row.custom_comment
                    ? '自定义备注'
                    : row.original_comment
                      ? '数据库原始备注'
                      : '尚未配置'
                }}</span>
              </template></el-table-column
            >
            <el-table-column label="问数状态" width="110"
              ><template #default="{ row }"
                ><el-tag :type="row.enabled ? 'success' : 'info'">{{
                  row.enabled ? '已启用' : '未启用'
                }}</el-tag></template
              ></el-table-column
            >
            <el-table-column label="操作" width="90" fixed="right"
              ><template #default="{ row }"
                ><el-button link type="primary" @click="edit(row)">编辑</el-button></template
              ></el-table-column
            >
          </el-table>
          <el-pagination
            v-model:current-page="page"
            :page-size="20"
            :total="filtered.length"
            layout="total, prev, pager, next"
          />
        </el-tab-pane>
        <el-tab-pane label="表关联" name="relations">
          <div class="relation-tools">
            <p>关联字段决定表之间如何连接，额外的关联条件请在相关备注中说明。</p>
            <el-button type="primary" @click="openRelations">编辑表关联</el-button>
          </div>
          <el-table :data="relations" border empty-text="暂无表关联">
            <el-table-column prop="left" label="来源表与字段" min-width="270" />
            <el-table-column prop="right" label="目标表与字段" min-width="270" />
            <el-table-column label="状态" width="160"
              ><template #default="{ row }">{{
                !row.valid ? '表或字段已移除' : row.enabled ? '已启用' : '包含未启用的表或字段'
              }}</template></el-table-column
            >
          </el-table>
        </el-tab-pane>
        <el-tab-pane label="配置预览" name="preview">
          <p class="muted">
            以下为当前启用的表、字段和关联说明。实际问数还会按成员权限筛选相关内容。
          </p>
          <el-input
            :model-value="preview"
            type="textarea"
            :rows="24"
            readonly
            aria-label="当前业务口径配置预览"
          />
        </el-tab-pane>
      </el-tabs>
    </template>
    <el-dialog
      v-model="editVisible"
      title="编辑业务备注"
      width="min(800px, 94vw)"
      :close-on-click-modal="false"
      :close-on-press-escape="!saving"
      :show-close="!saving"
    >
      <template v-if="editing">
        <p class="location">
          {{ editing.table_name }}<span v-if="editing.kind === 'field'"> / {{ editing.name }}</span>
        </p>
        <details v-if="editing.original_comment">
          <summary>数据库原始备注</summary>
          <p class="original">{{ editing.original_comment }}</p>
        </details>
        <el-input
          v-model="draft"
          type="textarea"
          :rows="14"
          maxlength="50000"
          show-word-limit
          :disabled="saving"
          placeholder="说明业务含义、计算公式、适用场景及例外。"
          aria-label="自定义业务备注"
        />
        <p class="muted">
          清空自定义备注后，将使用数据库原始备注。此处只修改 SQLBot 的备注，不修改业务数据库。
        </p>
      </template>
      <template #footer
        ><el-button :disabled="saving" @click="editVisible = false">取消</el-button
        ><el-button type="primary" :loading="saving" @click="save">保存备注</el-button></template
      >
    </el-dialog>
    <el-drawer
      v-model="relationVisible"
      title="表关联管理"
      size="90%"
      destroy-on-close
      @closed="dragging = false"
    >
      <div v-if="relationVisible && catalog" class="relation-editor">
        <aside>
          <p>可拖入表后连线，也可用“新增关联”搜索表和字段。</p>
          <div
            v-for="table in catalog.tables"
            :key="table.id"
            class="table-drag"
            :class="{ added: graphTables.includes(table.id) }"
            :draggable="!graphTables.includes(table.id)"
            @dragstart="dragTable($event, table)"
            @dragend="dragging = false"
          >
            {{ table.name }}
          </div>
        </aside>
        <div class="graph">
          <TableRelationship
            :id="sourceId"
            :dragging="dragging"
            @get-table-name="(ids: any[]) => (graphTables = ids.map(String))"
            @saved="relationSaved"
          />
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped lang="less">
.business-page {
  padding: 24px;
  height: 100%;
  overflow: auto;
}
header,
.source-tools,
.filters,
.summary,
.relation-tools {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}
header,
.relation-tools {
  justify-content: space-between;
  margin-bottom: 20px;
}
h2 {
  margin: 0 0 8px;
  font-size: 22px;
}
p {
  margin: 8px 0;
  line-height: 1.6;
}
header p,
.muted {
  color: var(--ed-text-color-secondary);
  font-size: 13px;
}
.source-tools .ed-select {
  width: 240px;
}
.summary {
  margin: 20px 0;
  gap: 32px;
  color: var(--ed-text-color-regular);
}
.summary b {
  font-size: 22px;
  margin-right: 6px;
}
.filters {
  margin: 8px 0 16px;
}
.filters .ed-input {
  flex: 1;
  min-width: 250px;
}
.filters .ed-select {
  width: 190px;
}
.location {
  overflow-wrap: anywhere;
  font-weight: 500;
}
.note-text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.ed-pagination {
  justify-content: flex-end;
  margin-top: 16px;
}
.original {
  white-space: pre-wrap;
  max-height: 150px;
  overflow: auto;
}
details {
  margin: 12px 0;
}
.relation-editor {
  display: flex;
  height: 100%;
  min-height: 500px;
  gap: 20px;
}
.relation-editor aside {
  width: 230px;
  flex-shrink: 0;
  overflow: auto;
}
.table-drag {
  padding: 12px 8px;
  border-bottom: 1px solid var(--ed-border-color-lighter);
  cursor: grab;
  overflow-wrap: anywhere;
}
.table-drag.added {
  opacity: 0.45;
  cursor: default;
}
.graph {
  flex: 1;
  min-width: 0;
  position: relative;
  border: 1px solid var(--ed-border-color-lighter);
}
@media (max-width: 900px) {
  .relation-editor > aside {
    display: none;
  }
}
</style>
