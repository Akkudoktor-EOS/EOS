<script setup lang="ts">
/** Line icon of a device in the plan and on the appliance page. */
defineProps<{ kind: string }>()
</script>

<template>
  <svg class="device-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <template v-if="kind === 'battery'"><rect x="6" y="5" width="12" height="16" rx="2" /><path d="M10 5V3h4v2M9.5 17h5M9.5 13.5h5" /></template>
    <template v-else-if="kind === 'car'"><path d="M4 17H2v-5l3-2 2.5-5h7L18 10l3 1.5V17h-2M8 17h8M5 10h13" /><circle cx="6" cy="17" r="2" /><circle cx="18" cy="17" r="2" /></template>
    <template v-else-if="kind === 'heat'"><path d="M12 3c.5 3.5 5 5.5 5 10a5 5 0 0 1-10 0c0-2 .8-3.2 2-4.5.2 1.8 1 2.8 2 3 .3-3-.5-5.5 1-8.5z" /></template>
    <template v-else-if="kind === 'price'"><path d="M3 12V4h8l10 10-8 8-10-10z" /><circle cx="7.5" cy="8.5" r="1" /></template>
    <template v-else-if="kind === 'dishwasher'"><rect x="4" y="3" width="16" height="18" rx="2" /><path d="M4 8h16M7 5.5h3M16.5 5.5h.01M12 11v2M8 13h8a4 4 0 0 1-8 0M9 19h6" /></template>
    <template v-else-if="kind === 'washer'"><rect x="4" y="3" width="16" height="18" rx="2" /><circle cx="12" cy="14" r="4.5" /><path d="M7 6h3M16.5 6h.01M8 14.5c1.5-1.5 2.5 1 4 0s2.5-1.5 4 0" /></template>
    <template v-else-if="kind === 'dryer'"><rect x="4" y="3" width="16" height="18" rx="2" /><circle cx="12" cy="14" r="4.5" /><path d="M7 6h3M16.5 6h.01M10.5 12c-1 1.5 1 2.5 0 4M13.5 12c-1 1.5 1 2.5 0 4" /></template>
    <template v-else-if="kind === 'water_heater'"><rect x="6" y="2.5" width="12" height="15" rx="3" /><path d="M9.5 17.5v4M14.5 17.5v4M12 6c-2.5 3-2.5 6 0 6s2.5-3 0-6" /></template>
    <template v-else-if="kind === 'pump'"><circle cx="11" cy="13" r="6" /><path d="M11 7h9v4h-3M5 13H2M11 13l3-2M11 13l-3-2M11 13v3.5M6 21h10" /></template>
    <template v-else><path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0V8M12 17v4" /></template>
  </svg>
</template>
