<script setup lang="ts">
import { ref, watch } from 'vue'
import type { CompareChartModel } from '@/utils/simulationCharts'

/**
 * One chart of the simulation comparison: bars or lines of the real and the simulated home.
 * Pointing at, tapping or focusing a slot shows its values below the chart.
 */
const props = defineProps<{
  model: CompareChartModel
  legend: readonly { readonly label: string; readonly color: string; readonly dashed?: boolean }[]
  hint: string
}>()

const active = ref<number | null>(null)
watch(() => props.model, () => {
  if (active.value !== null && active.value >= props.model.hits.length) active.value = null
})
</script>

<template>
  <figure class="compare-chart">
    <figcaption>
      <h3>{{ model.label }}</h3>
      <span class="series-legend">
        <span v-for="(item, index) in legend" :key="index"><i :class="{ dashed: item.dashed }" :style="{ '--series': item.color }"></i>{{ item.label }}</span>
      </span>
    </figcaption>
    <svg class="billing-chart" :viewBox="`0 0 ${model.width} ${model.height}`" role="group" :aria-label="model.label" @pointerleave="active = null">
      <template v-for="(tick, index) in model.axis" :key="`a${index}`">
        <line :x1="model.left" :x2="model.width - model.right" :y1="tick.y" :y2="tick.y" stroke="var(--edge)" :stroke-width="tick.strong ? 2 : undefined" />
        <text :x="model.left - 8" :y="tick.y + 4" text-anchor="end">{{ tick.label }}</text>
      </template>
      <text v-for="(tick, index) in model.axisRight ?? []" :key="`r${index}`" :x="model.width - model.right + 6" :y="tick.y + 4" text-anchor="start">{{ tick.label }}</text>
      <rect v-for="(bar, index) in model.bars" :key="`b${index}`" :x="bar.x" :y="bar.y" :width="bar.width" :height="bar.height" :style="{ fill: bar.color }" />
      <polyline v-for="(line, index) in model.lines" :key="`l${index}`" class="compare-line" :class="{ dashed: line.dashed }" :points="line.points" :style="{ stroke: line.color }" />
      <text v-for="(label, index) in model.labels" :key="`t${index}`" :x="label.x" :y="label.y" text-anchor="middle">{{ label.text }}</text>
      <rect
        v-for="(hit, index) in model.hits"
        :key="`h${index}`"
        class="compare-hit"
        :class="{ active: active === index }"
        :x="hit.x"
        :y="model.top"
        :width="hit.width"
        :height="model.height - model.top - model.bottom"
        tabindex="0"
        role="button"
        :aria-label="hit.tooltip"
        @pointerenter="active = index"
        @pointerdown="active = index"
        @focus="active = index"
      ><title>{{ hit.tooltip }}</title></rect>
    </svg>
    <p class="footnote compare-readout" aria-live="polite">{{ active === null ? hint : model.hits[active]?.tooltip }}</p>
  </figure>
</template>
