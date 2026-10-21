<script setup lang="ts">
import { computed, ref } from 'vue'
import { useClipboard } from '@vueuse/core'
import { ElMessage } from 'element-plus-secondary'
import SQLComponent from './SQLComponent.vue'
import { readQueryLogic } from './query-logic'
const props = defineProps<{ sql: string }>()
const tab = ref('logic')
const wrap = ref(true)
const logic = computed(() => readQueryLogic(props.sql))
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
        <div class="logic-summary">
          <strong>从数据来源，到最终结果</strong>
          <p v-if="logic.supported">共 {{ logic.steps.length }} 个查询步骤，按 SQL 声明顺序展示。展开每一步，可以核对原始代码。</p>
          <p v-else>这段 SQL 暂不支持结构解读，请切换到“原始 SQL”查看。</p>
          <span>结构解读预览版 · 字段保留原名；不代表业务口径已验证。嵌套查询、窗口函数仍需结合表达式阅读。</span>
        </div>
        <article v-for="(step, index) in logic.steps" :key="index" class="logic-step">
          <header><span class="step-number">{{ index + 1 }}</span><h3>{{ step.name }}</h3></header>
          <section v-for="(branch, bi) in step.branches" :key="bi" class="logic-branch">
            <div v-if="branch.merge" class="merge-note">{{ branch.merge }}</div>
            <h4 v-if="step.branches.length > 1">查询分支 {{ bi + 1 }}</h4>
            <dl v-for="(row, ri) in branch.rows" :key="ri"><dt>{{ row.label }}</dt><dd>{{ row.value }}</dd></dl>
          </section>
          <details><summary>查看此步骤 SQL</summary><SQLComponent :sql="step.sql" /></details>
        </article>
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
</style>
