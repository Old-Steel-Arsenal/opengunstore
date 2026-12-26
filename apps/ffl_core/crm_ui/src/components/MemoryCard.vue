<script setup>
import { computed, ref, watch } from 'vue'
import { Button, Checkbox, Dialog, Dropdown, FormControl, toast } from 'frappe-ui'
import { attempt, crm } from '../api.js'
import { count } from '../format.js'

// The summary is the conversation's; the rows are the customer's, on whichever of their records it is read.
const props = defineProps({ doctype: String, name: String, summary: { type: Boolean, default: true } })
const emit = defineEmits(['changed'])
const card = ref(null)
const record = (values) => ({ doctype: props.doctype, name: props.name, ...values })
const load = () => crm('memory_card', record()).then((c) => (card.value = c)).catch(() => {})   // the page works without it
watch(() => props.name, load, { immediate: true })
defineExpose({ reload: load })

const lines = computed(() => (card.value?.rows || []).map((row, i, all) => ({ ...row, label: all[i - 1]?.kind === row.kind ? '' : row.label })))
const text = computed(() => (props.summary && card.value?.summary) || '')
function show(next) { card.value = next; emit('changed') }

const source = ref(null)
const sourceOpen = ref(false)
const showSource = (row) => attempt(async () => { source.value = await crm('memory_source', record({ row: row.source })); sourceOpen.value = true })

const editOpen = ref(false)
const values = ref({})
const saving = ref(false)
function edit() { values.value = { ...card.value.values, auto_update: !!card.value.values.auto_update }; editOpen.value = true }
async function save() {
  saving.value = true
  const sent = { ...values.value, auto_update: values.value.auto_update ? 1 : 0 }
  if (await attempt(async () => show(await crm('memory_save', record({ values: sent }))), 'Memory saved')) editOpen.value = false
  saving.value = false
}

const updating = ref(false)
async function update() {
  updating.value = true
  await attempt(async () => show(await crm('memory_update_now', record())), 'Memory updated')
  updating.value = false
}

const clearOpen = ref(false)
async function clear() {
  clearOpen.value = false
  await attempt(async () => {
    const next = await crm('memory_clear', record())
    show(next)
    if (next.summaries_kept) toast.info(`${count(next.summaries_kept, 'summary', 'summaries')} kept: you cannot change those conversations`)
  }, 'Memory cleared')
}

const actions = computed(() => (!card.value?.can_edit ? [] : [
  { label: 'Edit memory', icon: 'lucide-pencil', onClick: edit },
  ...(card.value.ready ? [{ label: 'Update memory', icon: 'lucide-refresh-cw', onClick: update }] : []),
  ...(card.value.has_content ? [{ label: 'Clear memory', icon: 'lucide-trash-2', theme: 'red', onClick: () => (clearOpen.value = true) }] : []),
]))
</script>

<template>
  <section v-if="card?.shown">
    <div class="mb-1 flex items-center justify-between">
      <h2 class="text-base-medium">Memory</h2>
      <Dropdown v-if="actions.length" :options="actions" align="end"><Button variant="ghost" size="sm" icon="lucide-ellipsis" tooltip="Memory actions" :loading="updating" /></Dropdown>
    </div>
    <p v-if="text" class="mb-3 text-p-base text-ink-gray-8">{{ text }}</p>
    <div v-if="lines.length" class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-p-base">
      <template v-for="(l, i) in lines" :key="i">
        <div class="text-ink-gray-5">{{ l.label }}</div>
        <div class="text-ink-gray-8">{{ l.text }} <button v-if="l.said" type="button" :disabled="!l.source" :class="['whitespace-nowrap text-sm text-ink-gray-5', l.source && 'underline']" @click="showSource(l)">{{ l.said }}</button></div>
      </template>
    </div>
    <p v-if="!text && !lines.length" class="text-base text-ink-gray-5">Nothing yet.</p>

    <Dialog v-model:open="sourceOpen" :title="source?.subject">
      <div class="mb-2 text-sm text-ink-gray-5">{{ source?.at }}</div>
      <p class="whitespace-pre-line text-p-base">{{ source?.text }}</p>
    </Dialog>

    <Dialog v-model:open="editOpen" title="Edit memory">
      <div class="flex flex-col gap-3">
        <FormControl type="textarea" :rows="2" label="Wants" v-model="values.want" />
        <div class="grid grid-cols-2 gap-3">
          <FormControl label="Budget" v-model="values.budget" />
          <FormControl label="State" v-model="values.state" />
        </div>
        <FormControl type="textarea" :rows="2" label="Trade-in" v-model="values.trade_in" />
        <FormControl type="textarea" :rows="2" label="Prefers" v-model="values.preference" />
        <FormControl type="textarea" :rows="2" label="Open" v-model="values.question" />
        <Checkbox v-model="values.auto_update" label="Update with AI" />
      </div>
      <template #actions>
        <div class="flex justify-end gap-2"><Button label="Cancel" @click="editOpen = false" /><Button variant="solid" label="Save" :loading="saving" @click="save" /></div>
      </template>
    </Dialog>

    <Dialog v-model:open="clearOpen" title="Clear memory?" message="This removes what is kept about this customer and the summary of each of their conversations. It cannot be undone.">
      <template #actions>
        <div class="flex justify-end gap-2"><Button label="Cancel" @click="clearOpen = false" /><Button variant="solid" theme="red" label="Clear" @click="clear" /></div>
      </template>
    </Dialog>
  </section>
</template>
