<script setup>
import { computed } from 'vue'
import { Badge } from 'frappe-ui'
import { dateLabel, money } from '../format.js'

const props = defineProps({ card: Object })
const alerts = computed(() => props.card.flags.alerts.map((a) => a.message))
const ffl = computed(() => {
  const f = props.card.ffl
  if (!f.is_dealer) return null
  return !f.on_file ? { label: 'FFL not on file', theme: 'red' } : f.expired ? { label: 'FFL expired', theme: 'red' } : { label: 'FFL to ' + dateLabel(f.expiry_date), theme: 'green' }
})
const orders = computed(() => [
  ...props.card.open_orders.map((o) => ({ key: 'o' + o.sales_invoice, name: o.sales_invoice, href: `/app/sales-invoice/${o.sales_invoice}`, date: o.posting_date, total: o.grand_total, open: o.outstanding_amount > 0 ? money(o.outstanding_amount) + ' due' : 'Open' })),
  ...props.card.web_orders.map((o) => ({ key: 'w' + o.name, name: o.name, href: `/app/woo-online-order/${o.name}`, date: o.date, total: o.grand_total, open: o.status })),
  ...props.card.orders.filter((o) => !props.card.open_orders.some((p) => p.sales_invoice === o.name)).map((o) => ({ key: o.name, name: o.name, href: `/app/${o.doctype.toLowerCase().replace(/ /g, '-')}/${o.name}`, date: o.posting_date, total: o.grand_total, open: o.is_return ? 'Return' : '' })),
])
</script>

<template>
  <div class="flex flex-col gap-3 text-base">
    <div class="flex flex-wrap gap-1.5 empty:hidden">
      <Badge v-if="card.flags.banned" label="Banned" theme="red" />
      <Badge v-if="ffl" v-bind="ffl" />
      <Badge v-for="t in card.flags.tags" :key="t" :label="t" />
    </div>
    <div v-if="card.flags.status_reason || alerts.length" class="text-ink-red-7">{{ [card.flags.status_reason, ...alerts].filter(Boolean).join(' · ') }}</div>
    <div class="flex justify-between"><span class="text-ink-gray-5">Spent</span><span class="text-base-medium">{{ money(card.lifetime_spend) }}</span></div>
    <div v-for="h in card.holds || []" :key="h.serial" class="min-w-0"><span class="block truncate">{{ h.serial }}</span><span class="text-sm text-ink-gray-5">Held until {{ h.expires_label }}</span></div>
    <a v-for="o in orders" :key="o.key" :href="o.href" target="_blank" class="flex items-baseline justify-between gap-2 hover:underline">
      <span class="min-w-0"><span class="block truncate">{{ o.name }}</span><span class="text-sm text-ink-gray-5">{{ dateLabel(o.date) }}<span v-if="o.open" class="text-ink-amber-7"> · {{ o.open }}</span></span></span>
      <span class="shrink-0">{{ money(o.total) }}</span>
    </a>
  </div>
</template>
