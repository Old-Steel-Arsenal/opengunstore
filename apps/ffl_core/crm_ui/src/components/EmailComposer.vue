<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Button, Dialog, Popover, TextInput, Textarea, toast } from 'frappe-ui'
import {
  AlignCenter, AlignLeft, AlignRight, Blockquote, Bold, BulletList, Editor, EditorContent, EditorFixedMenu, EditorTableMenu,
  FontColor, HeadingGroup, HorizontalRule, InlineCode, InsertImage, InsertLink, InsertTable, InsertVideo, Italic, OrderedList,
  Paragraph, RichTextKit, Separator,
} from 'frappe-ui/editor'
import EmailRecipients from './EmailRecipients.vue'
import ScheduleSend from './ScheduleSend.vue'
import { attempt, boot, call, crm, fail, me, upload } from '../api.js'
import { addresses, reSubject, storeTime, textToHtml, timeLabel } from '../format.js'
import { clean, quoteOf, quotedText } from '../mail.js'
import { draftBlocks, draftPlace, draftPoints, draftTyped, isMedia } from '../../../ffl_core/crm/draft_text.js'

// Mounted once per record (the page is keyed by its address). What is being written is kept in this browser until sent or discarded.
const props = defineProps({ conversation: Object })
const emit = defineEmits(['sent'])
const record = (values) => ({ doctype: props.conversation.doctype, name: props.conversation.name, ...values })

const extensions = [RichTextKit.configure({ heading: { levels: [2, 3, 4, 5, 6] } })]
// The same bar as CRM's own composer
const toolbar = [
  Paragraph, HeadingGroup, Separator, Bold, Italic, Separator, BulletList, OrderedList, Separator, AlignLeft, AlignCenter, AlignRight,
  FontColor, Separator, InsertImage, InsertVideo, InsertLink, Blockquote, InlineCode, HorizontalRule, InsertTable,
]

const open = ref(false)
const from = ref(boot.mailboxes[0]?.value || '')
const to = ref([])
const cc = ref([])
const bcc = ref([])
const showCc = ref(false)
const showBcc = ref(false)
const subject = ref('')
const html = ref('')
const attachments = ref([])
const inReplyTo = ref('')
const box = ref(null) // the Editor component
const editor = () => box.value.editor
const toBox = ref(null)
const ccBox = ref(null)
const bccBox = ref(null)

// ---- the text above the quoted mail
const answeredText = ref(null) // the quoted mail's text as it was put in: a reply may be typed inside it
// The quoted mail (quoteOf), not a quote made with the toolbar
function quote() {
  let found = null
  editor().state.doc.forEach((node, pos) => { if (!found && node.type.name === 'blockquote' && /^On .+? wrote:/.test(node.textContent)) found = { pos, end: pos + node.nodeSize, text: node.textContent } })
  return found
}
const quoteAt = () => quote()?.pos ?? editor().state.doc.content.size
// Whether there is anything of the writer's own from *start* to *end*
function holds(start, end) {
  const { doc } = editor().state
  let media = false
  if (end > start) doc.nodesBetween(start, end, (node) => { media ||= isMedia(node) })
  return media || !!doc.textBetween(start, end, '\n', '\n').trim()
}
const wroteAbove = () => holds(0, quoteAt())
function wroteAnything() {
  const q = quote()
  return wroteAbove() || (!!q && (q.text !== answeredText.value || holds(q.end, editor().state.doc.content.size)))
}
const empty = computed(() => { void html.value; void answeredText.value; return !box.value?.editor || !wroteAnything() })
const dirty = () => open.value && (!empty.value || attachments.value.length > 0)

// Puts html in place of what is written, or after it, and never touches the quote
function place(content, { replace = false } = {}) {
  const at = quoteAt()
  const start = replace || !wroteAbove() ? 0 : at
  editor().chain().insertContentAt({ from: start, to: at }, content).focus().run()
}

