<script setup>
import { computed, ref } from 'vue'
import { Avatar, Button, Dialog, FormControl, Select, Switch, TextInput, Textarea } from 'frappe-ui'
import { Editor, EditorContent, EditorFixedMenu, RichTextKit, commentToolbar } from 'frappe-ui/editor'
import SettingRow from '../components/SettingRow.vue'
import { app, attempt, boot, call, crm, prefs, savePrefs } from '../api.js'
import { clean } from '../mail.js'

const props = defineProps({ tab: String })
const tabs = [
  { id: 'me', label: 'My settings', icon: 'lucide-user' },
  ...(boot.can_manage ? [
    { id: 'store', label: 'Store', icon: 'lucide-store' },
    { id: 'assign', label: 'Who handles what', icon: 'lucide-users-round' },
    { id: 'mail', label: 'Mail', icon: 'lucide-mail' },
  ] : []),
  ...(boot.can_write_templates ? [{ id: 'templates', label: 'Email templates', icon: 'lucide-layout-template' }] : []),
]
const current = computed(() => tabs.find((t) => t.id === props.tab) || tabs[0])

// ---- the store's settings: changed here, saved together
const values = ref(null)
const collectors = ref([])
const locked = ref([]) // what only a System Manager may change
const saved = ref('')
const problem = ref('')
function take(s) { values.value = s.values; collectors.value = s.collectors; locked.value = s.locked; saved.value = JSON.stringify(s.values) }
if (boot.can_manage) app('settings').then(take).catch((e) => (problem.value = e.message))
const changed = computed(() => values.value && JSON.stringify(values.value) !== saved.value)
const saving = ref(false)
async function save() {
  saving.value = true
  await attempt(async () => {
    const before = JSON.parse(saved.value)
    const diff = Object.fromEntries(Object.entries(values.value).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(before[k])))
    take(await app('save_settings', { values: diff }))
  }, 'Saved')
  saving.value = false
}
const fixed = computed(() => locked.value.includes('team_addresses'))
const check = (field) => ({ modelValue: !!values.value[field], 'onUpdate:modelValue': (on) => (values.value[field] = on ? 1 : 0) })

const staffOptions = boot.staff.map((s) => ({ label: s.name, value: s.user }))
// A row whose person left the list still shows, by address.
const people = (user) => (!user || staffOptions.some((o) => o.value === user) ? staffOptions : [...staffOptions, { label: user, value: user }])

// ---- try on a mail: who the AI would give it to
const tryOpen = ref(false)
const received = ref([])
const tryId = ref('')
const tried = ref(null)
const trying = ref(false)
function openTry() {
  tried.value = null
  tryOpen.value = true
  attempt(async () => {
    const rows = await call('frappe.client.get_list', { doctype: 'Communication', filters: { sent_or_received: 'Received', communication_medium: 'Email', reference_doctype: ['in', ['CRM Deal', 'CRM Lead']] },
      fields: ['name', 'subject', 'sender'], order_by: 'communication_date desc', limit_page_length: 50 })
    received.value = rows.map((r) => ({ label: `${r.sender}: ${r.subject}`, value: r.name }))
    tryId.value = rows[0]?.name || ''
  })
}
async function tryMail() {
  trying.value = true
  tried.value = null
  await attempt(async () => { tried.value = await crm('try_mail_route', { communication: tryId.value, staff: values.value.crm_mail_handlers }) })
  trying.value = false
}

