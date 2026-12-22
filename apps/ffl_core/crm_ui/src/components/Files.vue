<script setup>
import { ref } from 'vue'
import { Button, Dialog } from 'frappe-ui'
import { fileSize, isImage } from '../format.js'

defineProps({ files: Array })
const shown = ref(null)
const open = ref(false)
</script>

<template>
  <div class="flex flex-wrap gap-2">
    <component :is="isImage(f.file_name) ? 'button' : 'a'" v-for="f in files" :key="f.name" :type="isImage(f.file_name) ? 'button' : undefined"
      :href="isImage(f.file_name) ? undefined : f.file_url" :target="isImage(f.file_name) ? undefined : '_blank'"
      class="flex max-w-full items-center gap-2 rounded-5 border border-outline-gray-2 px-2.5 py-1.5 text-base hover:bg-surface-gray-1" @click="isImage(f.file_name) && ((shown = f), (open = true))">
      <span :class="[isImage(f.file_name) ? 'lucide-image' : 'lucide-file-text', 'size-4 shrink-0 text-ink-gray-5']"></span>
      <span class="truncate">{{ f.file_name }}</span><span class="shrink-0 text-sm text-ink-gray-5">{{ fileSize(f.size) }}</span>
    </component>
    <Dialog v-model:open="open" :title="shown?.file_name" size="4xl">
      <img v-if="shown" :src="shown.file_url" :alt="shown.file_name" class="mx-auto max-h-[70vh]" />
      <template #actions><div class="flex justify-end"><a :href="shown?.file_url" :download="shown?.file_name"><Button label="Download" icon-left="lucide-download" /></a></div></template>
    </Dialog>
  </div>
</template>