// ---- open, reply, restore
async function reply(mail, all = false) {
  const own = boot.own_addresses
  const others = (line) => addresses(line).filter((e) => !own.includes(e.toLowerCase()))
  to.value = mail.ours ? addresses(mail.to) : addresses(mail.sender)
  cc.value = all ? [...new Set([...(mail.ours ? [] : others(mail.to)), ...others(mail.cc)])].filter((e) => !to.value.includes(e)) : []
  bcc.value = []
  showCc.value = cc.value.length > 0
  showBcc.value = false
  subject.value = reSubject(mail.subject)
  inReplyTo.value = mail.name
  const seen = addresses([mail.sender, mail.to, mail.cc].join(',')).map((e) => e.toLowerCase())
  from.value = (boot.mailboxes.find((b) => seen.includes(b.value.toLowerCase())) || boot.mailboxes[0])?.value || ''
  await show()
  const old = quote()
  const end = editor().state.doc.content.size
  editor().chain().insertContentAt(old && old.text === answeredText.value ? { from: old.pos, to: old.end } : end, quoteOf(mail)).run()
  answeredText.value = quote()?.text ?? null
  if (editor().state.doc.firstChild?.type.name === 'blockquote') editor().commands.insertContentAt(0, { type: 'paragraph' })
  editor().commands.focus('start')
}
async function show() { open.value = true; await nextTick() }
const mails = () => props.conversation.mails.filter((m) => !m.scheduled)
const lastReceived = () => mails().findLast((m) => !m.ours)
async function ensureOpen() {
  if (open.value) return
  const answered = lastReceived() || mails().at(-1)
  if (answered) return reply(answered)
  to.value = props.conversation.email ? [props.conversation.email] : []   // an inquiry that came with no mail
  await show()
  editor().commands.focus('start')
}
const snapshot = () => ({ from: from.value, to: to.value, cc: cc.value, bcc: bcc.value, subject: subject.value, html: html.value, attachments: attachments.value, inReplyTo: inReplyTo.value, answeredText: answeredText.value, lastDraft: lastDraft.value })
async function restore(d) {
  from.value = boot.mailboxes.some((b) => b.value === d.from) ? d.from : boot.mailboxes[0]?.value || ''
  to.value = d.to; cc.value = d.cc; bcc.value = d.bcc; subject.value = d.subject; attachments.value = d.attachments; inReplyTo.value = d.inReplyTo || ''
  showCc.value = d.cc.length > 0
  showBcc.value = d.bcc.length > 0
  await show()
  editor().commands.setContent(clean(d.html), { emitUpdate: true })
  answeredText.value = d.answeredText ?? quote()?.text ?? null
  lastDraft.value = d.lastDraft ?? null
  editor().commands.focus('start')
}
function reset() {
  open.value = false
  editor().commands.clearContent(true)
  attachments.value = []; to.value = []; cc.value = []; bcc.value = []; subject.value = ''; inReplyTo.value = ''; answeredText.value = null
  showCc.value = false; showBcc.value = false
  lastDraft.value = null; points.value = ''; offered = ''
  forget()
}
function discard() {
  attachments.value.forEach(removeFile)
  reset()
}

// ---- what is being written survives leaving the page
const KEY = `crm-draft:${me.user}:${props.conversation.name}`
let keepTimer
function keep() {
  clearTimeout(keepTimer)
  try { dirty() ? localStorage.setItem(KEY, JSON.stringify(snapshot())) : localStorage.removeItem(KEY) } catch { /* no room or not allowed: only the open page has it */ }
}
function forget() { clearTimeout(keepTimer); try { localStorage.removeItem(KEY) } catch { /* as above */ } }
watch([from, to, cc, bcc, subject, html, attachments], () => { clearTimeout(keepTimer); if (open.value) keepTimer = setTimeout(keep, 400) }, { deep: true })
onMounted(() => {
  window.addEventListener('pagehide', leave)
  let kept = null
  try { kept = JSON.parse(localStorage.getItem(KEY)) } catch { /* nothing kept */ }
  if (kept?.html !== undefined) restore(kept)
})
const leave = () => { if (open.value) keep() }
onBeforeUnmount(() => { leave(); window.removeEventListener('pagehide', leave) })

