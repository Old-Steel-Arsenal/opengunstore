<script setup>
// The dialogs a conversation's POS buttons open: who the customer is, a manager's approval, holding guns, a want, an offer.
import { ref, watch } from 'vue'
import { Button, Checkbox, Dialog, FormControl, Select, TextInput, toast } from 'frappe-ui'
import { attempt, call, crm } from '../api.js'
import { money } from '../format.js'

const props = defineProps({ deal: String })
const emit = defineEmits(['changed', 'offered'])
const deal = () => ({ deal: props.deal })

// ---- who the customer is: *next* runs once the conversation has a POS customer
const customerOpen = ref(false)
const customerTitle = ref('')
const linked = ref({ matches: [], new: {} })
const linking = ref(false)
let next = null
async function withCustomer(then, title = 'Who is the buyer?') {
  await attempt(async () => {
    const found = await crm('ensure_deal_customer', deal())
    if (found.customer) { emit('changed'); return then() }
    linked.value = found
    customerTitle.value = title
    next = then
    customerOpen.value = true
  })
}
async function useCustomer(values) {
  linking.value = true
  await attempt(async () => {
    await crm('ensure_deal_customer', { ...deal(), ...values })
    customerOpen.value = false
    emit('changed')
    await next?.()
  })
  linking.value = false
}
const newLine = (values) => Object.values(values || {}).filter((v) => v && typeof v === 'string').join(' · ')

// ---- a manager's approval: resolves to {approver, pin | password}, or null when dismissed
const managerOpen = ref(false)
const managers = ref([])
const approver = ref('')
const secret = ref('')
let answer = null
function askManager(info) {
  if (info.self_approves) return Promise.resolve({})
  managers.value = info.approvers || []
  approver.value = managers.value[0]?.user || ''
  secret.value = ''
  managerOpen.value = true
  return new Promise((resolve) => { answer = resolve })
}
function approve() {
  const p = managers.value.find((m) => m.user === approver.value)
  const auth = { approver: p.user, [p.has_pin && !p.pin_off ? 'pin' : 'password']: secret.value }
  secret.value = ''
  answer?.(auth); answer = null
  managerOpen.value = false
}
watch(managerOpen, (open) => { if (!open) { secret.value = ''; answer?.(null); answer = null } })

