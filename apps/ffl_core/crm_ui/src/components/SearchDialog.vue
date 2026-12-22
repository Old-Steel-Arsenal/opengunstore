<script setup>
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Dialog } from 'frappe-ui'
import { app } from '../api.js'

const open = defineModel('open', { type: Boolean })
const router = useRouter()
const q = ref('')
const found = ref(null)
let timer
let asked = 0
watch(open, (v) => { if (v) { q.value = ''; found.value = null } })
watch(q, (text) => {
  clearTimeout(timer)
  const mine = ++asked
  if (text.trim().length < 2) return (found.value = null)
  timer = setTimeout(async () => {
    const result = await app('search', { q: text }).catch(() => ({ people: [], conversations: [] }))
    if (mine === asked) found.value = result
  }, 200)
})
const hits = computed(() => (!found.value ? [] : [
  ...found.value.people.map((p) => ({ key: 'p' + p.name, label: p.title, sub: p.email || p.phone, to: '/customers/' + encodeURIComponent(p.name), icon: 'lucide-user' })),
  ...found.value.conversations.map((c) => ({ key: 'c' + c.name, label: c.subject || c.title, sub: c.subject ? c.title : '', to: '/c/' + encodeURIComponent(c.name), icon: 'lucide-message-circle' })),
]))
function go(h) { open.value = false; router.push(h.to) }
</script>

<template>
  <Dialog v-model:open="open" bare position="top">
    <div class="p-2">
      <Dialog.Title class="sr-only">Search</Dialog.Title>
      <div class="flex items-center gap-2 border-b border-outline-gray-1 px-2 pb-2">
        <span class="lucide-search size-4 text-ink-gray-5"></span>
        <input v-model="q" autofocus class="h-9 flex-1 border-0 bg-transparent text-base text-ink-gray-9 focus:ring-0" placeholder="Name, email, phone or subject" aria-label="Search" @keydown.enter="hits[0] && go(hits[0])" />
      </div>
      <div class="max-h-80 overflow-y-auto py-1">
        <button v-for="h in hits" :key="h.key" class="flex w-full items-center gap-3 rounded-5 px-2 py-2 text-left hover:bg-surface-gray-2" @click="go(h)">
          <span :class="[h.icon, 'size-4 shrink-0 text-ink-gray-5']"></span>
          <span class="min-w-0 flex-1"><span class="block truncate text-base">{{ h.label }}</span><span class="block truncate text-sm text-ink-gray-5">{{ h.sub }}</span></span>
        </button>
        <div v-if="found && !hits.length" class="px-2 py-6 text-center text-ink-gray-5">No matches</div>
      </div>
    </div>
  </Dialog>
</template>