async function insertText(text, options) { await ensureOpen(); place(textToHtml(text), options) }
defineExpose({ reply, restore, insertText, hasDraft: dirty })

function toggle(which) {
  const [shown, list, input] = which === 'cc' ? [showCc, cc, ccBox] : [showBcc, bcc, bccBox]
  shown.value = !shown.value
  if (shown.value) nextTick(() => input.value.focus())
  else list.value = []
}

// ---- send
const unsubscribed = ref([])
watch(() => [...to.value, ...cc.value, ...bcc.value].join(), async (line) => {
  const emails = line ? line.split(',') : []
  const found = emails.length ? await call('crm.api.get_unsubscribed_emails', { emails, ...record() }).catch(() => []) : []
  if (line === [...to.value, ...cc.value, ...bcc.value].join()) unsubscribed.value = found
})
const uploading = ref(0)
const sending = ref(false)
const blocked = computed(() => empty.value || !to.value.length || unsubscribed.value.length > 0 || uploading.value > 0 || sending.value)
async function send(sendAfter) {
  document.activeElement?.blur()   // an address still being typed goes in
  await nextTick()
  const wrong = [toBox, ccBox, bccBox].find((b) => b.value?.pending())
  if (wrong) return wrong.value.focus()   // the box says what is wrong with it
  if (blocked.value) return
  sending.value = true
  const ok = await attempt(() => call('frappe.core.doctype.communication.email.make', record({
    recipients: to.value.join(', '), cc: cc.value.join(', '), bcc: bcc.value.join(', '), subject: subject.value, content: html.value,
    send_email: 1, sender: from.value || me.user, sender_full_name: me.name, attachments: attachments.value.map((a) => a.name),
    in_reply_to: inReplyTo.value || undefined, send_after: sendAfter ? storeTime(sendAfter) : undefined,
  })), sendAfter ? 'Scheduled for ' + timeLabel(sendAfter) : 'Sent')
  sending.value = false
  if (!ok) return
  reset()
  emit('sent')
}

// ---- attachments, pictures, emoji
const fileInput = ref(null)
async function attach(e) {
  const files = [...e.target.files]
  e.target.value = ''
  uploading.value += files.length
  await Promise.all(files.map(async (file) => {
    try {
      const f = await upload(file, record())
      attachments.value.push({ name: f.name, file_name: f.file_name, file_url: f.file_url })
    } catch (error) { fail(error) }
    uploading.value -= 1
  }))
}
const removeFile = (a) => call('frappe.client.delete', { doctype: 'File', name: a.name }).catch(() => {})   // left on the record: harmless
function detach(i) { removeFile(attachments.value.splice(i, 1)[0]) }
// Public, as in CRM: the customer's mail program loads it without signing in.
const uploadPicture = (file) => upload(file, record({ isPrivate: false }))
const emojis = '😀 😊 😉 😅 🙂 🤝 👍 👏 🙏 💪 👋 🎉 ✅ ❌ ⚠️ ⭐ 🔥 ❤️ 📦 🚚 📍 📞 📧 📎 📷 🕐 📅 💵 💳 🧾 🔒 🇺🇸'.split(' ')

