<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useOverviewStore } from '@/stores/overview'
import { consumerEnabled } from '@/utils/devicePage'
import type { PlanRange } from '@/utils/planOverview'

/**
 * EOS plan of the last 3 hours and the next 12 hours, 24 hours or 3 days: grid price, battery, car and heat
 * pump on one time axis, and the collapsible list of what happens next. Only what exists is drawn, and a
 * range appears only while the plan reaches into it.
 */
const { host, snapshot, now, plan, forecast, planRange } = useOverviewStore()
const { t } = host

// The heat pump plan, the prices beyond the plan and the outlook come from the forecast overview that the
// Forecasts page reads as well; without it the panel shows what the snapshot holds.
const overview = computed(() => forecast.data.value?.overview ?? null)
const ranges = computed(() => plan.ranges(snapshot.value, now.value, overview.value))
// A range the plan no longer reaches falls back to the longest shorter one.
const range = computed(() => [...ranges.value].reverse().find(hours => hours <= planRange.value) ?? ranges.value[0]!)
const board = computed(() => plan.board(snapshot.value, now.value, range.value, overview.value))
const events = computed(() => plan.events(snapshot.value))
const selected = ref<string | null>(null)
const choose = (hours: PlanRange) => { planRange.value = hours }
const detail = computed(() => (selected.value ? board.value?.info.get(selected.value) : undefined) ?? t('plan.track_hint'))
// An answer without an overview (EOS without the endpoint, a read error) is tried again when the page is opened.
onMounted(() => (forecast.data.value?.overview ? forecast.refreshIfStale() : void forecast.load()))
watch(snapshot, () => forecast.refreshIfStale())
const car = computed(() => consumerEnabled(snapshot.value, 'car'))

// Opened or closed is a per-viewer convenience; blocked storage keeps the list open.
const STORAGE = 'eos-energiezentrale.next-events-open'
function stored(): boolean {
  try {
    return globalThis.localStorage?.getItem(STORAGE) !== '0'
  } catch {
    return true
  }
}
const open = ref(stored())
watch(open, value => {
  try {
    globalThis.localStorage?.setItem(STORAGE, value ? '1' : '0')
  } catch {
    // Storage unavailable: the choice lasts until the page is reloaded.
  }
})
const toggled = (event: Event) => { open.value = (event.target as HTMLDetailsElement).open }
</script>

<template>
  <section id="plan-panel" class="plan-panel">
    <div class="panel-heading">
      <h2>{{ t('plan.next_title', { range: t(`plan.range_${range}`) }) }}</h2>
      <div v-if="ranges.length > 1" class="plan-ranges" role="group" :aria-label="t('plan.range')">
        <button v-for="hours in ranges" :key="hours" type="button" :data-range="hours" :aria-pressed="hours === range" @click="choose(hours)">{{ t(`plan.range_${hours}`) }}</button>
      </div>
    </div>
    <template v-if="board">
      <div class="plan-track-wrap" role="group" :aria-label="t('plan.aria')">
        <div v-if="board.price" class="plan-lane" data-lane="price">
          <p class="plan-lane-title">{{ t('plan.lane_price') }}<span>{{ t('plan.price_scale', { low: board.price.low, high: board.price.high }) }}</span></p>
          <div class="plan-strip">
            <button
              v-for="cell in board.price.cells"
              :key="cell.id"
              type="button"
              class="price-cell"
              :class="{ estimated: cell.estimated }"
              :style="cell.style"
              :aria-label="cell.info"
              :aria-pressed="selected === cell.id"
              @click="selected = cell.id"
            />
          </div>
        </div>
        <div v-for="lane in board.lanes" :key="lane.id" class="plan-lane" :data-lane="lane.id">
          <p class="plan-lane-title">{{ lane.title }}</p>
          <div v-if="lane.kind === 'mode'" class="plan-track">
            <button
              v-for="segment in lane.segments"
              :key="segment.id"
              type="button"
              class="mode-segment"
              :class="{ future: segment.future }"
              :style="segment.style"
              :aria-label="segment.aria"
              :aria-pressed="selected === segment.id"
              @click="selected = segment.id"
            >
              <span v-if="segment.label">{{ segment.label }}</span>
            </button>
          </div>
          <div v-else class="plan-bars">
            <button
              v-for="segment in [...lane.segments, ...lane.actual]"
              :key="segment.id"
              type="button"
              class="plan-bar"
              :class="[segment.part === 'actual' ? 'actual' : 'planned', { future: segment.future }]"
              :style="segment.style"
              :aria-label="segment.aria"
              :aria-pressed="selected === segment.id"
              @click="selected = segment.id"
            />
          </div>
        </div>
        <span v-if="board.outlook" class="plan-outlook" :style="{ left: board.outlook }" aria-hidden="true" />
        <span class="plan-now" :style="{ left: board.now }" aria-hidden="true" />
      </div>
      <div class="plan-axis" aria-hidden="true"><span v-for="tick in board.axis" :key="tick.left" :style="{ left: tick.left }">{{ tick.label }}</span></div>
      <div class="mode-legend"><span v-for="[label, color] in board.legend" :key="label"><i :style="{ '--mode': `var(--${color})` }" />{{ label }}</span></div>
      <p v-if="board.outlook" class="footnote plan-outlook-note">{{ t('plan.outlook_note') }}</p>
    </template>
    <p v-else class="footnote">{{ t('plan.no_valid') }}</p>
    <p class="mode-detail" aria-live="polite">{{ detail }}</p>
    <details class="next-details" :open="open" @toggle="toggled">
      <summary class="list-title"><span>{{ t('plan.what_next') }}</span><span v-if="events.length" class="tag">{{ events.length }}</span></summary>
      <div class="list">
        <div v-for="event in events" :key="event.key" class="row">
          <span><b>{{ event.text }}</b><template v-if="event.detail"><br><small>{{ event.detail }}</small></template></span>
          <span class="tag">{{ event.time }}</span>
        </div>
        <p v-if="!events.length" class="footnote">{{ t('status.no_next_mode') }}</p>
      </div>
    </details>
    <a v-if="car" class="plan-link" href="#car">{{ t('plan.car_link') }}</a>
  </section>
</template>
