<script setup>
import { computed, nextTick, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Avatar, Badge, Button, Dialog, Dropdown, TabButtons, Textarea, toast } from 'frappe-ui'
import { app, attempt, boot, call, crm, me, prefs, refreshCounts } from '../api.js'
import { addresses, money, timeLabel, waitingLabel } from '../format.js'
import { usePolling } from '../poll.js'
import CustomerCard from '../components/CustomerCard.vue'
import Dialogs from '../components/Dialogs.vue'
import EmailComposer from '../components/EmailComposer.vue'
import EmailMessage from '../components/EmailMessage.vue'
import Files from '../components/Files.vue'
import MemoryCard from '../components/MemoryCard.vue'

// Mounted once per record: the router keys the page by its address.
const props = defineProps({ doctype: String, name: String })
const router = useRouter()
// To the page before; opened from a link there is none, so to the list this person starts on
const back = () => (window.history.state?.back ? router.back() : router.push(prefs.start))
const isDeal = props.doctype === 'CRM Deal'
const record = { doctype: props.doctype, name: props.name }

const conv = ref(null)
const problem = ref('')
const tab = ref('emails')
let asked = 0
async function load() {
  const mine = ++asked
  try {
    const next = await app('conversation', record)
    if (mine !== asked) return
    if (next.moved_to) return router.replace('/c/' + encodeURIComponent(next.moved_to))
    const first = !conv.value
    conv.value = next
    problem.value = ''
    if (first || note.value === noteWas) note.value = noteWas = next.my_note   // not while it is being written
    if (first) { if (!next.mails.length && next.notes.length) tab.value = 'notes' }
  } catch (e) {
    if (mine !== asked) return
    if (!conv.value) problem.value = e.message
  }
}
usePolling(load)

const tabs = computed(() => [
  { label: 'Emails', value: 'emails' },
  { label: ['Notes', conv.value.notes.length || ''].join(' ').trim(), value: 'notes' },
  { label: ['Files', conv.value.files.length || ''].join(' ').trim(), value: 'files' },
])

// ---- mail
const composer = ref(null)
const newestFirst = computed(() => prefs.order === 'newest')
const mails = computed(() => (newestFirst.value ? [...conv.value.mails].reverse() : conv.value.mails))
const thread = ref(null)
async function showNewest() {
  await nextTick()
  if (thread.value) thread.value.scrollTop = newestFirst.value ? 0 : thread.value.scrollHeight
}
async function sent() { await load(); showNewest(); refreshCounts() }
const sendNow = (m) => attempt(async () => { await call('crm.api.email.send_scheduled_email_now', { name: m.name }); await load() }, 'Sent')
const deleting = ref(null)
const deleteScheduled = () => attempt(async () => { await call('crm.api.email.cancel_scheduled_email', { name: deleting.value.name }); deleting.value = null; await load() }, 'Deleted')
async function editScheduled(m) {
  if (composer.value.hasDraft()) return toast.error('Send or discard the email you are writing first')
  await attempt(async () => {
    const d = await call('crm.api.email.cancel_scheduled_email', { name: m.name })
    await composer.value.restore({ from: addresses(d.sender)[0] || '', to: addresses(d.recipients), cc: addresses(d.cc), bcc: addresses(d.bcc), subject: d.subject || '',
      html: d.content || '', attachments: d.attachments, inReplyTo: d.in_reply_to })
    await load()
  })
}

// ---- who has it
const names = computed(() => conv.value.assignees.map((a) => a.name).join(', '))
const isOn = (user) => conv.value.assignees.some((a) => a.user === user)
const setPeople = (action) => attempt(async () => { await action(); await load(); refreshCounts() })
const assignOptions = computed(() => [
  ...boot.staff.map((s) => ({ label: s.name, icon: isOn(s.user) ? 'lucide-check' : 'lucide-user', onClick: () => setPeople(() => (isOn(s.user) ? app('unassign', { name: props.name, user: s.user }) : app('assign', { names: [props.name], user: s.user }))) })),
  ...(conv.value.assignees.length ? [{ label: 'Unassign', icon: 'lucide-user-x', onClick: () => setPeople(() => app('unassign', { name: props.name })) }] : []),
])

// ---- close and reopen; mail that is no conversation: file it, or make one
const reopen = () => attempt(async () => { await app('reopen', { name: props.name }); refreshCounts() })
async function close() {
  const ok = await attempt(() => crm('close_deal', { deal: props.name }))
  if (!ok) return
  refreshCounts()
  toast.success('Closed', { action: { label: 'Undo', onClick: reopen } })
  router.push(prefs.start)
}
const fileOptions = boot.categories.map((c) => ({ label: c, onClick: () => attempt(async () => { await app('file_mail', { lead: props.name, category: c }); await load(); refreshCounts() }, 'Filed') }))
const convert = (user) => attempt(async () => { const deal = await app('make_conversation', { lead: props.name, user }); refreshCounts(); router.replace('/c/' + encodeURIComponent(deal)) })
const convertOptions = boot.staff.map((s) => ({ label: s.name, onClick: () => convert(s.user) }))

