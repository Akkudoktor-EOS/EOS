<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { Host } from '@/types/host'
import type { ConsumerOption, ItemKind, OverviewItem, TilePeriod } from '@/types/overview'
import { BLOCKS, CONSUMER_TILES, LIVE_TILES, MAX_ITEMS, PERIOD_TILES, periodsOf, vehicleOptions, type OverviewTiles } from '@/utils/overviewTiles'

/** Choice of a new start page element: kind and, depending on it, period, consumer or vehicle. */
const props = defineProps<{
  host: Host
  tiles: OverviewTiles
  consumers: readonly ConsumerOption[]
  has: (item: OverviewItem) => boolean
  full: boolean
}>()
const emit = defineEmits<{ add: [item: OverviewItem]; cancel: [] }>()
const t = props.host.t

const vehicles = computed(() => vehicleOptions(props.consumers))
const kind = ref<ItemKind>('price_now')
const period = ref<TilePeriod>('month')
const consumer = ref('total')
const vehicle = ref(vehicles.value[0]?.key ?? 'car')
const periods = computed(() => periodsOf(kind.value))
// A period the new kind does not allow, e.g. "today" for a projection, falls back to its first one.
watch(periods, allowed => { if (!allowed.includes(period.value)) period.value = allowed[0] ?? 'month' })

const candidate = computed<OverviewItem>(() => {
  if (kind.value === 'vehicle') return { id: 'vehicle', consumer: vehicle.value }
  if (!PERIOD_TILES.includes(kind.value)) return { id: kind.value }
  return CONSUMER_TILES.includes(kind.value) ? { id: kind.value, period: period.value, consumer: consumer.value } : { id: kind.value, period: period.value }
})
const present = computed(() => props.has(candidate.value))
const groups = computed(() => [
  { label: t('overview.group_blocks'), kinds: BLOCKS },
  { label: t('overview.group_live'), kinds: LIVE_TILES },
  ...(vehicles.value.length ? [{ label: t('overview.group_vehicle'), kinds: ['vehicle'] as const }] : []),
  { label: t('overview.group_period'), kinds: PERIOD_TILES },
])
const root = ref<HTMLElement | null>(null)
onMounted(() => root.value?.querySelector('select')?.focus())
</script>

<template>
  <div ref="root" class="tile-picker" role="group" :aria-label="t('overview.add')">
    <div class="fields">
      <label>{{ t('overview.kind') }}
        <select v-model="kind" name="overview_kind">
          <optgroup v-for="group in groups" :key="group.label" :label="group.label">
            <option v-for="item in group.kinds" :key="item" :value="item">{{ t(`overview.kind_${item}`) }}</option>
          </optgroup>
        </select>
      </label>
      <label v-if="PERIOD_TILES.includes(kind)">{{ t('overview.period') }}
        <select v-model="period" name="overview_period">
          <option v-for="item in periods" :key="item" :value="item">{{ t(`overview.period_option_${item}`) }}</option>
        </select>
      </label>
      <label v-if="CONSUMER_TILES.includes(kind)">{{ t('overview.consumer') }}
        <select v-model="consumer" name="overview_consumer">
          <option v-for="item in consumers" :key="item.key" :value="item.key">{{ tiles.consumerName(item.key, consumers) }}</option>
        </select>
      </label>
      <label v-if="kind === 'vehicle' && vehicles.length > 1">{{ t('overview.vehicle') }}
        <select v-model="vehicle" name="overview_vehicle">
          <option v-for="item in vehicles" :key="item.key" :value="item.key">{{ tiles.consumerName(item.key, consumers) }}</option>
        </select>
      </label>
    </div>
    <p v-if="full" class="footnote">{{ t('overview.full', { count: MAX_ITEMS }) }}</p>
    <p v-else-if="present" class="footnote">{{ t('overview.present') }}</p>
    <div class="status-actions">
      <button type="button" class="btn primary" data-layout-action="add" :disabled="full || present" @click="emit('add', candidate)">{{ t('overview.add') }}</button>
      <button type="button" class="btn ghost" data-layout-action="close-picker" @click="emit('cancel')">{{ t('overview.close_picker') }}</button>
    </div>
  </div>
</template>
