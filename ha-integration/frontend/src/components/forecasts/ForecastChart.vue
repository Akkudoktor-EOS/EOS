<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useForecastsStore } from '@/stores/forecasts'
import { areaPath, axisOf, bandPath, bars, dayStarts, HOUR, linePath, medianStep, sampleAt, stepPath } from '@/utils/forecastGeometry'
import type { ChartSpec } from '@/utils/forecastTabs'

/**
 * One time chart of the Forecasts page: lines, steps, areas, bars, spreads and plan modes over a
 * fixed time window. Values under the pointer, on touch and with the arrow keys; Escape or
 * leaving the chart hides them.
 */
const props = defineProps<{ spec: ChartSpec; start: number; end: number; now: number }>()
const { host, format } = useForecastsStore()
const { t } = host

const model = computed(() => {
  const { spec, start, end, now } = props
  const length = end - start
  if (length <= 0) return null
  let low = Infinity
  let high = -Infinity
  const include = (value: number) => {
    if (value < low) low = value
    if (value > high) high = value
  }
  for (const item of spec.series) for (const point of item.points) include(point[1])
  for (const item of spec.bands) {
    for (const row of item.rows) {
      include(row[1])
      include(row[2])
    }
  }
  for (const guide of spec.guides) include(guide.value)
  if (!Number.isFinite(low)) return null
  if (spec.zero) include(0)
  const axis = axisOf(low, high)
  const x = (time: number) => ((time - start) / length) * 100
  const y = (value: number) => 98 - ((value - axis.min) / (axis.max - axis.min)) * 96
  const base = y(Math.max(axis.min, 0))
  const step = (axis.ticks[1] ?? 1) - (axis.ticks[0] ?? 0)
  const digits = step >= 1 ? 0 : step >= 0.1 ? 1 : 2
  return {
    ticks: axis.ticks.map(value => ({ value, y: y(value), label: host.decimal(value, digits) })),
    series: spec.series.map(item => {
      const size = medianStep(item.points)
      return {
        item,
        step: size,
        line: item.kind === 'bars' ? '' : item.kind === 'step' ? stepPath(item.points, x, y, size) : linePath(item.points, x, y),
        area: item.kind === 'area' ? areaPath(item.points, x, y, base) : '',
        bars: item.kind === 'bars' ? bars(item.points, x, y, base, size) : [],
      }
    }),
    bands: spec.bands.map(item => ({ item, d: bandPath(item.rows, x, y) })),
    spans: spec.spans.map(item => ({
      item,
      // Only the parts inside the window; a thin span stays visible.
      rects: item.spans
        .filter(span => span.to > start && span.from < end)
        .map(span => ({ x: x(Math.max(span.from, start)), width: Math.max(x(Math.min(span.to, end)) - x(Math.max(span.from, start)), 0.3) })),
    })),
    guides: spec.guides.map(item => ({ item, y: y(item.value) })),
    days: dayStarts(start, end, format.dayKey).map(stamp => ({ x: x(stamp), label: format.date(stamp, { weekday: 'short', day: 'numeric', month: 'numeric' }) })),
    now: now >= start && now <= end ? x(now) : null,
    marker: spec.marker && spec.marker.time >= start && spec.marker.time <= end ? x(spec.marker.time) : null,
  }
})

/** Position of the probe across the chart, 0 (start) to 1 (end); null when hidden. */
const ratio = ref<number | null>(null)
const plot = ref<HTMLElement | null>(null)
const tooltip = ref<HTMLElement | null>(null)
const tooltipLeft = ref('0px')

const probe = computed(() => {
  const current = model.value
  if (!current || ratio.value === null) return null
  const stamp = props.start + ratio.value * (props.end - props.start)
  return {
    time: format.date(stamp, { weekday: 'short', hour: '2-digit', minute: '2-digit' }),
    rows: current.series.map(entry => {
      const sample = sampleAt(entry.item.points, stamp, entry.step)
      return { id: entry.item.id, label: entry.item.label, color: entry.item.color, value: sample ? entry.item.text(sample[1]) : '—' }
    }),
  }
})

// Keep the tooltip inside the plot next to the crosshair.
watch(probe, async () => {
  await nextTick()
  if (!plot.value || !tooltip.value || ratio.value === null) return
  const width = plot.value.clientWidth
  tooltipLeft.value = `${Math.max(4, Math.min(width - tooltip.value.offsetWidth - 4, ratio.value * width + 12))}px`
})

