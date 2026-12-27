<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { FrappeUIProvider } from 'frappe-ui'
import Sidebar from './components/Sidebar.vue'
import SearchDialog from './components/SearchDialog.vue'
import { boot, openOldCrm, prefs, refreshCounts } from './api.js'
import { usePolling } from './poll.js'

watch(() => prefs.theme, (theme) => document.documentElement.setAttribute('data-theme', theme), { immediate: true })

const route = useRoute()
const drawer = ref(false)
const search = ref(false)
watch(() => route.fullPath, () => { drawer.value = false; refreshCounts() }, { immediate: true })
usePolling(refreshCounts)

function onKey(e) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    search.value = true
  }
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <FrappeUIProvider>
    <div class="flex h-dvh w-full overflow-hidden bg-surface-base text-ink-gray-9">
      <aside class="hidden w-60 shrink-0 border-r border-outline-gray-1 bg-surface-gray-1 lg:flex"><Sidebar @search="search = true" /></aside>

      <div v-if="drawer" class="fixed inset-0 z-40 lg:hidden">
        <div class="absolute inset-0 bg-black/30" @click="drawer = false"></div>
        <aside class="relative flex h-full w-72 bg-surface-gray-1 shadow-xl"><Sidebar @search="drawer = false; search = true" /></aside>
      </div>

      <div class="flex min-w-0 flex-1 flex-col">
        <div class="flex h-12 shrink-0 items-center gap-1 border-b border-outline-gray-1 px-2 lg:hidden">
          <button class="flex size-10 items-center justify-center rounded-5 hover:bg-surface-gray-2" title="Menu" aria-label="Menu" @click="drawer = true"><span class="lucide-menu size-5"></span></button>
          <div class="min-w-0 flex-1 truncate text-base-medium">{{ boot.store }}</div>
          <button class="flex h-10 items-center gap-1.5 whitespace-nowrap rounded-5 px-2 text-sm text-ink-gray-7 hover:bg-surface-gray-2" @click="openOldCrm(route)"><span class="lucide-undo-2 size-4"></span>Old CRM</button>
          <button class="flex size-10 items-center justify-center rounded-5 hover:bg-surface-gray-2" title="Search" aria-label="Search" @click="search = true"><span class="lucide-search size-5"></span></button>
        </div>
        <main class="min-h-0 flex-1 overflow-hidden"><router-view :key="route.name ? route.path : undefined" /></main>
      </div>
    </div>
    <SearchDialog v-model:open="search" />
  </FrappeUIProvider>
</template>
