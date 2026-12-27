<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Button, Dropdown } from 'frappe-ui'
import { app, attempt, boot, counts, refreshCounts } from '../api.js'
import { timeLabel } from '../format.js'
import { usePolling } from '../poll.js'

const router = useRouter()
const category = ref('unsorted')
const rows = ref(null)
const more = ref(false)
const problem = ref('')
let asked = 0
async function load(start = 0) {
  const mine = ++asked
  try {
    const page = await app('other_mail', { category: category.value, start })
    if (mine !== asked) return
    rows.value = start ? [...rows.value, ...page.rows.filter((r) => !rows.value.some((h) => h.name === r.name))] : page.rows
    more.value = page.more
    problem.value = ''
  } catch (e) { if (mine === asked) problem.value = e.message }
}
load()
usePolling(() => { if (!rows.value || rows.value.length <= 50) load() })   // past the first page, a reload would drop the rest
function pick(value) { category.value = value; rows.value = null; load() }
const options = [{ label: 'Unsorted', onClick: () => pick('unsorted') }, { label: 'All filed', onClick: () => pick('') }, ...boot.categories.map((c) => ({ label: c, onClick: () => pick(c) }))]
const label = computed(() => ({ unsorted: 'Unsorted', '': 'All filed' })[category.value] ?? category.value)

const to = (m) => '/mail/' + encodeURIComponent(m.name)
const after = (work, said) => attempt(async () => { await work(); await load(); refreshCounts() }, said)
const fileOptions = (m) => boot.categories.map((c) => ({ label: c, onClick: () => after(() => app('file_mail', { lead: m.name, category: c }), 'Filed') }))
const staffOptions = (m) => boot.staff.map((s) => ({ label: s.name, onClick: () => attempt(async () => {
  const deal = await app('make_conversation', { lead: m.name, user: s.user })
  refreshCounts()
  router.push('/c/' + encodeURIComponent(deal))
}) }))
</script>

<template>
  <div class="flex h-full flex-col">
    <header class="flex flex-wrap items-center gap-3 px-4 py-3 sm:px-6">
      <h1 class="flex-1 text-2xl-semibold">Other mail</h1>
      <Dropdown :options="options" align="end"><Button :label="label + (category === 'unsorted' && counts.other ? ' ' + counts.other : '')" icon-right="lucide-chevron-down" /></Dropdown>
    </header>
    <div class="min-h-0 flex-1 overflow-y-auto px-2 pb-6 sm:px-4">
      <div v-if="problem" role="alert" class="mt-24 text-center text-ink-gray-6">{{ problem }} <Button label="Try again" class="ml-2" @click="load()" /></div>
      <div v-else-if="!rows" class="mt-24 text-center text-ink-gray-5">Loading…</div>
      <div v-else-if="!rows.length" class="mt-24 text-center text-ink-gray-5">No mail</div>
      <div v-for="m in rows || []" :key="m.name" class="flex cursor-pointer flex-wrap items-start gap-x-3 gap-y-2 border-t border-outline-gray-1 px-3 py-3 hover:bg-surface-gray-1" @click="router.push(to(m))">
        <div class="min-w-0 flex-1 basis-64 text-base">
          <div class="flex items-baseline gap-2"><router-link :to="to(m)" class="truncate" @click.stop>{{ m.title }}</router-link><span v-if="m.category" class="shrink-0 text-sm text-ink-gray-5">{{ m.category }}</span></div>
          <div class="truncate text-ink-gray-8">{{ m.subject }}</div>
          <div class="truncate text-ink-gray-5">{{ m.text }}</div>
        </div>
        <span class="shrink-0 text-sm text-ink-gray-5">{{ timeLabel(m.modified) }}</span>
        <div class="flex gap-2" @click.stop>
          <Dropdown :options="fileOptions(m)" align="end"><Button size="sm" label="File" icon-right="lucide-chevron-down" /></Dropdown>
          <Dropdown :options="staffOptions(m)" align="end"><Button size="sm" label="Make conversation" icon-right="lucide-chevron-down" /></Dropdown>
        </div>
      </div>
      <div v-if="more" class="mt-4 text-center"><Button label="Load more" @click="load(rows.length)" /></div>
    </div>
  </div>
</template>