// ---- templates
const templates = ref(null)
const loadTemplates = () => call('frappe.client.get_list', { doctype: 'Email Template', filters: { reference_doctype: 'CRM Deal' }, fields: ['name', 'subject', 'response', 'response_html', 'use_html'], order_by: 'name asc', limit_page_length: 0 }).then((t) => (templates.value = t))
if (boot.can_write_templates) loadTemplates().catch(() => (templates.value = []))
const templateOpen = ref(false)
const editing = ref(null) // the template being changed, null for a new one
const form = ref({ name: '', subject: '', html: '' })
const extensions = [RichTextKit.configure({ heading: { levels: [2, 3, 4] } })]
function openTemplate(t) {
  editing.value = t
  // A template kept as HTML is edited as HTML: the text editor would drop its layout.
  form.value = t ? { name: t.name, subject: t.subject, raw: !!t.use_html, html: t.use_html ? t.response_html || '' : clean(t.response || '') } : { name: '', subject: '', html: '<p>Hi {{ first_name }},</p><p></p>' }
  templateOpen.value = true
}
const savingTemplate = ref(false)
async function saveTemplate() {
  savingTemplate.value = true
  const { subject, html, raw } = form.value
  const fields = raw ? { subject, response_html: html } : { subject, response: html }
  const ok = await attempt(async () => {
    if (editing.value) await call('frappe.client.set_value', { doctype: 'Email Template', name: editing.value.name, fieldname: fields })
    else await call('frappe.client.insert', { doc: { doctype: 'Email Template', name: form.value.name.trim(), reference_doctype: 'CRM Deal', enabled: 1, ...fields } })
    await loadTemplates()
  }, 'Template saved')
  if (ok) templateOpen.value = false
  savingTemplate.value = false
}
const deleteOpen = ref(false)
async function deleteTemplate() {
  if (await attempt(async () => { await call('frappe.client.delete', { doctype: 'Email Template', name: editing.value.name }); await loadTemplates() }, 'Template deleted')) { deleteOpen.value = false; templateOpen.value = false }
}
const recipients = computed(() => new Set((values.value?.crm_digest_recipients || '').split(/[\s,;]+/).filter(Boolean)))
</script>

