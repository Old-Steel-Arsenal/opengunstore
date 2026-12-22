<script setup>
import { ref, watch } from 'vue'
import { Avatar, Button, TextInput } from 'frappe-ui'
import { app } from '../api.js'

const q = ref('')
const rows = ref(null)
const more = ref(false)
const problem = ref('')
let asked = 0
let timer
async function load(start = 0) {
  const mine = ++asked
  try {
    const page = await app('people', { q: q.value, start })
    if (mine !== asked) return
    rows.value = start ? [...rows.value, ...page.rows.filter((r) => !rows.value.some((h) => h.name === r.name))] : page.rows
    more.value = page.more
    problem.value = ''
  } catch (e) { if (mine === asked) problem.value = e.message }
}
load()
watch(q, () => { clearTimeout(timer); timer = setTimeout(load, 250) })
</script>

<template>
  <div class="flex h-full flex-col">
    <header class="flex flex-wrap items-center gap-3 px-4 py-3 sm:px-6">
      <h1 class="flex-1 text-2xl-semibold">Customers</h1>
      <TextInput v-model="q" placeholder="Name, email or phone" aria-label="Search customers" class="w-full sm:w-72"><template #prefix><span class="lucide-search size-4 text-ink-gray-5"></span></template></TextInput>
    </header>
    <div class="min-h-0 flex-1 overflow-y-auto px-2 pb-6 sm:px-4">
      <div v-if="problem" role="alert" class="mt-24 text-center text-ink-gray-6">{{ problem }} <Button label="Try again" class="ml-2" @click="load()" /></div>
      <div v-else-if="!rows" class="mt-24 text-center text-ink-gray-5">Loading…</div>
      <div v-else-if="!rows.length" class="mt-24 text-center text-ink-gray-5">No matches</div>
      <router-link v-for="c in rows || []" :key="c.name" :to="'/customers/' + encodeURIComponent(c.name)" class="flex items-center gap-3 border-t border-outline-gray-1 px-3 py-3 hover:bg-surface-gray-1">
        <Avatar :label="c.title" />
        <div class="min-w-0 flex-1"><div class="truncate text-base-medium">{{ c.title }}</div><div class="truncate text-base text-ink-gray-5">{{ [c.email !== c.title && c.email, c.phone].filter(Boolean).join(' · ') }}</div></div>
        <div v-if="c.open" class="text-sm text-ink-blue-5">{{ c.open }} open</div>
      </router-link>
      <div v-if="more" class="mt-4 text-center"><Button label="Load more" @click="load(rows.length)" /></div>
    </div>
  </div>
</template>
