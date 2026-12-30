<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Badge, Button, Dialog, Dropdown, TabButtons, Textarea, toast } from 'frappe-ui'
import { app, attempt, boot, call, crm, me, prefs, refreshCounts } from '../api.js'
import { addresses, money, timeLabel, waitingLabel, waitingLong } from '../format.js'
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
    markRead()
  } catch (e) {
    if (mine !== asked) return
    if (!conv.value) problem.value = e.message
  }
}
usePolling(load)
// Read once its reader is on the page with the messages in front of them, not while it is open beside other work
function markRead() {
  const c = conv.value
  if (!c?.unread_to || !document.hasFocus() || tab.value !== (c.mails.length ? 'emails' : 'notes')) return
  const to = c.unread_to
  c.unread_to = null
  app('mark_read', { name: props.name, read_to: to }).catch(() => {})   // the next minute asks again
}
watch(tab, markRead)
onMounted(() => window.addEventListener('focus', markRead))
onBeforeUnmount(() => window.removeEventListener('focus', markRead))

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
async function close(onlyMe = false) {
  let stage
  if (!(await attempt(async () => { stage = await crm('close_deal', { deal: props.name, only_me: onlyMe }) }))) return
  refreshCounts()
  if (stage === 'Done') toast.success('Closed', { action: { label: 'Undo', onClick: reopen } })
  else toast.success('You were removed')
  router.push(prefs.start)
}
const shared = computed(() => isOn(me.user) && conv.value.assignees.length > 1)
const closeOptions = [{ label: 'Close for everyone', onClick: () => close() }, { label: 'Only remove me', onClick: () => close(true) }]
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
  { label: 'Open order', onClick: openOrder },
  { label: 'Hold guns', onClick: () => dialogs.value.hold() },
  { label: 'Add want', onClick: () => dialogs.value.addWant() },
]))

// ---- a gun offered to the store
const stages = ['new', 'offered', 'accepted', 'received']
const stageAt = computed(() => stages.indexOf(conv.value.sell.stage))
const buying = computed(() => boot.pos_link && conv.value.sell && conv.value.can_write && !conv.value.finished && stageAt.value < 3)
// One black button: the next step on this record, or Reply where there is none, until a reply is being written.
const step = (next) => (next && !composer.value?.writing ? 'solid' : 'subtle')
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
const moreActions = computed(() => [...orderActions.value, { label: 'Customer', onClick: () => (panelOpen.value = true) }])
load()
refreshCards()
const heading = 'mb-2 text-base-medium'
</script>

