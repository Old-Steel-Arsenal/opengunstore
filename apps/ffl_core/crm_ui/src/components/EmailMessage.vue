<script setup>
import { computed } from 'vue'
import { Badge, Button, Dropdown } from 'frappe-ui'
import { addresses, timeLabel } from '../format.js'
import Files from './Files.vue'
import MailBody from './MailBody.vue'

const props = defineProps({ mail: Object, canWrite: Boolean })
const emit = defineEmits(['reply', 'reply-all', 'send-now', 'edit', 'delete'])
const lines = computed(() => [['To', props.mail.to], ['CC', props.mail.cc], ['BCC', props.mail.bcc]].map(([label, line]) => [label, addresses(line).join(', ')]).filter(([, line]) => line))
const failed = computed(() => ['Error', 'Bounced', 'Soft-Bounced', 'Rejected', 'Expired', 'Marked As Spam'].includes(props.mail.status))
const actions = [
  { label: 'Send now', onClick: () => emit('send-now') },
  { label: 'Edit', onClick: () => emit('edit') },
  { label: 'Delete', theme: 'red', onClick: () => emit('delete') },
]
</script>

<template>
  <article class="rounded-6 border border-outline-gray-1 bg-surface-base text-base">
    <header class="flex flex-wrap items-start gap-x-3 gap-y-1 px-4 py-3 sm:px-5">
      <div class="min-w-0 flex-1 basis-60 leading-5">
        <div class="flex flex-wrap items-baseline gap-x-2">
          <span class="text-base-medium text-ink-gray-9">{{ mail.sender_name }}</span>
          <span v-if="mail.sender !== mail.sender_name" class="truncate text-sm text-ink-gray-5">&lt;{{ addresses(mail.sender)[0] || mail.sender }}&gt;</span>
        </div>
        <div class="break-words text-ink-gray-8">{{ mail.subject }}</div>
        <div class="break-words text-ink-gray-8"><span v-for="[label, line] in lines" :key="label" class="mr-2"><span class="text-ink-gray-5">{{ label }}: </span>{{ line }}</span></div>
      </div>
      <div class="ml-auto flex shrink-0 flex-col items-end gap-1 sm:flex-row sm:items-center sm:gap-2">
        <div class="flex items-center gap-2">
          <Badge v-if="failed || mail.scheduled" :label="mail.status" :theme="failed ? 'red' : 'gray'" />
          <span v-else-if="mail.ours" class="text-sm text-ink-gray-5">{{ mail.status }}</span>
          <span class="whitespace-nowrap text-sm text-ink-gray-5">{{ timeLabel(mail.at) }}</span>
        </div>
        <div v-if="canWrite" class="flex">
          <template v-if="!mail.scheduled">
            <Button variant="ghost" icon="lucide-reply" tooltip="Reply" @click="emit('reply')" />
            <Button variant="ghost" icon="lucide-reply-all" tooltip="Reply all" @click="emit('reply-all')" />
          </template>
          <Dropdown v-else-if="mail.can_change" :options="actions" align="end"><Button variant="ghost" icon="lucide-ellipsis" tooltip="Email actions" /></Dropdown>
        </div>
      </div>
    </header>
    <div class="mx-4 border-t border-outline-gray-1 sm:mx-5"></div>
    <div class="px-4 py-4 sm:px-5">
      <MailBody :html="mail.html" :title="mail.subject || 'Email'" />
      <Files v-if="mail.attachments.length" :files="mail.attachments" class="mt-4" />
    </div>
  </article>
</template>