// ---- the store's side: the customer, their guns and orders
const dialogs = ref(null)
const summary = ref(null)
const matches = ref([])
const loadSummary = () => (isDeal && boot.pos_link ? crm('deal_customer_summary', { deal: props.name }).then((s) => (summary.value = s)).catch(() => {}) : null)   // a card less; the mail is what matters
const guns = ref([]) // the matched ones that can be held
const loadMatches = () => crm('matches_card', record).then((m) => { matches.value = m.rows; guns.value = m.guns }).catch(() => {})   // as above
const refreshCards = () => { loadSummary(); loadMatches() }
const openOrder = () => dialogs.value.withCustomer(async () => { window.location.href = (await crm('open_deal_order', { deal: props.name })).route })
const orderActions = computed(() => (!isDeal || !boot.pos_link || conv.value.sell || conv.value.finished || !conv.value.can_write ? [] : [
  { label: 'Open order', icon: 'lucide-shopping-cart', onClick: openOrder },
  { label: 'Hold guns', icon: 'lucide-lock', onClick: () => dialogs.value.hold() },
  { label: 'Add want', icon: 'lucide-bookmark-plus', onClick: () => dialogs.value.addWant() },
]))

// ---- a gun offered to the store
const stages = [['new', 'New'], ['offered', 'Offered'], ['accepted', 'Accepted'], ['received', 'Received']]
const stageAt = computed(() => stages.findIndex(([s]) => s === conv.value.sell.stage))
const accepted = () => attempt(async () => { await crm('sell_offer_accepted', { deal: props.name }); await load() })
const receive = () => dialogs.value.withCustomer(async () => {
  await crm('sell_gun_intake', { deal: props.name })
  window.location.href = '/app/point-of-sale?ffl_crm_deal=' + encodeURIComponent(props.name)
}, 'Who is the seller?')
async function offered(amount) {
  await load()
  tab.value = 'emails'
  composer.value.insertText(`Hi ${conv.value.first_name || conv.value.title},\n\nThank you for the details. We can offer ${amount} for your ${conv.value.sell.gun || 'gun'}.\n\n${me.name}\n${boot.store}`)
}

// ---- notes and tasks
const newNote = ref('')
const adding = ref(false)
async function addNote() {
  adding.value = true
  if (await attempt(() => crm('notes_add', { ...record, text: newNote.value.trim() }))) { newNote.value = ''; await load() }
  adding.value = false
}
const note = ref('')
let noteWas = '' // as the server last had it
const saveMyNote = () => { if (note.value.trim() !== noteWas.trim()) attempt(async () => { note.value = noteWas = (await crm('my_note_save', { ...record, text: note.value })).text }, 'Saved') }
const finish = (t) => attempt(async () => { await app('finish_task', { task: t.name }); await load() })

const panelOpen = ref(false) // customer panel on narrow screens
const moreActions = computed(() => [...orderActions.value, { label: 'Customer', icon: 'lucide-user', onClick: () => (panelOpen.value = true) }])
load()
refreshCards()
const heading = 'mb-2 text-sm-medium uppercase tracking-wide text-ink-gray-5'
</script>

