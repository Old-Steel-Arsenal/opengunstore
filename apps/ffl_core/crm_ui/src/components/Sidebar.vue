<script setup>
import { useRoute } from 'vue-router'
import { Avatar } from 'frappe-ui'
import { boot, counts, me, openOldCrm } from '../api.js'

defineEmits(['search'])
const route = useRoute()
const groups = [
  [
    { to: '/inbox', label: 'Inbox', icon: 'lucide-inbox', count: 'inbox', alert: true },
    { to: '/mine', label: 'My conversations', icon: 'lucide-message-circle', count: 'mine' },
    { to: '/sell', label: 'Sell requests', icon: 'lucide-hand-coins', count: 'sell' },
    { to: '/other', label: 'Other mail', icon: 'lucide-mail', count: 'other' },
  ],
  [
    { to: '/all', label: 'All conversations', icon: 'lucide-messages-square' },
    { to: '/customers', label: 'Customers', icon: 'lucide-users' },
  ],
]
const row = 'flex h-9 shrink-0 items-center gap-2.5 rounded-5 px-2.5 text-base'
const isMac = /Mac|iP/.test(navigator.platform)
</script>

<template>
  <nav aria-label="CRM" class="flex w-full flex-col gap-0.5 overflow-y-auto p-2">
    <a href="/desk/gun-shop/store-overview" :class="[row, 'text-ink-gray-7 hover:bg-surface-gray-2']"><span class="lucide-arrow-left size-4"></span>OpenGunstore</a>
    <div class="truncate px-2.5 pb-3 pt-2 text-lg-medium">{{ boot.store }}</div>
    <button class="mb-2 flex h-9 shrink-0 items-center gap-2 rounded-5 border border-outline-gray-2 bg-surface-base px-2.5 text-left text-base text-ink-gray-5 hover:border-outline-gray-3" @click="$emit('search')">
      <span class="lucide-search size-4"></span><span class="flex-1">Search</span><kbd class="text-xs">{{ isMac ? '⌘K' : 'Ctrl K' }}</kbd>
    </button>

    <template v-for="(links, i) in groups" :key="i">
      <div v-if="i" class="mx-2 my-2 h-px shrink-0 bg-outline-gray-2"></div>
      <router-link v-for="l in links" :key="l.to" v-slot="{ href, navigate, isActive }" :to="l.to" custom>
        <a :href="href" :aria-current="isActive ? 'page' : undefined" :class="[row, isActive ? 'bg-surface-base font-medium text-ink-gray-9 shadow-sm' : 'text-ink-gray-7 hover:bg-surface-gray-2']" @click="navigate">
          <span :class="[l.icon, 'size-4']"></span><span class="flex-1">{{ l.label }}</span>
          <span v-if="counts[l.count]" :class="['rounded-full px-1.5 text-xs font-medium', l.alert ? 'bg-surface-red-7 text-ink-base' : 'text-ink-gray-5']">{{ counts[l.count] }}</span>
        </a>
      </router-link>
    </template>

    <div class="flex-1"></div>
    <button :class="[row, 'text-left text-ink-gray-7 hover:bg-surface-gray-2']" @click="openOldCrm(route)"><span class="lucide-undo-2 size-4"></span>Old CRM</button>
    <router-link to="/settings" active-class="bg-surface-base shadow-sm" :class="[row, 'text-ink-gray-7 hover:bg-surface-gray-2']"><span class="lucide-settings size-4"></span>Settings</router-link>
    <div :class="[row, 'mt-1']"><Avatar :label="me.name" size="sm" /><span class="truncate">{{ me.name }}</span></div>
  </nav>
</template>
