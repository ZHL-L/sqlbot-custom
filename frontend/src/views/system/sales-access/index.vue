<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus-secondary'
import { request } from '@/utils/request'

interface Member {
  userid: string
  name: string
  web_user_id: string | null
  enabled: boolean
  web_enabled: boolean
  wecom_enabled: boolean
  organizations: number[] | 'all'
  revision: number
}
interface Account { id: string; account: string; name: string; status: number }
interface Organization { id: number; name: string }
const members = ref<Member[]>([])
const accounts = ref<Account[]>([])
const organizations = ref<Organization[]>([])
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const initialized = ref(false)
const datasources = ref<{ id: string; name: string }[]>([])
const datasourceId = ref('')
const keyword = ref('')
const visible = ref(false)
const auditVisible = ref(false)
const audits = ref<any[]>([])
const allOrganizations = ref(false)
const selected = ref<number[]>([])
const empty = (): Member => ({ userid: '', name: '', web_user_id: null, enabled: true,
  web_enabled: false, wecom_enabled: true, organizations: [], revision: 0 })
const form = reactive<Member>(empty())
const filtered = computed(() => members.value.filter(m =>
  `${m.userid} ${m.name} ${accountName(m.web_user_id)}`.toLowerCase().includes(keyword.value.toLowerCase())))
function accountName(id: string | null) {
  return accounts.value.find(a => a.id === id)?.account || (id ? '账号已删除或已移出工作空间' : '未绑定')
}
function scopeName(scope: Member['organizations']) {
  return scope === 'all' ? '全部组织（含新增组织）' : scope.length
    ? scope.map(id => organizations.value.find(o => o.id === id)?.name || `组织 ${id}`).join('、') : '暂无组织权限'
}
function messageOf(e: any) {
  return e?.response?.data?.detail || e?.response?.data?.message || e?.message || '操作未完成，请稍后重试'
}
async function load() {
  loading.value = true
  error.value = ''
  try {
    const data: any = await request.get('/sales-access')
    initialized.value = !!data.config
    datasources.value = data.datasources || []
    members.value = data.members
    accounts.value = data.accounts
    organizations.value = data.organizations
  } catch (e) { error.value = messageOf(e) }
  finally { loading.value = false }
}
async function initialize() {
  if (!datasourceId.value) { ElMessage.warning('请先选择金蝶数据源'); return }
  saving.value = true
  try {
    await request.post('/sales-access/initialize', { datasource_id: datasourceId.value })
    await load()
    ElMessage.success('销售数据源已配置，请继续添加成员授权')
  } catch (e) { ElMessage.error(String(messageOf(e))) }
  finally { saving.value = false }
}
function edit(member?: Member) {
  Object.assign(form, member ? { ...member } : empty())
  allOrganizations.value = form.organizations === 'all'
  selected.value = Array.isArray(form.organizations) ? [...form.organizations] : []
  visible.value = true
}
async function save() {
  if (!form.userid.trim() || !form.name.trim()) { ElMessage.warning('请填写成员名称和企微 userid'); return }
  if (form.web_enabled && !form.web_user_id) { ElMessage.warning('请先绑定网页账号'); return }
  saving.value = true
  try {
    await request.put('/sales-access', { ...form, name: form.name.trim(),
      organizations: allOrganizations.value ? 'all' : selected.value })
    visible.value = false
    ElMessage.success('已保存，两端下一次查询生效')
    await load()
  } catch (e) { ElMessage.error(String(messageOf(e))) }
  finally { saving.value = false }
}
async function showAudit() {
  try {
    audits.value = await request.get('/sales-access/audit') as any
    auditVisible.value = true
  } catch (e) { ElMessage.error(String(messageOf(e))) }
}
const importInput = ref<HTMLInputElement>()
async function exportAccess() {
  try {
    const data = await request.get('/sales-access/export')
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
    const link = document.createElement('a')
    link.href = url
    link.download = 'sqlbot-sales-access.json'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (e) { ElMessage.error(String(messageOf(e))) }
}
async function importAccess(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || saving.value) return
  saving.value = true
  try {
    if (file.size > 2 * 1024 * 1024) throw new Error('文件不能超过 2 MB')
    const data = JSON.parse(await file.text())
    delete data.preview_key
    const preview: any = await request.post('/sales-access/import/preview', data)
    await ElMessageBox.confirm(`将新增 ${preview.added} 位、更新 ${preview.updated} 位成员。按企微 userid 匹配成员、网页账号名称匹配绑定；文件外的成员保持原样。更新授权会立即生效。`, '确认导入权限', { confirmButtonText: '导入', cancelButtonText: '取消' })
    await request.post('/sales-access/import', { ...data, preview_key: preview.preview_key })
    ElMessage.success('权限已导入，无需重启')
    await load()
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error(String(messageOf(e)))
  } finally { saving.value = false }
}
onMounted(load)
</script>