const show = (value: number) => { ratio.value = Math.max(0, Math.min(1, value)) }
const hide = () => { ratio.value = null }
function pointer(event: PointerEvent) {
  const box = (event.currentTarget as Element).getBoundingClientRect()
  if (box.width > 0) show((event.clientX - box.left) / box.width)
}
function key(event: KeyboardEvent) {
  if (event.key === 'Escape') return hide()
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  // One step is one hour.
  const current = ratio.value ?? 0.5
  show(event.key === 'Home' ? 0 : event.key === 'End' ? 1 : current + ((event.key === 'ArrowRight' ? 1 : -1) * HOUR) / (props.end - props.start))
}
</script>

<template>
  <section class="forecast-chart">
    <h3>{{ spec.title }}</h3>
    <template v-if="model">
      <div class="series-legend">
        <span v-for="entry in model.series" :key="entry.item.id"><i :class="{ dashed: entry.item.dashed }" :style="{ '--series': entry.item.color }" />{{ entry.item.label }}</span>
        <span v-for="entry in model.bands" :key="entry.item.id"><i class="swatch" :style="{ '--series': entry.item.color, opacity: Math.min(entry.item.opacity * 2.5, 1) }" />{{ entry.item.label }}</span>
        <span v-for="entry in model.spans" :key="entry.item.id"><i class="swatch" :style="{ '--series': entry.item.color }" />{{ entry.item.label }}</span>
        <span v-if="spec.marker && model.marker !== null"><i class="marker-key" />{{ spec.marker.label }}</span>
      </div>
      <div class="chart forecast" :data-chart="spec.id">
        <div class="forecast-axis" aria-hidden="true"><span v-for="tick in model.ticks" :key="tick.value" :style="{ top: `${tick.y}%` }">{{ tick.label }}</span></div>
        <div ref="plot" class="interactive-plot">
          <svg
            viewBox="0 0 100 100"
            preserveAspectRatio="none"
            tabindex="0"
            role="img"
            :aria-label="t('chart.interactive_aria', { title: spec.title })"
            @pointermove="pointer"
            @pointerdown="pointer"
            @pointerleave="hide"
            @pointercancel="hide"
            @focus="show(0.5)"
            @blur="hide"
            @keydown="key"
          >
            <path v-for="tick in model.ticks" :key="tick.value" class="guide" :d="`M0 ${tick.y.toFixed(1)}H100`" />
            <path v-for="(day, index) in model.days" :key="`day-${index}`" class="guide day" :d="`M${day.x.toFixed(2)} 0V100`" />
            <path v-for="entry in model.bands" :key="entry.item.id" class="band" :style="{ '--series': entry.item.color, fillOpacity: entry.item.opacity }" :d="entry.d" />
            <template v-for="entry in model.spans" :key="entry.item.id">
              <rect v-for="(rect, index) in entry.rects" :key="index" class="mode-span" :style="{ '--series': entry.item.color }" :x="rect.x" y="93" :width="rect.width" height="7" />
            </template>
            <path v-for="entry in model.guides" :key="entry.item.id" class="guide limit" :d="`M0 ${entry.y.toFixed(1)}H100`" />
            <path v-for="entry in model.series" v-show="entry.area" :key="`area-${entry.item.id}`" class="area" :style="{ '--series': entry.item.color }" :d="entry.area" />
            <template v-for="entry in model.series" :key="`bars-${entry.item.id}`">
              <rect v-for="(bar, index) in entry.bars" :key="index" class="bar" :style="{ '--series': entry.item.color }" :x="bar.x" :y="bar.y" :width="bar.width" :height="bar.height" />
            </template>
            <path v-for="entry in model.series" v-show="entry.line" :key="`line-${entry.item.id}`" class="curve" :class="{ forecast: entry.item.dashed }" :style="{ '--series': entry.item.color }" :d="entry.line" />
            <line v-if="model.marker !== null" class="marker" :x1="model.marker" :x2="model.marker" y1="0" y2="100" />
            <line v-if="model.now !== null" class="now" :x1="model.now" :x2="model.now" y1="0" y2="100" />
          </svg>
          <div v-show="probe" class="chart-crosshair" :style="{ left: `${(ratio ?? 0) * 100}%` }" />
          <div v-show="probe" ref="tooltip" class="chart-tooltip" role="status" :style="{ left: tooltipLeft }">
            <template v-if="probe">
              <b>{{ probe.time }}</b>
              <div v-for="row in probe.rows" :key="row.id" class="tooltip-series">
                <i :style="{ '--series': row.color }" /><span>{{ row.label }}</span><strong>{{ row.value }}</strong>
              </div>
            </template>
          </div>
        </div>
        <div class="forecast-days" aria-hidden="true"><span v-for="(day, index) in model.days" :key="index" :style="{ left: `${day.x}%` }">{{ day.label }}</span></div>
      </div>
    </template>
    <p v-else class="footnote">{{ t('chart.no_data') }}</p>
  </section>
</template>