// ---- templates
const templatesOpen = ref(false)
const templates = ref([])
const templateQuery = ref('')
const templateHits = computed(() => templates.value.filter((t) => (t.name + ' ' + t.subject).toLowerCase().includes(templateQuery.value.toLowerCase())))
function openTemplates() {
  templatesOpen.value = true
  attempt(async () => {
    templates.value = await call('frappe.client.get_list', { doctype: 'Email Template', filters: { enabled: 1, reference_doctype: props.conversation.doctype },
      fields: ['name', 'subject', 'response', 'response_html', 'use_html'], order_by: 'modified desc', limit_page_length: 0 })
  })
}
const useTemplate = (t) => attempt(async () => {
  const doc = await call('frappe.client.get', record())
  const filled = await call('frappe.email.doctype.email_template.email_template.get_email_template', { template_name: t.name, doc })
  if (filled.subject) subject.value = filled.subject
  place(clean(filled.message), { replace: true })
  templatesOpen.value = false
})

// ---- which of the AI buttons there are
const tools = ref({})
const askTools = () => crm('reply_draft_ready', record()).then((t) => (tools.value = t)).catch(() => {})
watch(() => props.conversation.mails.at(-1)?.name, askTools, { immediate: true })

// ---- Draft reply: say the points, AI writes the mail into the editor
const draftOpen = ref(false)
const points = ref('')
const drafting = ref(false)
const lastDraft = ref(null) // { text, points, signature } of the draft put in last
let offered = ''            // what the box was last filled with from the text above the quote
let seen = ''               // that text
let asked = 0               // closing the box drops the draft it is waiting for
watch(draftOpen, (shown) => { if (!shown) { asked += 1; drafting.value = false } })
const above = (signature) => draftBlocks(editor().state.doc, quoteAt(), signature)
function openDraft() {
  askTools()
  seen = open.value ? draftTyped(above(lastDraft.value?.signature)) : ''
  const said = draftPoints(seen, lastDraft.value)
  if (said !== offered || !points.value) points.value = offered = said
  draftOpen.value = true
}
async function makeDraft() {
  const mine = ++asked
  drafting.value = true
  await attempt(async () => {
    await ensureOpen()
    const answered = props.conversation.mails.find((m) => m.name === inReplyTo.value)
    const draft = await crm('draft_reply', record({ composer: 1, points: points.value.trim(), quote_text: answered ? quotedText(answered) : '' }))
    if (mine !== asked) return
    if (!draft.native_ok) {   // it answers another message than the one quoted
      const other = props.conversation.mails.find((m) => m.name === draft.in_reply_to)
      if (other) await reply(other)
      else { to.value = addresses(draft.to); subject.value ||= draft.subject || '' }
    }
    const signature = new DOMParser().parseFromString(draft.signature_html || '', 'text/html').body.textContent
    const blocks = above(signature)
    const signed = blocks.some((b) => b.signed) ? '' : draft.signature_html || ''
    draftPlace(editor(), quoteAt(), blocks, clean(draft.content_html + signed), seen).focus('start').run()
    offered = points.value
    lastDraft.value = { text: draftTyped(above(signature)), points: points.value.trim(), signature }
    draftOpen.value = false
    if (draft.handoff) toast.error('Needs a person: ' + draft.handoff, { duration: 15000 })
    askTools()
  })
  if (mine === asked || !draftOpen.value) drafting.value = false
}

// ---- Fix grammar: paragraphs of plain text only; lists, links and bold stay as they are
const grammarOpen = ref(false)
const checking = ref(false)
const fixes = ref([])
function blocks() {
  const end = quoteAt()
  const out = []
  editor().state.doc.forEach((node, pos) => {
    if (pos >= end) return
    let plain = node.type.name === 'paragraph'
    node.forEach((n) => { if (!(n.isText && !n.marks.length) && n.type.name !== 'hardBreak') plain = false })
    out.push({ pos, size: node.nodeSize, plain, text: node.textBetween(0, node.content.size, '\n', '\n') })
  })
  return out
}
async function openGrammar() {
  checking.value = true
  await attempt(async () => {
    const all = blocks()
    const { changes } = await crm('polish_reply', record({ paragraphs: JSON.stringify(all.map(({ text, plain }) => ({ text, plain }))) }))
    if (!changes.length) return toast.info('Nothing to fix')
    fixes.value = changes
    grammarOpen.value = true
  })
  checking.value = false
}
function useFixes() {
  const now = blocks()
  for (const f of [...fixes.value].sort((a, b) => b.index - a.index)) {
    const b = now[f.index]
    if (b?.text === f.before) editor().commands.insertContentAt({ from: b.pos, to: b.pos + b.size }, { type: 'paragraph', content: lineNodes(f.after) })
  }
  grammarOpen.value = false
}
const lineNodes = (text) => text.split('\n').flatMap((line, i) => [...(i ? [{ type: 'hardBreak' }] : []), ...(line ? [{ type: 'text', text: line }] : [])])

