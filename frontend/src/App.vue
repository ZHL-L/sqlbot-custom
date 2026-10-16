<script setup lang="ts">
import { computed } from 'vue'
import { ElConfigProvider } from 'element-plus-secondary'
import { getElementLocale } from '@/i18n'
import { useRoute } from 'vue-router'
import { useUserStore } from '@/stores/user'
import SessionRouteCache from '@/components/layout/SessionRouteCache.vue'
const route = useRoute()
const user = useUserStore()
// Only retain the authenticated workspace. Logout/identity changes dispose streams.
const cacheScope = computed(() => `${user.getUid}:${user.getOid}`)
const cachedLayouts = computed(() =>
  user.getUid &&
  !['/login', '/admin-login', '/401', '/assistant', '/embeddedPage', '/embeddedCommon'].includes(
    route.path
  )
    ? ['SQLBotWorkspace']
    : []
)
const elLanguage = computed(() => {
  return getElementLocale()
})
</script>

<template>
  <el-config-provider :locale="elLanguage">
    <router-view v-slot="{ Component }">
      <SessionRouteCache :scope="cacheScope" :include="cachedLayouts" :view="Component" />
    </router-view>
  </el-config-provider>
</template>

<style scoped></style>