// ---- hold guns
const holdOpen = ref(false)
const info = ref({ guns: [], approvers: [] })
const matched = ref([])
const picked = ref({})
const hours = ref('48')
const gunQuery = ref('')
const gunHits = ref([])
const extra = ref([])
const holding = ref(false)
const hoursOptions = [{ label: '24 hours', value: '24' }, { label: '48 hours', value: '48' }, { label: '3 days', value: '72' }, { label: '7 days', value: '168' }]
async function loadHolds() {
  info.value = await crm('deal_holds', deal())
  const card = info.value.enabled ? await crm('matches_card', { doctype: 'CRM Deal', name: props.deal }).catch(() => ({ guns: [] })) : { guns: [] }
  matched.value = card.guns.filter((m) => !info.value.guns.some((g) => g.serial === m.serial))
}
async function hold(serial = '') {
  await withCustomer(async () => {
    await loadHolds()
    if (!info.value.enabled && !info.value.guns.some((g) => g.hold)) throw new Error('Holding guns is off. A manager turns it on in Settings, Store.')
    extra.value = []
    gunQuery.value = ''
    hours.value = '48'
    picked.value = serial ? { [serial]: true } : Object.fromEntries(info.value.guns.filter((g) => !g.hold && !g.blocked).map((g) => [g.serial, true]))
    holdOpen.value = true
  })
}
let gunTimer
watch(gunQuery, (q) => {
  clearTimeout(gunTimer)
  if (q.trim().length < 2) return (gunHits.value = [])
  gunTimer = setTimeout(async () => {
    const found = await call('frappe.desk.search.search_link', { doctype: 'Serial No', txt: q.trim(), filters: { status: 'Active' }, page_length: 8 }).catch(() => [])
    if (q === gunQuery.value) gunHits.value = found
  }, 250)
})
function addGun(hit) {
  if (!extra.value.some((g) => g.serial === hit.value)) extra.value.push({ serial: hit.value, label: [hit.description, hit.value].filter(Boolean).join(' · ') })
  picked.value[hit.value] = true
  gunQuery.value = ''
}
async function doHold() {
  const serials = Object.keys(picked.value).filter((s) => picked.value[s])
  holding.value = true
  await attempt(async () => {
    const auth = info.value.guns.some((g) => serials.includes(g.serial) && g.needs_manager) ? await askManager(info.value) : {}
    if (!auth) return
    let out = await crm('hold_guns', { ...deal(), serials, hours: hours.value, ...auth })
    // A gun picked here may need a manager too: only the refusal says so.
    const needs = out.refused.filter((r) => r.needs_manager)
    if (needs.length && !auth.approver && !info.value.self_approves) {
      const manager = await askManager(info.value)
      if (manager) {
        const again = await crm('hold_guns', { ...deal(), serials: needs.map((r) => r.serial), hours: hours.value, ...manager })
        out = { held: [...out.held, ...again.held], refused: [...out.refused.filter((r) => !r.needs_manager), ...again.refused] }
      }
    }
    out.refused.forEach((r) => toast.error(r.reason))
    if (out.held.length) { toast.success(`Held until ${out.held[0].expires_label}`); holdOpen.value = false; emit('changed') }
  })
  holding.value = false
}
const changeHold = (gun, method, needs) => attempt(async () => {
  const auth = needs ? await askManager(info.value) : {}
  if (!auth) return
  const out = await crm(method, { hold: gun.hold.name, ...auth })
  toast.success(method === 'extend_hold' ? `Held until ${out.expires_label}` : 'Hold released')
  emit('changed')
  await loadHolds()
})

// ---- a want
const wantOpen = ref(false)
const want = ref({})
function addWant() { want.value = { keywords: '', budget: '', notes: '' }; wantOpen.value = true }
async function saveWant() {
  if (await attempt(() => crm('add_want', { ...deal(), keywords: want.value.keywords, budget: want.value.budget || undefined, notes: want.value.notes }), 'Want added')) {
    wantOpen.value = false
    emit('changed')
  }
}

// ---- an offer for the seller's gun
const offerOpen = ref(false)
const amount = ref('')
function makeOffer(current) { amount.value = current || ''; offerOpen.value = true }
async function saveOffer() {
  if (await attempt(() => crm('make_sell_offer', { ...deal(), amount: amount.value }), 'Offer saved')) {
    offerOpen.value = false
    emit('offered', money(amount.value))
  }
}

defineExpose({ withCustomer, hold, addWant, makeOffer })
</script>

