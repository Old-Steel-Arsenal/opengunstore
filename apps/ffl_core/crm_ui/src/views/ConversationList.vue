<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Badge, Button, Checkbox, Dropdown, TabButtons, Textarea, toast } from 'frappe-ui'
import { app, attempt, boot, crm, me, refreshCounts } from '../api.js'
import { count, waitingLabel, waitingLong } from '../format.js'
import { usePolling } from '../poll.js'

const props = defineProps({ view: String })
const router = useRouter()
const titles = { inbox: 'Inbox', mine: 'My conversations', sell: 'Sell requests', all: 'All conversations' }
const empty = { inbox: 'No conversations waiting', mine: 'No conversations assigned to you', sell: 'No sell requests', all: 'No conversations' }

const status = ref('open')
const who = ref('')
const rows = ref(null)
const more = ref(false)
const problem = ref('')
const selected = ref(new Set())
let asked = 0

const PAGE = 50
const ask = (start, count) => app('conversation_list', { view: props.view, status: status.value, assigned: who.value, start, count })
async function load() {
  const mine = ++asked
  try {
    const page = await ask(0, Math.max(PAGE, rows.value?.length || 0))   // as many as are open now
    if (mine !== asked) return
    rows.value = page.rows
    more.value = page.more
    selected.value = new Set([...selected.value].filter((n) => rows.value.some((r) => r.name === n)))
    problem.value = ''
  } catch (e) {
    if (mine === asked) problem.value = e.message
  }
}
async function loadMore() {
  const mine = ++asked
  await attempt(async () => {
    const page = await ask(rows.value.length, PAGE)
    if (mine !== asked) return
    const have = new Set(rows.value.map((r) => r.name))
    rows.value = [...rows.value, ...page.rows.filter((r) => !have.has(r.name))]
    more.value = page.more
  })
}
function fresh() { rows.value = null; more.value = false; selected.value = new Set(); load() }
watch(() => props.view, () => { status.value = 'open'; who.value = '' ; fresh() }, { immediate: true })
usePolling(load)
const pickStatus = (value) => { status.value = value; fresh() }
const pickWho = (value) => { who.value = value; fresh() }

const allChecked = computed(() => rows.value?.length > 0 && rows.value.every((r) => selected.value.has(r.name)))
const toggleAll = (on) => { selected.value = new Set(on ? rows.value.map((r) => r.name) : []) }
function toggle(name, on) { const s = new Set(selected.value); on ? s.add(name) : s.delete(name); selected.value = s }

const busy = ref(false)
async function give(user, name) {
  busy.value = true
  const names = [...selected.value]
  if (await attempt(() => app('assign', { names, user }), `Assigned ${count(names.length, 'conversation', 'conversations')} to ${user === me.user ? 'you' : name}`)) done()
  busy.value = false
}
async function closeSelected() {
  busy.value = true
  await attempt(async () => {
    const out = await crm('close_deals', { names: [...selected.value] })
    if (out.closed) toast.success(`Closed ${count(out.closed, 'conversation', 'conversations')}`)
    for (const s of out.skipped || []) toast.error(s.reason || `${s.name || s} was not closed`)
    done()
  })
  busy.value = false
}
function done() { selected.value = new Set(); load(); refreshCounts() }
const assignOptions = boot.staff.map((s) => ({ label: s.name, onClick: () => give(s.user, s.name) }))

const statusTabs = [{ label: 'Open', value: 'open' }, { label: 'Closed', value: 'closed' }, { label: 'All', value: 'any' }]
const whoOptions = [{ label: 'Anyone', onClick: () => pickWho('') }, { label: 'Nobody', onClick: () => pickWho('nobody') },
  ...boot.staff.map((s) => ({ label: s.name, onClick: () => pickWho(s.user) }))]
const whoLabel = computed(() => (!who.value ? 'Anyone' : who.value === 'nobody' ? 'Nobody' : boot.staff.find((s) => s.user === who.value).name))
const to = (r) => '/c/' + encodeURIComponent(r.name)
// My note, written in its cell: a click opens it, leaving it saves, Esc drops the change
const noteOn = ref('')
const noteText = ref('')
const noteWas = ref('')
async function editNote(r, event) {
  const cell = event.currentTarget
  noteOn.value = r.name
  noteText.value = noteWas.value = r.my_note
  await nextTick()
  cell.querySelector('textarea')?.focus()
}
function saveNote(r) {
  if (noteOn.value !== r.name) return   // Esc closed it
  const text = noteText.value.trim()
  noteOn.value = ''
  if (text === noteWas.value) return
  attempt(async () => {
    const saved = (await crm('my_note_save', { doctype: 'CRM Deal', name: r.name, text })).text
    for (const row of rows.value || []) if (row.name === r.name) row.my_note = saved
  }, 'Saved')
}
const names = (r) => r.assignees.map((a) => a.name).join(', ')
</script>