// ---- Insert price
const priceOpen = ref(false)
const priceQuery = ref('')
const prices = ref(null)
const priceHits = computed(() => (prices.value || []).filter((o) => o.label.toLowerCase().includes(priceQuery.value.toLowerCase())))
function openPrices() {
  priceQuery.value = ''
  prices.value = null
  priceOpen.value = true
  attempt(async () => { prices.value = (await crm('price_options', record())).options })
}
const insertPrice = (o) => attempt(async () => {
  const { text } = await crm('price_text', record({ item_code: o.item_code, serial_no: o.serial_no || undefined }))
  place(textToHtml(text))
  priceOpen.value = false
})

// ---- drag the top edge to resize the text box
const height = ref(180)
let drag = null
const startDrag = (e) => { drag = { y: e.clientY, h: height.value }; e.target.setPointerCapture(e.pointerId) }
const onDrag = (e) => { if (drag) height.value = Math.min(window.innerHeight * 0.6, Math.max(96, drag.h + drag.y - e.clientY)) }
const isMac = /Mac|iP/.test(navigator.platform)
</script>

<template>
  <div class="relative border-t border-outline-gray-1 bg-surface-base">
    <div v-if="!open" class="flex gap-1.5 px-4 py-2.5 sm:px-6">
      <Button label="Reply" icon-left="lucide-reply" @click="ensureOpen" />
      <Button v-if="tools.ready" :label="tools.draft_ready ? 'Draft ready' : 'Draft reply'" icon-left="lucide-sparkles" @click="openDraft" />
    </div>

    <Editor ref="box" v-model="html" :extensions="extensions" :upload-function="uploadPicture">
      <div v-show="open" class="flex flex-col max-sm:fixed max-sm:inset-0 max-sm:z-20 max-sm:bg-surface-base" @keydown.ctrl.enter.capture.stop.prevent="send()" @keydown.meta.enter.capture.stop.prevent="send()">
        <div class="absolute inset-x-0 -top-1 z-10 h-2 cursor-row-resize touch-none max-sm:hidden" @pointerdown="startDrag" @pointermove="onDrag" @pointerup="drag = null" @pointercancel="drag = null"></div>

        <div class="divide-y divide-outline-gray-1 px-4 text-base sm:px-6">
          <div v-if="boot.mailboxes.length" class="flex min-h-9 items-center gap-2">
            <label for="mail-from" class="w-14 shrink-0 text-sm text-ink-gray-5">From</label>
            <select id="mail-from" v-model="from" class="min-w-0 flex-1 border-none bg-transparent p-0 text-base text-ink-gray-9 focus:outline-none focus:ring-0">
              <option v-for="o in boot.mailboxes" :key="o.value" :value="o.value">{{ o.label }}</option>
            </select>
          </div>
          <div class="flex min-h-9 items-center gap-2 py-1">
            <span class="w-14 shrink-0 text-sm text-ink-gray-5">To</span>
            <EmailRecipients ref="toBox" v-model="to" label="To" />
            <Button size="sm" :variant="showCc ? 'subtle' : 'ghost'" label="CC" :aria-pressed="showCc" @click="toggle('cc')" />
            <Button size="sm" :variant="showBcc ? 'subtle' : 'ghost'" label="BCC" :aria-pressed="showBcc" @click="toggle('bcc')" />
          </div>
          <div v-if="showCc" class="flex min-h-9 items-center gap-2 py-1"><span class="w-14 shrink-0 text-sm text-ink-gray-5">CC</span><EmailRecipients ref="ccBox" v-model="cc" label="CC" /></div>
          <div v-if="showBcc" class="flex min-h-9 items-center gap-2 py-1"><span class="w-14 shrink-0 text-sm text-ink-gray-5">BCC</span><EmailRecipients ref="bccBox" v-model="bcc" label="BCC" /></div>
          <div class="flex min-h-9 items-center gap-2">
            <label for="mail-subject" class="w-14 shrink-0 text-sm text-ink-gray-5">Subject</label>
            <input id="mail-subject" v-model="subject" class="min-w-0 flex-1 border-none bg-transparent p-0 text-base text-ink-gray-9 focus:outline-none focus:ring-0" />
          </div>
        </div>

        <div class="overflow-y-auto border-t border-outline-gray-1 px-4 py-3 max-sm:!h-auto max-sm:flex-1 sm:px-6" :style="{ height: height + 'px' }" @click.self="editor().commands.focus()">
          <EditorContent class="email-html" />
        </div>
        <EditorTableMenu />

        <div v-if="unsubscribed.length" role="status" class="mx-4 mb-2 flex items-center gap-2 rounded-5 bg-surface-gray-2 px-3 py-2 text-sm text-ink-gray-7 sm:mx-6">
          <span class="lucide-info size-4 shrink-0"></span>{{ unsubscribed.join(', ') }} unsubscribed, so they won't receive this email.
        </div>
        <div v-if="attachments.length || uploading" class="flex flex-wrap items-center gap-2 px-4 pb-2 sm:px-6">
          <span v-for="(a, i) in attachments" :key="i" class="flex items-center gap-1.5 rounded-5 border border-outline-gray-2 py-1 pl-2 pr-1 text-base">
            <span class="lucide-paperclip size-3.5 text-ink-gray-5"></span><span class="max-w-60 truncate">{{ a.file_name }}</span>
            <button type="button" class="flex rounded-4 p-0.5 hover:bg-surface-gray-3" :aria-label="`Remove ${a.file_name}`" @click="detach(i)"><span class="lucide-x size-3.5"></span></button>
          </span>
          <span v-if="uploading" class="text-sm text-ink-gray-5">Uploading…</span>
        </div>

        <div class="flex items-center gap-1 overflow-x-auto border-t border-outline-gray-1 px-4 py-1.5 sm:px-6">
          <Button variant="ghost" icon="lucide-layout-template" tooltip="Insert Email Template" aria-label="Insert Email Template" @click="openTemplates" />
          <Button variant="ghost" icon="lucide-paperclip" tooltip="Attach a File" aria-label="Attach a File" @click="fileInput.click()" />
          <input ref="fileInput" type="file" multiple class="hidden" @change="attach" />
          <EditorFixedMenu :items="toolbar" class="shrink-0" />
          <Popover>
            <template #trigger><Button variant="ghost" icon="lucide-smile" tooltip="Insert Emoji" aria-label="Insert Emoji" /></template>
            <template #default="{ close }">
              <div class="grid grid-cols-8 gap-1 p-2">
                <button v-for="e in emojis" :key="e" type="button" class="size-8 rounded-4 text-xl hover:bg-surface-gray-2" @click="editor().chain().focus().insertContent(e).run(); close()">{{ e }}</button>
              </div>
            </template>
          </Popover>
        </div>
        <div class="flex flex-wrap items-center gap-2 border-t border-outline-gray-1 px-4 py-2.5 sm:px-6">
          <Button v-if="tools.ready" :label="tools.draft_ready ? 'Draft ready' : 'Draft reply'" icon-left="lucide-sparkles" @click="openDraft" />
          <Button v-if="tools.polish" label="Fix grammar" icon-left="lucide-spell-check" :loading="checking" :disabled="empty" @click="openGrammar" />
          <Button v-if="tools.insert_price" label="Insert price" icon-left="lucide-tag" @click="openPrices" />
          <div class="ml-auto flex items-center gap-2">
            <Button variant="ghost" label="Discard" @click="discard" />
            <div class="flex">
              <Button variant="solid" class="rounded-r-none" :label="`Send (${isMac ? '⌘' : 'Ctrl+'}⏎)`" :loading="sending" :disabled="blocked" @click="send()" />
              <ScheduleSend :disabled="blocked" @schedule="send" />
            </div>
          </div>
        </div>
      </div>
    </Editor>

    <Dialog v-model:open="templatesOpen" title="Email Templates" size="4xl">
      <TextInput v-model="templateQuery" placeholder="Search" aria-label="Search templates"><template #prefix><span class="lucide-search size-4 text-ink-gray-4"></span></template></TextInput>
      <div class="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-3">
        <button v-for="t in templateHits" :key="t.name" type="button" class="flex h-48 flex-col gap-2 overflow-hidden rounded-5 border border-outline-gray-2 p-3 text-left hover:bg-surface-gray-2" @click="useTemplate(t)">
          <span class="w-full border-b border-outline-gray-2 pb-2 text-base-semibold">{{ t.name }}</span>
          <span v-if="t.subject" class="text-sm text-ink-gray-5">Subject: {{ t.subject }}</span>
          <span class="email-html text-sm text-ink-gray-6" v-html="clean((t.use_html && t.response_html) || t.response || '')"></span>
        </button>
      </div>
      <div v-if="!templateHits.length" class="py-10 text-center text-ink-gray-5">No templates</div>
    </Dialog>

    <Dialog v-model:open="draftOpen" title="Draft reply">
      <div v-if="tools.asked?.length" class="mb-3 text-base text-ink-gray-7">
        <div class="mb-1 text-sm text-ink-gray-5">Customer asked</div>
        <ul class="list-disc space-y-1 pl-5"><li v-for="(q, i) in tools.asked" :key="i">{{ q }}</li></ul>
      </div>
      <Textarea v-model="points" :rows="4" aria-label="What you want to say" />
      <template #actions>
        <div class="flex justify-end gap-2">
          <Button label="Cancel" @click="draftOpen = false" />
          <Button variant="solid" label="Write" :loading="drafting" :disabled="!points.trim() && !tools.draft_ready" @click="makeDraft" />
        </div>
      </template>
    </Dialog>

    <Dialog v-model:open="grammarOpen" title="Fix grammar" size="2xl">
      <div class="flex flex-col gap-3">
        <div v-for="f in fixes" :key="f.index" class="grid gap-2 sm:grid-cols-2">
          <div class="whitespace-pre-line rounded-6 bg-surface-gray-1 p-3 text-p-base">{{ f.before }}</div>
          <div class="whitespace-pre-line rounded-6 bg-surface-green-2 p-3 text-p-base">{{ f.after }}</div>
        </div>
      </div>
      <template #actions>
        <div class="flex justify-end gap-2"><Button label="Keep mine" @click="grammarOpen = false" /><Button variant="solid" label="Use fixed" @click="useFixes" /></div>
      </template>
    </Dialog>

    <Dialog v-model:open="priceOpen" title="Insert price">
      <TextInput v-model="priceQuery" placeholder="Search" aria-label="Search products" />
      <div class="mt-3 flex max-h-72 flex-col gap-1 overflow-y-auto">
        <button v-for="o in priceHits" :key="o.item_code + o.serial_no" type="button" class="rounded-5 px-3 py-2 text-left text-base hover:bg-surface-gray-2" @click="insertPrice(o)">{{ o.label }}</button>
        <div v-if="prices && !priceHits.length" class="py-8 text-center text-ink-gray-5">No products</div>
      </div>
    </Dialog>
  </div>
</template>
