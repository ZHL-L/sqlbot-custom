<script setup lang="ts">
import type { Component, VNode } from 'vue'
defineProps<{ scope: string; include: string[]; view: Component | VNode | undefined }>()
</script>

<template>
  <KeepAlive :key="scope" :include="include">
    <component :is="view" />
  </KeepAlive>
</template>
