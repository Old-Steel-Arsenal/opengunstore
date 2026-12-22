<script setup>
import { ref, watch } from 'vue'
import { call } from '../api.js'

const props = defineProps({ label: String })
const emails = defineModel({ type: Array, default: () => [] })
const text = ref('')
const error = ref('')
const focused = ref(false)
const active = ref(0)
const input = ref(null)
const chosen = ref(false) // with the arrow keys
// An address left in the box that could not be added
const pending = () => !!text.value.trim()
defineExpose({ focus: () => input.value?.focus(), pending })

const hits = ref([])
let hitsFor = ''
let timer
watch(text, (value) => {
  clearTimeout(timer)
  const q = value.trim()
  if (q.length < 2) return (hits.value = [])
  timer = setTimeout(async () => {
    const found = await call('crm.api.contact.search_emails', { txt: q }).catch(() => [])   // only a suggestion
    if (q !== text.value.trim()) return
    const known = new Set()
    hitsFor = q
    chosen.value = false
    hits.value = found.map(([name, email]) => ({ name, email })).filter((c) => !emails.value.includes(c.email) && !known.has(c.email) && known.add(c.email)).slice(0, 6)
  }, 200)
})

const ADDRESS = /^[^\s@]+@[^\s@]+\.[^\s@]+$/
function add(value) {
  const email = value.trim().replace(/[,;]$/, '').replace(/^.*<([^>]+)>$/, '$1')
  if (!email) return true
  if (!ADDRESS.test(email)) {
    error.value = `${email} is an invalid email address`
    return false
  }
  if (!emails.value.includes(email)) emails.value = [...emails.value, email]
  text.value = ''
  error.value = ''
  active.value = 0
  chosen.value = false
  return true
}
function onKey(e) {
  if (e.metaKey || e.ctrlKey) return
  if (e.key === 'ArrowDown' && hits.value.length) { e.preventDefault(); chosen.value = true; active.value = (active.value + 1) % hits.value.length }
  else if (e.key === 'ArrowUp' && hits.value.length) { e.preventDefault(); chosen.value = true; active.value = (active.value + hits.value.length - 1) % hits.value.length }
  else if (e.key === 'Enter') { 
    e.preventDefault()
    // What was typed in full wins over what it looks like; a suggestion is for these letters, or picked by hand.
    const hit = hitsFor === text.value.trim() || chosen.value ? hits.value[active.value]?.email : ''
    add((!chosen.value && ADDRESS.test(text.value.trim())) || !hit ? text.value : hit)
  }
  else if ([',', ';'].includes(e.key)) { e.preventDefault(); add(text.value) }
  else if (e.key === 'Backspace' && !text.value) emails.value = emails.value.slice(0, -1)
}
function onBlur() { focused.value = false; add(text.value) }
</script>

<template>
  <div class="relative min-w-0 flex-1">
    <div class="flex flex-wrap items-center gap-1">
      <span v-for="e in emails" :key="e" class="flex h-6 max-w-full items-center gap-1 rounded-4 bg-surface-gray-2 pl-2 pr-1 text-sm text-ink-gray-8">
        <span class="truncate">{{ e }}</span>
        <button type="button" class="flex rounded-4 p-0.5 hover:bg-surface-gray-4" :aria-label="`Remove ${e}`" @click="emails = emails.filter((x) => x !== e)"><span class="lucide-x size-3"></span></button>
      </span>
      <input ref="input" v-model="text" :aria-label="label" autocomplete="off"
        class="h-6 min-w-8 flex-1 border-none bg-transparent p-0 text-base text-ink-gray-9 focus:outline-none focus:ring-0"
        @keydown="onKey" @focus="focused = true" @blur="onBlur" @input="error = ''; active = 0; chosen = false" />
    </div>
    <div v-if="error" role="alert" class="mt-1 text-sm text-ink-red-6">{{ error }}</div>
    <ul v-if="focused && hits.length" class="absolute left-0 top-full z-10 mt-1 w-80 max-w-full rounded-6 border border-outline-gray-1 bg-surface-base p-1 shadow-xl">
      <li v-for="(c, i) in hits" :key="c.email">
        <button type="button" :class="['w-full rounded-4 px-2 py-1.5 text-left hover:bg-surface-gray-2', i === active && 'bg-surface-gray-2']" @mousedown.prevent="add(c.email)">
          <span class="block text-base">{{ c.name }}</span><span class="block text-sm text-ink-gray-5">{{ c.email }}</span>
        </button>
      </li>
    </ul>
  </div>
</template>