<template>
  <Dialog v-model:open="customerOpen" :title="customerTitle">
    <div class="flex flex-col gap-2">
      <button v-for="m in linked.matches" :key="m.name" type="button" :disabled="linking" class="rounded-6 border border-outline-gray-2 p-3 text-left hover:bg-surface-gray-1" @click="useCustomer({ customer: m.name })">
        <span class="flex items-center gap-2 text-base-medium">{{ m.customer_name }}<span v-if="m.banned" class="text-sm text-ink-red-7">Banned</span></span>
        <span class="block text-sm text-ink-gray-5">{{ [m.name !== m.customer_name && m.name, ...m.matched].filter(Boolean).join(' · ') }}</span>
        <span v-if="m.status_reason || m.alerts.length" class="block text-sm text-ink-red-7">{{ [m.status_reason, ...m.alerts.map((a) => a.message)].filter(Boolean).join(' · ') }}</span>
      </button>
      <button type="button" :disabled="linking" class="rounded-6 border border-outline-gray-2 p-3 text-left hover:bg-surface-gray-1" @click="useCustomer({ create: 1 })">
        <span class="block text-base-medium">Create customer</span><span class="block text-sm text-ink-gray-5">{{ newLine(linked.new) }}</span>
      </button>
    </div>
  </Dialog>

  <Dialog v-model:open="holdOpen" title="Hold guns">
    <div class="flex flex-col gap-3 text-base">
      <div v-for="g in info.guns" :key="g.serial" class="flex items-center gap-2">
        <template v-if="g.hold">
          <div class="min-w-0 flex-1"><div>{{ g.item_name }} · {{ g.serial }}</div><div class="text-sm text-ink-gray-5">Held until {{ g.hold.expires_label }}</div></div>
          <Button size="sm" label="Extend" @click="changeHold(g, 'extend_hold', g.hold.extend_needs_manager)" />
          <Button size="sm" theme="red" label="Release" @click="changeHold(g, 'release_hold', g.hold.release_needs_manager)" />
        </template>
        <div v-else-if="g.blocked || !info.enabled"><div>{{ g.item_name }} · {{ g.serial }}</div><div class="text-sm text-ink-gray-5">{{ g.blocked }}</div></div>
        <Checkbox v-else v-model="picked[g.serial]" :label="`${g.item_name} · ${g.serial}`" />
      </div>
      <template v-if="info.enabled">
        <Checkbox v-for="g in [...matched, ...extra]" :key="g.serial" v-model="picked[g.serial]" :label="g.label" />
        <div class="relative">
          <TextInput v-model="gunQuery" placeholder="Find another gun" aria-label="Find another gun" />
          <ul v-if="gunHits.length" class="absolute inset-x-0 top-full z-10 mt-1 max-h-60 overflow-y-auto rounded-6 border border-outline-gray-1 bg-surface-base p-1 shadow-xl">
            <li v-for="h in gunHits" :key="h.value"><button type="button" class="w-full rounded-4 px-2 py-1.5 text-left hover:bg-surface-gray-2" @click="addGun(h)">{{ h.value }}<span class="block truncate text-sm text-ink-gray-5">{{ h.description }}</span></button></li>
          </ul>
        </div>
        <Select v-model="hours" label="For" :options="hoursOptions" />
      </template>
    </div>
    <template #actions>
      <div class="flex justify-end gap-2"><Button label="Cancel" @click="holdOpen = false" /><Button v-if="info.enabled" variant="solid" label="Hold" :loading="holding" :disabled="!Object.values(picked).some(Boolean)" @click="doHold" /></div>
    </template>
  </Dialog>

  <Dialog v-model:open="managerOpen" title="Manager approval" size="sm">
    <form id="manager" class="flex flex-col gap-3" @submit.prevent="approve">
      <FormControl v-model="approver" type="select" label="Manager" :options="managers.map((m) => ({ label: m.full_name, value: m.user }))" />
      <FormControl v-model="secret" type="password" label="PIN or password" autocomplete="off" />
    </form>
    <template #actions>
      <div class="flex justify-end gap-2"><Button label="Cancel" @click="managerOpen = false" /><Button variant="solid" type="submit" form="manager" label="Approve" :disabled="!approver || !secret" /></div>
    </template>
  </Dialog>

  <Dialog v-model:open="wantOpen" title="Add want">
    <div class="flex flex-col gap-3">
      <FormControl v-model="want.keywords" label="Looking for" />
      <FormControl v-model="want.budget" type="number" label="Budget" />
      <FormControl v-model="want.notes" type="textarea" label="Notes" />
    </div>
    <template #actions>
      <div class="flex justify-end gap-2"><Button label="Cancel" @click="wantOpen = false" /><Button variant="solid" label="Save" :disabled="!want.keywords?.trim()" @click="saveWant" /></div>
    </template>
  </Dialog>

  <Dialog v-model:open="offerOpen" title="Make offer" size="sm">
    <FormControl v-model="amount" type="number" label="Offer" />
    <template #actions>
      <div class="flex justify-end gap-2"><Button label="Cancel" @click="offerOpen = false" /><Button variant="solid" label="Save" :disabled="!(Number(amount) > 0)" @click="saveOffer" /></div>
    </template>
  </Dialog>
</template>