<template>
  <div v-if="problem" role="alert" class="p-10 text-center text-ink-gray-6">{{ problem }} <router-link to="/" class="underline">Back</router-link></div>
  <div v-else-if="!conv" class="p-10 text-center text-ink-gray-5">Loading…</div>

  <div v-else class="flex h-full flex-col">
    <header class="flex flex-wrap items-center gap-2 border-b border-outline-gray-1 px-4 py-3 sm:px-6">
      <Button variant="ghost" icon="lucide-arrow-left" aria-label="Back" @click="back" />
      <div class="min-w-0 flex-1 basis-[calc(100%-3rem)] sm:basis-0">
        <div class="truncate text-sm text-ink-gray-5">{{ conv.subject }}</div>
        <div class="flex flex-wrap items-center gap-2">
          <h1 class="truncate text-2xl-semibold">{{ conv.title }}</h1>
          <Badge v-if="conv.sell" label="Sell request" theme="violet" />
          <Badge v-if="conv.finished || conv.done" :label="conv.done ? 'Closed' : conv.status" />
          <Badge v-if="conv.waiting_since" :label="'Waiting ' + waitingLabel(conv.waiting_since)" theme="red" />
        </div>
      </div>

      <template v-if="isDeal">
        <Dropdown v-if="conv.can_write" :options="assignOptions" align="end">
          <Button>
            <template #prefix><Avatar v-if="conv.assignees.length" :label="names" size="xs" /></template>
            <span class="block max-w-48 truncate">{{ names || 'Assign' }}</span>
          </Button>
        </Dropdown>
        <div class="hidden items-center gap-2 md:flex"><Button v-for="a in orderActions" :key="a.label" :label="a.label" :icon-left="a.icon" @click="a.onClick" /></div>
      </template>
      <template v-else-if="conv.can_write">
        <Dropdown :options="fileOptions" align="end"><Button :label="conv.category || 'Not a customer'" icon-right="lucide-chevron-down" /></Dropdown>
        <Dropdown :options="convertOptions" align="end"><Button variant="solid" label="Make conversation" icon-right="lucide-chevron-down" /></Dropdown>
      </template>
      <div class="md:hidden"><Dropdown align="end" :options="moreActions"><Button icon="lucide-ellipsis" aria-label="More actions" /></Dropdown></div>
      <template v-if="isDeal && conv.can_write">
        <Button v-if="conv.done" variant="solid" label="Reopen" @click="reopen().then(load)" />
        <Button v-else-if="!conv.finished" variant="solid" label="Close" @click="close" />
      </template>
      <Button variant="ghost" icon="lucide-panel-right" aria-label="Customer panel" class="hidden md:inline-flex xl:hidden" @click="panelOpen = !panelOpen" />
    </header>

    <div class="flex min-h-0 flex-1">
      <section class="flex min-w-0 flex-1 flex-col">
        <div class="border-b border-outline-gray-1 px-4 py-2 sm:px-6"><TabButtons v-model="tab" :options="tabs" /></div>

        <div v-if="conv.sell && tab === 'emails'" class="flex flex-wrap items-center gap-3 border-b border-outline-gray-1 px-4 py-3 text-base sm:px-6">
          <div class="w-full min-w-0">
            <div class="text-base-medium">{{ conv.sell.gun || 'Gun offered' }}<span v-if="conv.sell.offer"> · {{ money(conv.sell.offer) }}</span></div>
            <div class="text-sm text-ink-gray-6">{{ conv.sell.details.map((d) => `${d.label}: ${d.value}`).join(' · ') }}</div>
            <div v-if="conv.sell.photos.length" class="mt-2 flex gap-2 overflow-x-auto">
              <a v-for="(p, i) in conv.sell.photos" :key="p.url" :href="p.url" target="_blank" rel="noopener noreferrer" class="shrink-0">
                <img v-if="p.copied" :src="p.url" :alt="`Photo ${i + 1}`" class="size-16 rounded-5 object-cover" /><span v-else class="underline">Photo {{ i + 1 }}</span>
              </a>
            </div>
          </div>
          <div class="mr-auto flex items-center gap-1 text-sm"><span v-for="([, label], i) in stages" :key="label" :class="['rounded-full px-2 py-0.5', stageAt >= i ? 'bg-surface-violet-2 text-ink-violet-7' : 'text-ink-gray-4']">{{ label }}</span></div>
          <template v-if="boot.pos_link && conv.can_write && !conv.finished">
            <Button v-if="stageAt < 2" :variant="stageAt ? 'subtle' : 'solid'" :label="stageAt ? 'Change offer' : 'Make offer'" @click="dialogs.makeOffer(conv.sell.offer)" />
            <Button v-if="stageAt === 1" variant="solid" label="Seller accepted" @click="accepted" />
            <Button v-if="stageAt < 3" :variant="stageAt === 2 ? 'solid' : 'subtle'" label="Receive gun" @click="receive" />
          </template>
        </div>

        <div v-show="tab === 'emails'" ref="thread" class="min-h-0 flex-1 overflow-y-auto bg-surface-gray-1 px-4 py-5 sm:px-6">
          <div class="mx-auto flex max-w-4xl flex-col gap-3">
            <EmailMessage v-for="m in mails" :key="m.name" :mail="m" :can-write="conv.can_write"
              @reply="composer.reply(m)" @reply-all="composer.reply(m, true)" @send-now="sendNow(m)" @edit="editScheduled(m)" @delete="deleting = m" />
            <div v-if="!mails.length" class="py-10 text-center text-ink-gray-5">No emails</div>
          </div>
        </div>

        <div v-if="tab === 'notes'" class="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6">
          <div class="mx-auto flex max-w-3xl flex-col gap-3">
            <div v-if="conv.can_write" class="flex items-start gap-2">
              <Textarea v-model="newNote" :rows="2" aria-label="New note" class="flex-1" />
              <Button label="Add" variant="solid" :loading="adding" :disabled="!newNote.trim()" @click="addNote" />
            </div>
            <div v-if="!conv.notes.length" class="py-10 text-center text-ink-gray-5">No notes</div>
            <div v-for="n in conv.notes" :key="n.name" class="rounded-6 border border-outline-gray-1 p-3">
              <div class="mb-1 flex items-center gap-2 text-sm text-ink-gray-5"><Avatar :label="n.by" size="xs" />{{ n.by }} · {{ timeLabel(n.at) }}<span v-if="n.pinned" class="lucide-pin size-3.5" aria-label="Pinned"></span></div>
              <div class="whitespace-pre-line break-words text-p-base">{{ n.text }}</div>
            </div>
          </div>
        </div>
        <div v-else-if="tab === 'files'" class="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6">
          <Files :files="conv.files" />
          <div v-if="!conv.files.length" class="py-10 text-center text-ink-gray-5">No files</div>
        </div>

        <EmailComposer v-if="conv.can_write" v-show="tab === 'emails'" ref="composer" :conversation="conv" @sent="sent" />
      </section>

      <div v-if="panelOpen" class="fixed inset-0 z-30 bg-black/30 xl:hidden" @click="panelOpen = false"></div>
      <aside :class="['w-80 max-w-full shrink-0 flex-col gap-6 overflow-y-auto border-l border-outline-gray-1 bg-surface-base p-5', panelOpen ? 'fixed inset-y-0 right-0 z-30 flex shadow-xl xl:static xl:shadow-none' : 'hidden xl:flex']" aria-label="Customer">
        <div class="flex items-start gap-3">
          <Avatar :label="conv.person" size="lg" />
          <div class="min-w-0 flex-1">
            <component :is="conv.contact ? 'router-link' : 'div'" :to="conv.contact ? '/customers/' + encodeURIComponent(conv.contact) : undefined" class="break-words text-lg-medium">{{ conv.person }}</component>
            <div class="break-all text-sm text-ink-gray-6">{{ conv.email }}</div>
            <a v-if="conv.phone" :href="'tel:' + conv.phone" class="text-sm text-ink-gray-6">{{ conv.phone }}</a>
          </div>
          <Button variant="ghost" icon="lucide-x" aria-label="Close panel" class="xl:hidden" @click="panelOpen = false" />
        </div>

        <section v-if="conv.tasks.length">
          <h2 :class="heading">Tasks</h2>
          <div v-for="t in conv.tasks" :key="t.name" class="flex items-start gap-2 py-1 text-base">
            <div class="min-w-0 flex-1">{{ t.title }}<div class="text-sm text-ink-gray-5">{{ [t.due && timeLabel(t.due), t.assigned_to].filter(Boolean).join(' · ') }}</div></div>
            <Button size="sm" label="Done" @click="finish(t)" />
          </div>
        </section>

        <MemoryCard v-bind="record" @changed="loadMatches" />

        <section v-if="matches.length">
          <h2 :class="heading">Matches</h2>
          <div v-for="m in matches" :key="m.item" class="flex items-start justify-between gap-3 py-1.5 text-base"><span class="min-w-0">{{ m.name }}</span><span class="shrink-0 text-base-medium">{{ m.price }}</span></div>
          <Button v-if="guns.length && orderActions.length" size="sm" class="mt-2" label="Hold" icon-left="lucide-lock" @click="dialogs.hold(guns[0].serial)" />
        </section>

        <section v-if="summary">
          <h2 :class="heading">Store</h2>
          <CustomerCard v-if="summary.customer" :card="summary" />
          <Button v-else-if="conv.can_write" size="sm" :label="summary.matches.length ? 'Link customer' : 'Create customer'" icon-left="lucide-user-plus" @click="dialogs.withCustomer(refreshCards, 'Who is this?')" />
        </section>

        <section>
          <h2 :class="heading">My note</h2>
          <Textarea v-model="note" :rows="3" aria-label="My note, only you see it" @blur="saveMyNote" />
        </section>
      </aside>
    </div>

    <Dialogs v-if="isDeal" ref="dialogs" :deal="name" @changed="refreshCards" @offered="offered" />
    <Dialog :open="!!deleting" title="Delete scheduled email?" size="sm" @update:open="(v) => { if (!v) deleting = null }">
      <template #actions><div class="flex justify-end gap-2"><Button label="Cancel" @click="deleting = null" /><Button variant="solid" theme="red" label="Delete" @click="deleteScheduled" /></div></template>
    </Dialog>
  </div>
</template>