<template>
  <div v-if="problem" role="alert" class="p-10 text-center text-ink-gray-6">{{ problem }} <router-link to="/" class="underline">Back</router-link></div>
  <div v-else-if="!conv" class="p-10 text-center text-ink-gray-5">Loading…</div>

  <div v-else class="flex h-full flex-col">
    <header class="flex flex-wrap items-center gap-2 border-b border-outline-gray-1 px-4 py-3 sm:px-6">
      <Button variant="ghost" icon="lucide-arrow-left" tooltip="Back" @click="back" />
      <div class="flex min-w-0 flex-1 basis-[calc(100%-3rem)] flex-wrap items-center gap-2 sm:basis-0">
        <h1 class="min-w-0 break-words text-2xl-semibold">{{ conv.title }}</h1>
        <Badge v-if="conv.finished || conv.done" :label="conv.done ? 'Closed' : conv.status" />
        <Badge v-if="conv.waiting_since && !conv.category" :label="'Waiting ' + waitingLabel(conv.waiting_since)" :theme="waitingLong(conv.waiting_since) ? 'red' : 'gray'" />
      </div>

      <template v-if="isDeal">
        <Dropdown v-if="conv.can_write" :options="assignOptions" align="end">
          <Button :label="names ? 'Assigned: ' + names : 'Assign'" :title="names" class="max-w-60" icon-right="lucide-chevron-down" />
        </Dropdown>
        <div class="hidden items-center gap-2 md:flex"><Button v-for="a in orderActions" :key="a.label" :label="a.label" @click="a.onClick" /></div>
      </template>
      <template v-else-if="conv.can_write">
        <Dropdown :options="fileOptions" align="end"><Button :label="conv.category || 'Not a customer'" icon-right="lucide-chevron-down" /></Dropdown>
        <Dropdown :options="convertOptions" align="end"><Button :variant="step(true)" label="Make conversation" icon-right="lucide-chevron-down" /></Dropdown>
      </template>
      <div class="md:hidden"><Dropdown align="end" :options="moreActions"><Button icon="lucide-ellipsis" tooltip="More actions" /></Dropdown></div>
      <template v-if="isDeal && conv.can_write">
        <Button v-if="conv.done" label="Reopen" @click="reopen().then(load)" />
        <Dropdown v-else-if="!conv.finished && shared" :options="closeOptions" align="end"><Button label="Close" icon-right="lucide-chevron-down" /></Dropdown>
        <Button v-else-if="!conv.finished" label="Close" @click="close()" />
      </template>
      <Button variant="ghost" icon="lucide-panel-right" tooltip="Customer panel" class="hidden md:inline-flex xl:hidden" @click="panelOpen = !panelOpen" />
    </header>

    <div class="flex min-h-0 flex-1">
      <section class="flex min-w-0 flex-1 flex-col">
        <div class="border-b border-outline-gray-1 px-4 py-2 sm:px-6"><TabButtons v-model="tab" :options="tabs" /></div>

        <div v-if="conv.sell && tab === 'emails'" class="flex flex-wrap items-center gap-3 border-b border-outline-gray-1 px-4 py-3 text-base sm:px-6">
          <div class="min-w-0 flex-1 basis-80">
            <div class="flex flex-wrap items-center gap-2 text-base-medium">{{ conv.sell.gun || 'Gun offered' }}<span v-if="conv.sell.offer">{{ money(conv.sell.offer) }}</span><Badge class="capitalize" :label="conv.sell.stage" /></div>
            <div class="mt-1 text-sm text-ink-gray-6"><span v-for="d in conv.sell.details" :key="d.label" class="mr-3 inline-block"><span class="text-ink-gray-5">{{ d.label }}: </span>{{ d.value }}</span></div>
            <div v-if="conv.sell.photos.length" class="mt-2 flex gap-2 overflow-x-auto">
              <a v-for="(p, i) in conv.sell.photos" :key="p.url" :href="p.url" target="_blank" rel="noopener noreferrer" class="shrink-0">
                <img v-if="p.copied" :src="p.url" :alt="`Photo ${i + 1}`" class="size-16 rounded-5 object-cover" /><span v-else class="underline">Photo {{ i + 1 }}</span>
              </a>
            </div>
          </div>
          <template v-if="buying">
            <Button v-if="stageAt < 2" :variant="step(!stageAt)" :label="stageAt ? 'Change offer' : 'Make offer'" @click="dialogs.makeOffer(conv.sell.offer)" />
            <Button v-if="stageAt === 1" :variant="step(true)" label="Seller accepted" @click="accepted" />
            <Button :variant="step(stageAt === 2)" label="Receive gun" @click="receive" />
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
              <div class="mb-1 flex items-center gap-2 text-sm text-ink-gray-5"><span class="text-ink-gray-8">{{ n.by }}</span>{{ timeLabel(n.at) }}<span v-if="n.pinned">Pinned</span></div>
              <div class="whitespace-pre-line break-words text-p-base">{{ n.text }}</div>
            </div>
          </div>
        </div>
        <div v-else-if="tab === 'files'" class="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6">
          <Files :files="conv.files" />
          <div v-if="!conv.files.length" class="py-10 text-center text-ink-gray-5">No files</div>
        </div>

        <EmailComposer v-if="conv.can_write" v-show="tab === 'emails'" ref="composer" :conversation="conv" :primary="isDeal && !buying" @sent="sent" />
      </section>

      <div v-if="panelOpen" class="fixed inset-0 z-30 bg-black/30 xl:hidden" @click="panelOpen = false"></div>
      <aside :class="['w-80 max-w-full shrink-0 flex-col gap-6 overflow-y-auto border-l border-outline-gray-1 bg-surface-base p-5', panelOpen ? 'fixed inset-y-0 right-0 z-30 flex shadow-xl xl:static xl:shadow-none' : 'hidden xl:flex']" aria-label="Customer">
        <div class="flex items-start gap-3">
          <div class="min-w-0 flex-1">
            <component :is="conv.contact ? 'router-link' : 'div'" :to="conv.contact ? '/customers/' + encodeURIComponent(conv.contact) : undefined" :class="['break-words text-lg-medium', conv.contact && 'hover:underline']">{{ conv.person }}</component>
            <div class="break-all text-sm text-ink-gray-6">{{ conv.email }}</div>
            <a v-if="conv.phone" :href="'tel:' + conv.phone" class="text-sm text-ink-gray-6">{{ conv.phone }}</a>
          </div>
          <Button variant="ghost" icon="lucide-x" tooltip="Close" class="xl:hidden" @click="panelOpen = false" />
        </div>

        <section v-if="conv.tasks.length">
          <h2 :class="heading">Tasks</h2>
          <div v-for="t in conv.tasks" :key="t.name" class="flex items-start gap-2 py-1 text-base">
            <div class="min-w-0 flex-1">{{ t.title }}<div class="text-sm text-ink-gray-5">{{ [t.due && timeLabel(t.due), t.assigned_to].filter(Boolean).join(', ') }}</div></div>
            <Button size="sm" label="Done" @click="finish(t)" />
          </div>
        </section>

        <MemoryCard v-bind="record" @changed="loadMatches" />

        <section v-if="matches.length">
          <h2 :class="heading">Matches</h2>
          <div v-for="m in matches" :key="m.item" class="flex items-start justify-between gap-3 py-1.5 text-base"><span class="min-w-0">{{ m.name }}</span><span class="shrink-0 text-base-medium">{{ m.price }}</span></div>
          <Button v-if="guns.length && orderActions.length" size="sm" class="mt-2" label="Hold" @click="dialogs.hold(guns[0].serial)" />
        </section>

        <section v-if="summary">
          <h2 :class="heading">Store</h2>
          <CustomerCard v-if="summary.customer" :card="summary" />
          <Button v-else-if="conv.can_write" size="sm" :label="summary.matches.length ? 'Link customer' : 'Create customer'" @click="dialogs.withCustomer(refreshCards, 'Who is this?')" />
        </section>

        <section>
          <h2 :class="heading">My note</h2>
          <Textarea v-model="note" :rows="3" aria-label="My note, only you see it" @blur="saveMyNote" />
        </section>
      </aside>
    </div>

    <Dialogs v-if="isDeal" ref="dialogs" :deal="name" @changed="refreshCards" @offered="offered" />
    <Dialog :open="!!deleting" title="Delete scheduled email?" :message="deleting && `${deleting.subject}, to ${addresses(deleting.to).join(', ')}, ${timeLabel(deleting.at)}`" size="sm" @update:open="(v) => { if (!v) deleting = null }">
      <template #actions><div class="flex justify-end gap-2"><Button label="Cancel" @click="deleting = null" /><Button variant="solid" theme="red" label="Delete" @click="deleteScheduled" /></div></template>
    </Dialog>
  </div>
</template>