<template>
  <div class="flex h-full flex-col md:flex-row">
    <nav aria-label="Settings" class="flex shrink-0 gap-1 overflow-x-auto border-b border-outline-gray-1 p-2 md:w-56 md:flex-col md:border-b-0 md:border-r md:p-3">
      <h1 class="hidden px-2.5 pb-3 pt-1 text-2xl-semibold md:block">Settings</h1>
      <router-link v-for="t in tabs" :key="t.id" :to="'/settings/' + t.id" :aria-current="t === current ? 'page' : undefined"
        :class="['flex h-9 shrink-0 items-center gap-2.5 whitespace-nowrap rounded-5 px-2.5 text-base', t === current ? 'bg-surface-gray-3 text-ink-gray-9' : 'text-ink-gray-7 hover:bg-surface-gray-2']"><span :class="[t.icon, 'size-4']"></span>{{ t.label }}</router-link>
    </nav>

    <div class="min-h-0 flex-1 overflow-y-auto">
      <div class="mx-auto max-w-3xl px-4 py-5 sm:px-8 sm:py-6">
        <div class="mb-3 flex min-h-8 items-center justify-between gap-3">
          <h2 class="flex-1 text-xl-semibold">{{ current.label }}</h2>
          <Button v-if="current.id === 'assign'" label="Try on a mail" icon-left="lucide-flask-conical" :disabled="!values" @click="openTry" />
          <Button v-if="current.id === 'templates'" variant="solid" label="New" icon-left="lucide-plus" @click="openTemplate(null)" />
          <Button v-else-if="current.id !== 'me'" variant="solid" label="Save" :disabled="!changed" :loading="saving" @click="save" />
        </div>

        <div v-if="current.id === 'me'">
          <SettingRow label="Start page"><Select :model-value="prefs.start" aria-label="Start page" class="w-48" :options="[{ label: 'Inbox', value: '/inbox' }, { label: 'My conversations', value: '/mine' }]" @update:model-value="(start) => savePrefs({ start })" /></SettingRow>
          <SettingRow label="Email order"><Select :model-value="prefs.order" aria-label="Email order" class="w-48" :options="[{ label: 'Newest first', value: 'newest' }, { label: 'Oldest first', value: 'oldest' }]" @update:model-value="(order) => savePrefs({ order })" /></SettingRow>
          <SettingRow label="Theme"><Select :model-value="prefs.theme" aria-label="Theme" class="w-48" :options="[{ label: 'Light', value: 'light' }, { label: 'Dark', value: 'dark' }]" @update:model-value="(theme) => savePrefs({ theme })" /></SettingRow>
          <SettingRow label="Open links in"><Select :model-value="prefs.version" aria-label="Open links in" class="w-48" :options="[{ label: 'New CRM', value: 'new' }, { label: 'Old CRM', value: 'old' }]" @update:model-value="(version) => savePrefs({ version })" /></SettingRow>
        </div>

        <template v-else-if="current.id === 'templates'">
          <button v-for="t in templates || []" :key="t.name" type="button" class="flex w-full items-center gap-3 border-b border-outline-gray-1 px-1 py-3.5 text-left hover:bg-surface-gray-1" @click="openTemplate(t)">
            <span class="min-w-0 flex-1 truncate text-base">{{ t.name }}</span><span class="lucide-chevron-right size-4 text-ink-gray-5"></span>
          </button>
          <div v-if="templates && !templates.length" class="py-10 text-center text-ink-gray-5">No templates</div>
        </template>

        <div v-else-if="!values" class="py-10 text-center text-ink-gray-5">{{ problem || 'Loading…' }}</div>

        <div v-else-if="current.id === 'store'">
          <SettingRow label="New CRM"><Select v-model="values.crm_version" aria-label="New CRM" class="w-48" :options="['Off', 'On request', 'On by default']" /></SettingRow>
          <SettingRow label="Link deals to POS orders"><Switch v-bind="check('crm_pos_link')" aria-label="Link deals to POS orders" /></SettingRow>
          <SettingRow v-if="values.crm_pos_link" label="Hold guns for deals"><Switch v-bind="check('crm_deal_holds')" aria-label="Hold guns for deals" /></SettingRow>
          <SettingRow label="Draft replies as mail arrives"><Switch v-bind="check('crm_draft_on_arrival')" aria-label="Draft replies as mail arrives" /></SettingRow>
          <SettingRow label="Add wants from customer memory"><Switch v-bind="check('crm_wants_from_memory')" aria-label="Add wants from customer memory" /></SettingRow>
          <SettingRow label="Daily reply list"><Switch v-bind="check('crm_daily_digest')" aria-label="Daily reply list" /></SettingRow>
          <FormControl v-if="values.crm_daily_digest" v-model="values.crm_digest_recipients" class="py-3.5" type="textarea" :rows="3" :label="`Send it to everyone at (${recipients.size})`" />
        </div>

        <div v-else-if="current.id === 'assign'">
          <div v-for="(h, i) in values.crm_mail_handlers" :key="i" class="flex flex-wrap items-start gap-2 border-b border-outline-gray-1 py-3">
            <Select v-model="h.user" aria-label="Employee" class="w-44" :options="people(h.user)" />
            <Textarea v-model="h.handles" :rows="2" aria-label="Handles" class="min-w-52 flex-1" />
            <Button variant="ghost" icon="lucide-x" aria-label="Remove" @click="values.crm_mail_handlers.splice(i, 1)" />
          </div>
          <Button class="my-3" label="Add employee" icon-left="lucide-plus" @click="values.crm_mail_handlers.push({ user: '', handles: '' })" />
          <SettingRow label="Unclaimed mail goes to"><Select v-model="values.crm_default_assignee" aria-label="Unclaimed mail goes to" class="w-48" :options="people(values.crm_default_assignee)" /></SettingRow>
        </div>

        <div v-else class="flex flex-col gap-7">
          <section>
            <h3 class="mb-2 text-base-medium">Team addresses</h3>
            <div v-for="(a, i) in values.team_addresses" :key="i" class="mb-2 flex flex-wrap gap-2">
              <TextInput v-model="a.address" type="email" aria-label="Address" class="min-w-52 flex-1" :disabled="fixed" />
              <Select v-model="a.address_type" aria-label="Type" class="w-28" :disabled="fixed" :options="['Mailbox', 'Group']" />
              <Select v-model="a.collector" aria-label="Collected by" class="w-48" :disabled="fixed" :options="collectors" />
              <Button v-if="!fixed" variant="ghost" icon="lucide-x" :aria-label="`Remove ${a.address}`" @click="values.team_addresses.splice(i, 1)" />
            </div>
            <Button v-if="!fixed" label="Add address" icon-left="lucide-plus" @click="values.team_addresses.push({ address: '', address_type: 'Group', collector: collectors[0] || '', assignment: 'Pool' })" />
            <FormControl v-model="values.primary_team_address" class="mt-4" type="email" label="Reply-To for staff mail" :disabled="locked.includes('primary_team_address')" />
          </section>
          <section>
            <h3 class="mb-2 text-base-medium">Category rules</h3>
            <div v-for="(r, i) in values.category_rules" :key="i" class="mb-2 flex gap-2">
              <TextInput v-model="r.domain" aria-label="Domain" class="min-w-0 flex-1" />
              <Select v-model="r.category" aria-label="Category" class="w-36" :options="boot.categories" />
              <Button variant="ghost" icon="lucide-x" :aria-label="`Remove ${r.domain}`" @click="values.category_rules.splice(i, 1)" />
            </div>
            <Button label="Add rule" icon-left="lucide-plus" @click="values.category_rules.push({ domain: '', category: boot.categories[0] || '' })" />
          </section>
          <section class="grid gap-4 sm:grid-cols-2">
            <FormControl v-model="values.blocked_sender_domains" type="textarea" :rows="5" label="Blocked sender domains" />
            <FormControl v-model="values.own_domains" type="textarea" :rows="5" label="Our own domains" />
            <FormControl v-model="values.spam_folder" label="Spam folder" />
          </section>
        </div>
      </div>
    </div>

    <Dialog v-model:open="tryOpen" title="Try on a mail">
      <Select v-model="tryId" aria-label="Mail" :options="received" @update:model-value="tried = null" />
      <div v-if="tried" class="mt-3 flex items-start gap-3 rounded-6 bg-surface-gray-1 p-3">
        <Avatar :label="tried.user_name || tried.unclaimed_name || '?'" />
        <div><div class="text-base-medium">{{ tried.user_name || tried.unclaimed_name || 'Nobody' }}</div><div class="text-p-sm text-ink-gray-6">{{ tried.reason || (tried.answered ? '' : 'The AI did not answer') }}</div></div>
      </div>
      <template #actions><div class="flex justify-end gap-2"><Button label="Done" @click="tryOpen = false" /><Button variant="solid" label="Try" :loading="trying" :disabled="!tryId" @click="tryMail" /></div></template>
    </Dialog>

    <Dialog v-model:open="templateOpen" :title="editing ? editing.name : 'New template'" size="2xl">
      <div class="flex flex-col gap-3">
        <FormControl v-if="!editing" v-model="form.name" label="Name" />
        <FormControl v-model="form.subject" label="Subject" />
        <FormControl v-if="form.raw" v-model="form.html" type="textarea" :rows="14" label="HTML" />
        <Editor v-else v-model="form.html" :extensions="extensions">
          <div class="rounded-5 border border-outline-gray-2">
            <EditorFixedMenu :items="commentToolbar" class="overflow-x-auto border-b border-outline-gray-1 p-1" />
            <EditorContent class="email-html min-h-40 p-3" />
          </div>
        </Editor>
      </div>
      <template #actions>
        <div class="flex gap-2">
          <Button v-if="editing" variant="ghost" theme="red" label="Delete" @click="deleteOpen = true" />
          <div class="flex-1"></div>
          <Button label="Cancel" @click="templateOpen = false" />
          <Button variant="solid" label="Save" :loading="savingTemplate" :disabled="!(editing || form.name.trim()) || !form.subject.trim()" @click="saveTemplate" />
        </div>
      </template>
    </Dialog>
    <Dialog v-model:open="deleteOpen" title="Delete template?" size="sm">
      <template #actions><div class="flex justify-end gap-2"><Button label="Cancel" @click="deleteOpen = false" /><Button variant="solid" theme="red" label="Delete" @click="deleteTemplate" /></div></template>
    </Dialog>
  </div>
</template>
