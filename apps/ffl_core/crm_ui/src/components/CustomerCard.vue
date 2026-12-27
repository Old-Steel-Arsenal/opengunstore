<script setup>
import { computed } from 'vue'
import { Badge } from 'frappe-ui'
import { dateLabel, money } from '../format.js'

const props = defineProps({ card: Object })
const alerts = computed(() => props.card.flags.alerts.map((a) => a.message))
const badFfl = computed(() => { const f = props.card.ffl; return f.is_dealer && (!f.on_file ? 'FFL not on file' : f.expired && 'FFL expired') })
const facts = computed(() => [
  ['Spent', money(props.card.lifetime_spend)],
  props.card.ffl.is_dealer && !badFfl.value && props.card.ffl.expiry_date && ['FFL expires', dateLabel(props.card.ffl.expiry_date)],
  props.card.flags.tags.length && ['Tags', props.card.flags.tags.join(', ')],
].filter(Boolean))
const orders = computed(() => [
  ...props.card.open_orders.map((o) => ({ key: 'o' + o.sales_invoice, name: o.sales_invoice, href: `/app/sales-invoice/${o.sales_invoice}`, date: o.posting_date, total: o.grand_total, open: 'Open', due: o.outstanding_amount })),
  ...props.card.web_orders.map((o) => ({ key: 'w' + o.name, name: o.name, href: `/app/woo-online-order/${o.name}`, date: o.date, total: o.grand_total, open: o.status })),
  ...props.card.orders.filter((o) => !props.card.open_orders.some((p) => p.sales_invoice === o.name)).map((o) => ({ key: o.name, name: o.name, href: `/app/${o.doctype.toLowerCase().replace(/ /g, '-')}/${o.name}`, date: o.posting_date, total: o.grand_total, open: o.is_return ? 'Return' : '' })),
])
</script>

<template>
  <div class="flex flex-col gap-3 text-base">
    <div class="flex flex-wrap gap-1.5 empty:hidden">
      <Badge v-if="card.flags.banned" label="Banned" theme="red" />
      <Badge v-if="badFfl" :label="badFfl" theme="red" />
    </div>
    <div v-if="card.flags.status_reason || alerts.length" class="text-ink-red-7">{{ [card.flags.status_reason, ...alerts].filter(Boolean).join(' · ') }}</div>
    <div v-for="[label, value] in facts" :key="label" class="flex justify-between gap-3"><span class="shrink-0 text-ink-gray-5">{{ label }}</span><span class="text-right">{{ value }}</span></div>
    <div v-for="h in card.holds || []" :key="h.serial" class="min-w-0"><span class="block break-words">{{ h.serial }}</span><span class="text-sm text-ink-gray-5">Held until {{ h.expires_label }}</span></div>
    <a v-for="o in orders" :key="o.key" :href="o.href" target="_blank" class="flex items-baseline justify-between gap-2 hover:underline">
      <span class="min-w-0"><span class="block break-words">{{ o.name }}</span><span class="text-sm text-ink-gray-5">{{ [dateLabel(o.date), o.due > 0 ? '' : o.open].filter(Boolean).join(', ') }}<span v-if="o.due > 0" class="text-ink-amber-7">, {{ money(o.due) }} due</span></span></span>
      <span class="shrink-0 tabular-nums">{{ money(o.total) }}</span>
    </a>
  </div>
</template>
