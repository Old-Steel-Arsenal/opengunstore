<script setup>
import { computed } from 'vue'
import { Badge, Button, Dropdown } from 'frappe-ui'
import { addresses, timeLabel } from '../format.js'
import Files from './Files.vue'
import MailBody from './MailBody.vue'

const props = defineProps({ mail: Object, canWrite: Boolean })
const emit = defineEmits(['reply', 'reply-all', 'send-now', 'edit', 'delete'])
const lines = computed(() => [['To', props.mail.to], ['CC', props.mail.cc], ['BCC', props.mail.bcc]].map(([label, line]) => [label, addresses(line).join(', ')]).filter(([, line]) => line))
const theme = computed(() => ({ Sent: 'green', Opened: 'blue', Clicked: 'green', Read: 'blue', Scheduled: 'amber', Sending: 'gray', Error: 'red', Bounced: 'red', 'Soft-Bounced': 'red', Rejected: 'red', Expired: 'red', 'Marked As Spam': 'red' })[props.mail.status] || 'gray')
const actions = [
  { label: 'Send now', icon: 'lucide-send', onClick: () => emit('send-now') },
  { label: 'Edit', icon: 'lucide-pencil', onClick: () => emit('edit') },
  { label: 'Delete', icon: 'lucide-trash-2', theme: 'red', onClick: () => emit('delete') },
]
</script>

<template>
  <article class="rounded-6 border border-outline-gray-1 bg-surface-base text-base">
    <header class="flex items-start gap-3 px-4 py-3 sm:px-5">
      <div class="min-w-0 flex-1 leading-5">
        <div class="flex flex-wrap items-baseline gap-x-2">
          <span class="text-base-medium text-ink-gray-9">{{ mail.sender_name }}</span>
          <span v-if="mail.sender !== mail.sender_name" class="truncate text-sm text-ink-gray-5">&lt;{{ addresses(mail.sender)[0] || mail.sender }}&gt;</span>
        </div>
        <div class="break-words text-ink-gray-8">{{ mail.subject }}</div>
        <div class="break-words text-ink-gray-8"><span v-for="[label, line] in lines" :key="label" class="mr-2"><span class="text-ink-gray-5">{{ label }}: </span>{{ line }}</span></div>
      </div>
      <div class="flex shrink-0 flex-col items-end gap-1 sm:flex-row sm:items-center sm:gap-2">
        <div class="flex items-center gap-2">
          <Badge v-if="mail.ours && mail.status" :label="mail.status" :theme="theme" />
          <span class="whitespace-nowrap text-sm text-ink-gray-5">{{ timeLabel(mail.at) }}</span>
        </div>
        <div v-if="canWrite" class="flex">
          <template v-if="!mail.scheduled">
            <Button variant="ghost" icon="lucide-reply" tooltip="Reply" aria-label="Reply" @click="emit('reply')" />
            <Button variant="ghost" icon="lucide-reply-all" tooltip="Reply All" aria-label="Reply All" @click="emit('reply-all')" />
          </template>
          <Dropdown v-else-if="mail.can_change" :options="actions" align="end"><Button variant="ghost" icon="lucide-ellipsis" aria-label="Email actions" /></Dropdown>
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
