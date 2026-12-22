<script setup>
defineProps({ label: String })
</script>

<template>
  <div class="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 border-b border-outline-gray-1 py-3.5 last:border-0">
    <div class="text-base text-ink-gray-9">{{ label }}</div>
    <slot />
  </div>
</template>
