<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import DeviceIcon from '@/components/overview/DeviceIcon.vue'
import { useOverviewStore } from '@/stores/overview'
import { consumerEnabled } from '@/utils/devicePage'
import { createFormat } from '@/utils/format'
import { costRows } from '@/utils/planValue'
import { PLAN_DEFAULT, type BandSegment, type PlanRange } from '@/utils/planOverview'

/**
 * "What happens when?": the grid price and one band per device (storage, vehicles, heat pump, appliances) on
 * a common time axis, for the next 24 hours or the range the viewer chooses, and the collapsible list of what
 * happens next. The bands show at once; the heat pump, the prices and the outlook join when the forecast
 * overview of EOS arrives (it takes a while), and without it the panel shows what the snapshot holds. A folded
 * list below says what the objective of the plan is made of, once EOS has delivered its parts.
 */
const { host, snapshot, now, plan, forecast, planRange } = useOverviewStore()
const { t } = host

// The width decides which labels fit; without layout (tests) a common desktop width applies.
const area = useTemplateRef<HTMLElement>('area')
const width = ref(900)
let observer: ResizeObserver | null = null
watch(area, element => {
  observer?.disconnect()
  if (!element || typeof ResizeObserver !== 'function') return
  observer = new ResizeObserver(() => { if (element.clientWidth) width.value = element.clientWidth })
  observer.observe(element)
})
onBeforeUnmount(() => observer?.disconnect())

const overview = computed(() => forecast.data.value?.overview ?? null)
const offered = computed(() => plan.ranges(snapshot.value, now.value, overview.value))
// A range the plan does not offer falls back to the longest shorter one, and to the usual 24 hours.
const range = computed(() => [...offered.value].reverse().find(hours => hours <= planRange.value) ?? PLAN_DEFAULT)
const view = computed(() => plan.bands(snapshot.value, now.value, width.value, range.value, overview.value))
// Only a plan that holds something to switch has ranges to choose from.
const ranges = computed(() => (view.value?.valid ? offered.value : []))
// EOS may have planned although nothing is set up that the plan could switch.
const planned = computed(() => snapshot.value.eos_status === 'plan_available')
const events = computed(() => plan.events(snapshot.value))
// The parts of the objective that are not zero; the list stays folded until the viewer opens it.
const format = createFormat(host, () => overview.value?.timezone ?? snapshot.value.zone)
const cost = computed(() => costRows({ t, decimal: host.decimal, format, lookup: host.lookup }, forecast.data.value?.plan_value?.objective))
const selected = ref<string | null>(null)
const detail = computed(() => (selected.value ? view.value?.info.get(selected.value) : undefined) ?? t('plan.track_hint'))
const choose = (hours: PlanRange) => { planRange.value = hours }
// The page may have been opened before EOS answered, or the answer had no overview: try again, but never cancel a
// read that is running, which the Forecasts page may have started.
onMounted(() => (forecast.data.value?.overview ? forecast.refreshIfStale() : void forecast.load()))
watch(snapshot, () => forecast.refreshIfStale())
const car = computed(() => consumerEnabled(snapshot.value, 'car'))
// About 6.6 px per character and the padding; a cut-off label would be worse than none.
const fits = (segment: BandSegment) => segment.label.length * 6.6 + 14 <= segment.share * width.value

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
      <h2>{{ t('plan.next_title') }}</h2>
      <div v-if="ranges.length > 1" class="plan-ranges" role="group" :aria-label="t('plan.range')">
        <button v-for="hours in ranges" :key="hours" type="button" :data-range="hours" :aria-pressed="hours === range" @click="choose(hours)">{{ t(`plan.range_${hours}`) }}</button>
      </div>
      <div v-if="view" class="mode-legend">
        <span v-if="view.price" class="price-scale"><i class="price-swatch" />{{ t('plan.price_scale', { low: view.price.low, high: view.price.high }) }}</span>
        <span v-for="item in view.legend" :key="`${item.tone}:${item.label}`"><i class="band-tone" :data-tone="item.tone" />{{ item.label }}</span>
      </div>
    </div>
    <div v-if="view" class="bands">
      <div v-if="view.price" class="band" data-band="price">
        <a class="band-name" href="#forecasts" :title="t('plan.lane_price')" :aria-label="t('plan.lane_price')"><DeviceIcon kind="price" /><span>{{ t('plan.lane_price') }}</span></a>
        <div class="plan-strip" role="group" :aria-label="t('plan.lane_price')">
          <button
            v-for="cell in view.price.cells"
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
      <div v-for="band in view.bands" :key="band.id" class="band" :data-band="band.id">
        <a class="band-name" :href="band.href" :title="band.name" :aria-label="band.name"><DeviceIcon :kind="band.icon" /><span>{{ band.name }}</span></a>
        <div v-if="band.kind === 'mode'" class="plan-track" role="group" :aria-label="`${band.name} · ${t('timeline.aria')}`">
          <button
            v-for="segment in band.segments"
            :key="segment.id"
            type="button"
            class="mode-segment band-tone"
            :data-tone="segment.tone"
            :style="segment.style"
            :aria-label="segment.info"
            :aria-pressed="selected === segment.id"
            @click="selected = segment.id"
          >
            <span v-if="fits(segment)">{{ segment.label }}</span>
          </button>
        </div>
        <div v-else class="plan-bars" role="group" :aria-label="band.name">
          <button
            v-for="segment in [...band.segments, ...band.actual]"
            :key="segment.id"
            type="button"
            class="plan-bar band-tone"
            :class="[segment.part === 'actual' ? 'actual' : 'planned', { future: segment.future }]"
            :data-tone="segment.tone"
            :style="segment.style"
            :aria-label="segment.info"
            :aria-pressed="selected === segment.id"
            @click="selected = segment.id"
          />
        </div>
      </div>
      <div ref="area" class="band-lines" aria-hidden="true">
        <span v-for="day in view.axis.days.filter(item => !item.first)" :key="day.left" class="band-day" :style="{ left: day.left }" />
        <span v-if="view.outlook" class="band-outlook" :style="{ left: view.outlook }" />
        <span class="plan-now" :style="{ left: view.axis.now }" />
      </div>
      <div class="plan-axis" aria-hidden="true">
        <span v-for="tick in view.axis.ticks" :key="tick.left" :style="{ left: tick.left }">{{ tick.label }}</span>
        <b class="band-now" :style="{ left: view.axis.now }">{{ t('chart.now') }}</b>
        <b v-for="day in view.axis.days" :key="day.left" class="band-dayname" :style="{ left: day.left }">{{ day.label }}</b>
      </div>
    </div>
    <p v-if="view?.outlook" class="footnote plan-outlook-note">{{ t('plan.outlook_note') }}</p>
    <p v-if="!view?.valid" class="footnote">{{ t(planned ? 'plan.nothing_to_switch' : 'plan.no_valid') }}</p>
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
    <details v-if="cost.length" class="cost-details" data-cost>
      <summary class="list-title"><span>{{ t('plan.cost_title') }}</span></summary>
      <div class="list">
        <p class="footnote">{{ t('plan.cost_intro') }}</p>
        <div v-for="row in cost" :key="row.id" class="row" :class="{ total: row.total }" :data-cost-row="row.id">
          <span>{{ row.label }}</span><span class="tag">{{ row.text }}</span>
        </div>
      </div>
    </details>
    <div class="plan-links">
      <a v-if="car" class="plan-link" href="#car">{{ t('plan.car_link') }}</a>
      <a class="plan-link" href="#appliances">{{ t('plan.appliances_link') }}</a>
    </div>
  </section>
</template>
