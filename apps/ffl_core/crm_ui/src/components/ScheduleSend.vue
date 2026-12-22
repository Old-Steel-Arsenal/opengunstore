<script setup>
import { computed, h, ref, watch } from 'vue'
import { Button, DateTimePicker, Dialog, Dropdown, dayjs } from 'frappe-ui'

defineProps({ disabled: Boolean })
const emit = defineEmits(['schedule'])

const openedAt = ref(dayjs())
const pickerOpen = ref(false)
const picked = ref('')
watch(pickerOpen, (open) => { if (open) picked.value = '' })
const inFuture = computed(() => !!picked.value && dayjs(picked.value).isAfter(dayjs()))

const slots = [['Morning', 9, 'lucide-sunrise'], ['Afternoon', 13, 'lucide-sun'], ['Evening', 18, 'lucide-sunset']]
const slotOptions = (day) => slots
  .map(([label, hour, icon]) => ({ label, icon, time: day.hour(hour).minute(0).second(0) }))
  .filter((s) => s.time.isAfter(openedAt.value))
  .map(({ label, icon, time }) => ({ label, icon, slots: { suffix: () => h('span', { class: 'text-ink-gray-5' }, time.format('h:mm A')) }, onClick: () => emit('schedule', time.toISOString()) }))
const options = computed(() => {
  const today = slotOptions(openedAt.value)
  return [
    ...(today.length ? [{ group: 'Today', options: today }] : []),
    { group: 'Tomorrow', options: slotOptions(openedAt.value.add(1, 'day')) },
    { group: '', hideLabel: true, options: [{ label: 'Custom date & time…', onClick: () => (pickerOpen.value = true) }] },
  ]
})
function usePicked() { if (!inFuture.value) return; pickerOpen.value = false; emit('schedule', dayjs(picked.value).toISOString()) }
</script>

<template>
  <Dropdown :options="options" align="end">
    <Button variant="solid" class="rounded-l-none border-l border-outline-gray-5" icon="lucide-chevron-down" tooltip="Schedule send" aria-label="Schedule send" :disabled="disabled" @pointerdown="openedAt = dayjs()" />
  </Dropdown>
  <Dialog v-model:open="pickerOpen" title="Schedule send" size="sm">
    <DateTimePicker v-model="picked" placeholder="Pick date & time" :is-date-unavailable="(d) => dayjs(d).isBefore(dayjs(), 'day')" />
    <p v-if="picked && !inFuture" role="alert" class="mt-2 text-sm text-ink-red-6">Pick a time in the future</p>
    <template #actions>
      <div class="flex justify-end gap-2"><Button label="Cancel" @click="pickerOpen = false" /><Button variant="solid" label="Schedule send" :disabled="!inFuture" @click="usePicked" /></div>
    </template>
  </Dialog>
</template>