<template>
  <div class="flex h-full flex-col">
    <header class="flex flex-wrap items-center gap-2 px-4 py-3 sm:px-6">
      <h1 class="flex-1 text-2xl-semibold">{{ titles[view] }}</h1>
      <template v-if="view === 'all'">
        <TabButtons :model-value="status" :options="statusTabs" @update:model-value="pickStatus" />
        <Dropdown :options="whoOptions"><Button :label="'Assigned: ' + whoLabel" icon-right="lucide-chevron-down" /></Dropdown>
      </template>
    </header>

    <div v-if="selected.size" class="mx-4 mb-2 flex flex-wrap items-center gap-2 rounded-6 bg-surface-gray-2 px-3 py-2 sm:mx-6">
      <span class="text-base-medium">{{ selected.size }} selected</span>
      <div class="flex-1"></div>
      <Button label="Take" :disabled="busy" @click="give(me.user)" />
      <Dropdown :options="assignOptions"><Button label="Assign to" icon-right="lucide-chevron-down" :disabled="busy" /></Dropdown>
      <Button label="Close" :disabled="busy" @click="closeSelected" />
      <Button variant="ghost" icon="lucide-x" tooltip="Clear selection" @click="selected = new Set()" />
    </div>

    <div class="min-h-0 flex-1 overflow-y-auto px-2 pb-6 sm:px-4">
      <div v-if="problem" role="alert" class="mt-24 text-center text-ink-gray-6">{{ problem }} <Button label="Try again" class="ml-2" @click="load" /></div>
      <div v-else-if="!rows" class="mt-24 text-center text-ink-gray-5">Loading…</div>
      <div v-else-if="!rows.length" class="mt-24 text-center text-ink-gray-5">{{ empty[view] }}</div>

      <table v-else class="w-full border-separate border-spacing-0 text-base">
        <thead class="hidden md:table-header-group">
          <tr class="text-left text-sm text-ink-gray-5">
            <th class="w-10 py-2 pl-3"><Checkbox :model-value="allChecked" aria-label="Select all" @update:model-value="toggleAll" /></th>
            <th class="py-2 font-normal">Customer</th>
            <th class="py-2 font-normal">Latest</th>
            <th class="w-20 py-2 font-normal">Waiting</th>
            <th class="w-36 py-2 pr-3 font-normal">Assigned</th>
            <th class="w-48 py-2 pr-3 font-normal">My note</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="c in rows" :key="c.name" :class="['group cursor-pointer', c.unread && 'bg-surface-blue-1']" @click="router.push(to(c))">
            <td class="hidden border-t border-outline-gray-1 py-3 pl-3 align-top md:table-cell" @click.stop>
              <Checkbox :model-value="selected.has(c.name)" :aria-label="'Select ' + c.title" @update:model-value="(v) => toggle(c.name, v)" />
            </td>
            <td class="border-t border-outline-gray-1 py-3 pl-3 pr-3 align-top group-hover:bg-surface-gray-1 md:w-56 md:pl-0">
              <div class="flex items-center gap-2">
                <router-link :to="to(c)" :class="['min-w-0 break-words', c.unread && 'font-semibold']" @click.stop>{{ c.title }}<span v-if="c.unread" class="sr-only"> (unread)</span></router-link>
                <Badge v-if="c.finished" :label="c.status === 'Done' ? 'Closed' : c.status" size="sm" />
              </div>
              <div class="md:hidden">
                <div :class="['mt-1 text-ink-gray-8', c.unread && 'font-semibold']">{{ c.subject }}</div>
                <div class="line-clamp-2 text-ink-gray-6">{{ c.text }}</div>
                <div v-if="c.my_note" class="mt-1 line-clamp-2 whitespace-pre-line text-ink-gray-7"><span class="lucide-sticky-note mr-1 inline-block size-3.5 align-text-bottom" aria-label="My note"></span>{{ c.my_note }}</div>
                <div class="mt-1 flex gap-3 text-sm">
                  <span v-if="c.waiting_since" :class="waitingLong(c.waiting_since) ? 'text-ink-red-7' : 'text-ink-gray-7'">Waiting {{ waitingLabel(c.waiting_since) }}</span>
                  <span class="text-ink-gray-5">{{ names(c) }}</span>
                </div>
              </div>
            </td>
            <td class="hidden border-t border-outline-gray-1 py-3 pr-4 align-top group-hover:bg-surface-gray-1 md:table-cell">
              <div :class="['line-clamp-1 text-ink-gray-8', c.unread && 'font-semibold']">{{ c.subject }}</div>
              <div class="line-clamp-1 text-ink-gray-5">{{ c.text }}</div>
            </td>
            <td class="hidden border-t border-outline-gray-1 py-3 align-top group-hover:bg-surface-gray-1 md:table-cell">
              <span v-if="c.waiting_since" :class="waitingLong(c.waiting_since) ? 'font-medium text-ink-red-7' : 'text-ink-gray-7'">{{ waitingLabel(c.waiting_since) }}</span>
            </td>
            <td class="hidden border-t border-outline-gray-1 py-3 pr-3 align-top group-hover:bg-surface-gray-1 md:table-cell">
              <div v-for="a in c.assignees" :key="a.user" class="break-words">{{ a.name }}</div>
            </td>
            <td class="hidden border-t border-outline-gray-1 py-3 pr-3 align-top group-hover:bg-surface-gray-1 md:table-cell" @click.stop="noteOn !== c.name && editNote(c, $event)">
              <Textarea v-if="noteOn === c.name" v-model="noteText" :rows="3" maxlength="1000" aria-label="My note, only you see it"
                @blur="saveNote(c)" @keydown.esc.stop="noteOn = ''" />
              <button v-else type="button" class="block w-full text-left" :aria-label="c.my_note ? 'Change my note' : 'Add my note'">
                <span v-if="c.my_note" class="line-clamp-2 whitespace-pre-line text-ink-gray-7">{{ c.my_note }}</span>
                <span v-else class="text-ink-gray-4 opacity-0 group-focus-within:opacity-100 group-hover:opacity-100">Add note</span>
              </button>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-if="more && rows" class="mt-4 text-center"><Button label="Load more" @click="loadMore" /></div>
    </div>
  </div>
</template>
