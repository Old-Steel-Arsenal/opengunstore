<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Button } from 'frappe-ui'
import { prefs } from '../api.js'
import { frameDocument, readable } from '../mail.js'

const props = defineProps({ html: String, title: String })
const mail = computed(() => readable(props.html))
const source = computed(() => frameDocument(mail.value, prefs.theme === 'dark'))
const frame = ref(null)
const height = ref(40)
const open = ref(false)
let watcher

const show = () => frame.value?.contentDocument?.documentElement.classList.toggle('open', open.value)
function loaded() {
  const doc = frame.value.contentDocument
  show()
  watcher?.disconnect()
  const fit = () => { height.value = Math.ceil(doc.body.getBoundingClientRect().height) + (doc.body.scrollWidth > doc.documentElement.clientWidth ? 16 : 0) }
  watcher = new ResizeObserver(fit)
  watcher.observe(doc.body)
  fit()
}
watch(open, show)
onBeforeUnmount(() => watcher?.disconnect())
</script>

<template>
  <!-- No allow-scripts: the mail is somebody else's. Same origin only lets this page measure it. -->
  <iframe ref="frame" :title="title" :srcdoc="source" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer" class="block w-full border-0" :style="{ height: height + 'px', colorScheme: prefs.theme === 'dark' && !mail.paper ? 'dark' : 'light' }" @load="loaded"></iframe>
  <Button v-if="mail.quoted" size="sm" icon="lucide-ellipsis" class="mt-3" :aria-label="open ? 'Hide quoted text' : 'Show quoted text'" :aria-expanded="open" @click="open = !open" />
</template>
