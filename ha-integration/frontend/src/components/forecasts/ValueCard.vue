<script setup lang="ts">
import { computed } from 'vue'
import { useForecastsStore } from '@/stores/forecasts'
import { valueChart, type ValueCardSpec } from '@/utils/planValue'

/**
 * The card of the battery's worth at the end of the plan, in the style of the other cards: a chip with the average
 * worth per kWh of the charge the plan leaves, one plain sentence with what that charge saves against an empty
 * battery, the savings over the charge as a smooth line with a marker at the planned charge, and, where the line
 * clearly flattens, why every further kWh is worth less. EOS prepares the value curve.
 */
const props = defineProps<{ spec: ValueCardSpec }>()
const { host, labels } = useForecastsStore()
const { t } = host

const chart = computed(() => valueChart(labels, props.spec))
// The label of the marker stays inside the plot, like the marks of the other charts.
const mark = computed(() => {
  const current = chart.value
  if (!current) return null
  const { x, y } = current.marker
  return { left: x, top: y, align: x < 20 ? 'start' : x > 80 ? 'end' : 'middle', below: y < 16 }
})
</script>

<template>
  <section class="plan-panel fc-card" data-card="terminal-value">
    <div class="fc-card-head">
      <h3>{{ spec.title }}</h3>
      <span class="fc-chip" data-chip>{{ spec.chip }}</span>
    </div>
    <p class="fc-sentence" data-sentence>{{ spec.sentence }}</p>
    <section v-if="chart && mark" class="forecast-chart">
      <div class="series-legend">
        <span><i :style="{ '--series': 'var(--battery)' }" />{{ t('forecasts.value_series') }}</span>
        <span><i class="marker-key" />{{ t('forecasts.value_marker') }}</span>
      </div>
      <div class="chart forecast card" data-chart="terminal-value">
        <div class="forecast-axis" aria-hidden="true">
          <span v-for="tick in chart.yTicks" :key="tick.value" :style="{ top: `${tick.y}%` }">{{ tick.label }}</span>
        </div>
        <div class="interactive-plot">
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" :aria-label="spec.sentence">
            <path v-for="tick in chart.yTicks" :key="`y-${tick.value}`" class="guide" :d="`M0 ${tick.y.toFixed(1)}H100`" />
            <path class="area" :style="{ '--series': 'var(--battery)' }" :d="chart.area" />
            <path class="curve" :style="{ '--series': 'var(--battery)' }" :d="chart.line" />
            <line class="marker" :x1="chart.marker.x" :x2="chart.marker.x" y1="0" y2="100" />
          </svg>
          <div class="chart-mark" :class="[`align-${mark.align}`, { below: mark.below }]" :style="{ left: `${mark.left}%`, top: `${mark.top}%`, '--mark': 'var(--battery)' }" data-mark><i /><span>{{ spec.marker.text }}</span></div>
        </div>
        <div class="forecast-hours" aria-hidden="true"><span v-for="tick in chart.xTicks" :key="tick.value" :style="{ left: `${tick.x}%` }">{{ tick.label }}</span></div>
        <div class="forecast-days" aria-hidden="true"><span :style="{ left: '0%' }">{{ t('forecasts.value_axis') }}</span></div>
      </div>
    </section>
    <p v-if="spec.note" class="footnote" data-note>{{ spec.note }}</p>
  </section>
</template>
