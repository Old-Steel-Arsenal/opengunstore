<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { Avatar, Badge, Button } from 'frappe-ui'
import { app, crm, fail } from '../api.js'
import { timeLabel } from '../format.js'
import CustomerCard from '../components/CustomerCard.vue'
import MemoryCard from '../components/MemoryCard.vue'

const props = defineProps({ contact: String })
const router = useRouter()
const c = ref(null)
const problem = ref('')
app('person', { contact: props.contact }).then((p) => (c.value = p)).catch((e) => (problem.value = e.message))
const starting = ref(false)
async function write() {   // the old CRM's Email button on a contact: their open conversation, or a new one
  starting.value = true
  await crm('open_deal', { contact: props.contact }).then((deal) => router.push('/c/' + encodeURIComponent(deal))).catch(fail)
  starting.value = false
}
const heading = 'mb-2 text-sm-medium uppercase tracking-wide text-ink-gray-5'
</script>

<template>
  <div v-if="problem" role="alert" class="p-10 text-center text-ink-gray-6">{{ problem }} <router-link to="/customers" class="underline">Customers</router-link></div>
  <div v-else-if="!c" class="p-10 text-center text-ink-gray-5">Loading…</div>
  <div v-else class="h-full overflow-y-auto">
    <div class="mx-auto max-w-4xl px-4 py-5 sm:px-6">
      <Button variant="ghost" label="Customers" icon-left="lucide-arrow-left" @click="router.push('/customers')" />
      <div class="mt-3 flex flex-wrap items-center gap-4">
        <Avatar :label="c.title" size="2xl" />
        <div class="min-w-0 flex-1"><h1 class="break-words text-2xl-semibold">{{ c.title }}</h1><div class="break-words text-base text-ink-gray-6">{{ [c.email !== c.title && c.email, c.phone].filter(Boolean).join(' · ') }}</div></div>
        <Button v-if="c.email" variant="solid" label="Email" icon-left="lucide-mail" :loading="starting" @click="write" />
        <a v-if="c.customer" :href="'/app/customer/' + encodeURIComponent(c.customer.customer)" target="_blank"><Button label="Open in POS" icon-right="lucide-external-link" /></a>
      </div>
      <div class="mt-6 grid gap-8 md:grid-cols-[3fr_2fr]">
        <section>
          <h2 :class="heading">Conversations</h2>
          <router-link v-for="x in c.conversations" :key="x.name" :to="'/c/' + encodeURIComponent(x.name)" class="flex items-start gap-3 border-t border-outline-gray-1 py-2.5 text-base hover:bg-surface-gray-1">
            <span class="min-w-0 flex-1"><span class="block truncate">{{ x.subject }}</span><span class="line-clamp-2 text-ink-gray-5">{{ x.text }}</span></span>
            <span class="shrink-0 text-right text-sm text-ink-gray-5"><Badge v-if="x.finished" :label="x.status === 'Done' ? 'Closed' : x.status" size="sm" /><span class="block">{{ timeLabel(x.modified) }}</span><span class="block">{{ x.assignees.map((a) => a.name).join(', ') }}</span></span>
          </router-link>
          <div v-if="!c.conversations.length" class="text-base text-ink-gray-5">None</div>
        </section>
        <div class="flex flex-col gap-6">
          <section v-if="c.customer"><h2 :class="heading">Store</h2><CustomerCard :card="c.customer" /></section>
          <MemoryCard v-if="c.conversations.length" doctype="CRM Deal" :name="c.conversations[0].name" :summary="false" />
        </div>
      </div>
    </div>
  </div>
</template>