<template>
  <div class="sales-access-page" v-loading="loading">
    <header>
      <div><h2>销售组织权限</h2><p>绑定成员的网页账号与企微身份，两端共用同一份销售组织授权。</p></div>
      <div class="actions">
        <input ref="importInput" type="file" accept=".json,application/json" style="display:none" @change="importAccess" />
        <el-button :disabled="!initialized || saving" @click="exportAccess">导出权限</el-button>
        <el-button :disabled="!initialized || saving" @click="importInput?.click()">导入权限</el-button>
        <el-button @click="showAudit">修改记录</el-button>
        <el-button @click="load">刷新</el-button>
        <el-button type="primary" :disabled="!initialized" @click="edit()">添加成员</el-button>
      </div>
    </header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <div v-if="!initialized && !error" class="toolbar">
      <p>首次配置：请先在数据源页面创建金蝶 SQL Server 数据源，再点击刷新并选择。配置及成员授权完成前，问数暂不可用。</p>
      <el-select v-model="datasourceId" placeholder="选择当前工作空间的金蝶数据源">
        <el-option v-for="ds in datasources" :key="ds.id" :label="ds.name" :value="ds.id" />
      </el-select>
      <el-button type="primary" :loading="saving" :disabled="!datasourceId" @click="initialize">确认销售数据源</el-button>
    </div>
    <el-alert title="修改后无需重启。组织或入口权限变更后，旧会话停止开放，请成员新建对话。管理员也需明确配置查询权限。"
      type="info" :closable="false" show-icon />
    <div class="toolbar"><el-input v-model="keyword" placeholder="搜索成员、userid 或网页账号" clearable /></div>
    <el-table :data="filtered" empty-text="暂无成员，请添加成员并配置组织权限" border>
      <el-table-column prop="name" label="成员" min-width="110" />
      <el-table-column prop="userid" label="企微 userid" min-width="150" />
      <el-table-column label="网页账号" min-width="140"><template #default="{ row }">{{ accountName(row.web_user_id) }}</template></el-table-column>
      <el-table-column label="销售组织" min-width="240"><template #default="{ row }">{{ scopeName(row.organizations) }}</template></el-table-column>
      <el-table-column label="入口" min-width="150"><template #default="{ row }">
        <el-tag v-if="row.web_enabled" size="small">网页</el-tag>
        <el-tag v-if="row.wecom_enabled" size="small">企微</el-tag>
        <span v-if="!row.web_enabled && !row.wecom_enabled">均未启用</span>
      </template></el-table-column>
      <el-table-column label="状态" width="90"><template #default="{ row }">
        <el-tag :type="row.enabled ? 'success' : 'info'">{{ row.enabled ? '启用' : '停用' }}</el-tag>
      </template></el-table-column>
      <el-table-column label="操作" width="85"><template #default="{ row }"><el-button link type="primary" @click="edit(row)">编辑</el-button></template></el-table-column>
    </el-table>
    <p class="footnote">组织选择器仅列出当前使用的 11 家公司。“全部组织”沿用原配置含义，包含其他及未来新增组织；仅需这 11 家时请使用“选择全部 11 家”。</p>

    <el-dialog v-model="visible" :title="form.revision ? '编辑成员授权' : '添加成员授权'" width="640px" :close-on-click-modal="false">
      <el-form label-position="top">
        <el-form-item label="成员名称"><el-input v-model="form.name" maxlength="128" placeholder="用于管理员识别成员" /></el-form-item>
        <el-form-item label="企微通讯录 userid"><el-input v-model="form.userid" :disabled="form.revision > 0" maxlength="256" placeholder="例如 brian.bian，请勿填写姓名或加密回调 ID" /></el-form-item>
        <el-form-item label="绑定网页账号">
          <el-select v-model="form.web_user_id" filterable clearable placeholder="选择同一个人的 SQLBot 账号" @clear="form.web_user_id = null; form.web_enabled = false">
            <el-option v-for="account in accounts" :key="account.id" :value="account.id"
              :label="`${account.account} · ${account.name}${account.status === 1 ? '' : '（账号停用）'}`"
              :disabled="members.some(m => m.userid !== form.userid && m.web_user_id === account.id)" />
          </el-select>
          <div class="hint">只列出销售数据源所在工作空间的账号。请先在用户管理中创建账号并加入该工作空间。</div>
        </el-form-item>
        <el-form-item label="可用入口">
          <el-checkbox v-model="form.web_enabled" :disabled="!form.web_user_id">网页问数</el-checkbox>
          <el-checkbox v-model="form.wecom_enabled">企微机器人（单聊）</el-checkbox>
        </el-form-item>
        <el-form-item label="可查询的销售组织">
          <el-checkbox v-model="allOrganizations">全部组织，包括其他及未来新增组织</el-checkbox>
          <div v-if="!allOrganizations" class="organization-picker">
            <div><el-button link type="primary" @click="selected = organizations.map(o => o.id)">选择全部 11 家</el-button><el-button link @click="selected = []">清空</el-button></div>
            <el-checkbox-group v-model="selected">
              <el-checkbox v-for="org in organizations" :key="org.id" :value="org.id">{{ org.name }} <small>{{ org.id }}</small></el-checkbox>
            </el-checkbox-group>
            <div class="hint">未选择组织时，该成员不能查询销售数据。成都为新公司 1545541。</div>
          </div>
        </el-form-item>
        <el-form-item label="成员状态"><el-switch v-model="form.enabled" active-text="启用" inactive-text="停用两端访问" /></el-form-item>
      </el-form>
      <template #footer><el-button :disabled="saving" @click="visible = false">取消</el-button><el-button type="primary" :loading="saving" @click="save">保存授权</el-button></template>
    </el-dialog>
    <el-dialog v-model="auditVisible" title="最近 100 条权限修改记录" width="900px">
      <el-table :data="audits" empty-text="暂无网页修改记录">
        <el-table-column label="时间" min-width="180"><template #default="{ row }">{{ new Date(row.created_at).toLocaleString() }}</template></el-table-column>
        <el-table-column prop="actor" label="管理员账号 ID" width="130" />
        <el-table-column prop="userid" label="成员 userid" min-width="140" />
        <el-table-column label="修改前" min-width="200"><template #default="{ row }">{{ row.before ? `${scopeName(row.before.organizations)} / ${row.before.enabled ? '启用' : '停用'} / 网页:${row.before.web_enabled ? accountName(String(row.before.web_user_id)) : '关闭'} / 企微:${row.before.wecom_enabled ? '启用' : '关闭'}` : '新增成员' }}</template></el-table-column>
        <el-table-column label="修改后" min-width="200"><template #default="{ row }">{{ `${scopeName(row.after.organizations)} / ${row.after.enabled ? '启用' : '停用'} / 网页:${row.after.web_enabled ? accountName(String(row.after.web_user_id)) : '关闭'} / 企微:${row.after.wecom_enabled ? '启用' : '关闭'}` }}</template></el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<style scoped lang="less">
.sales-access-page { padding: 24px; height: 100%; overflow: auto; background: #fff;
  header { display: flex; justify-content: space-between; align-items: center; gap: 16px; margin-bottom: 20px; }
  h2 { margin: 0 0 8px; font-size: 22px; }
  p { margin: 0; color: #667085; font-size: 14px; line-height: 1.6; }
  .actions { display: flex; flex-shrink: 0; }
  .toolbar { margin: 20px 0; max-width: 360px; }
  .footnote { margin-top: 16px; }
  .hint { color: #667085; font-size: 12px; line-height: 1.6; margin-top: 6px; }
  .organization-picker { width: 100%; margin-top: 8px; }
  .el-checkbox-group, :deep(.ed-checkbox-group) { display: grid; grid-template-columns: 1fr 1fr; }
  small { color: #98a2b3; margin-left: 4px; }
  :deep(.ed-tag) { margin-right: 4px; }
  :deep(.ed-select) { width: 100%; }
}
</style>
