<script setup lang="ts">
import ForecastChart from '@/components/forecasts/ForecastChart.vue'
import type { CardSpec } from '@/utils/forecastCards'

/**
 * One card of the overview: the name, a chip with the value now, the key fact in one sentence and the chart
 * with its axes. The price chip is coloured by the level of the price now.
 */
defineProps<{ card: CardSpec; start: number; end: number; now: number }>()
</script>

<template>
  <section class="plan-panel fc-card" :class="{ wide: card.wide }" :data-card="card.id">
    <div class="fc-card-head">
      <h3>{{ card.title }}</h3>
      <span v-if="card.chip" class="fc-chip" :class="card.chip.level ? `level-${card.chip.level}` : ''" data-chip>{{ card.chip.text }}</span>
    </div>
    <p v-if="card.sentence" class="fc-sentence" data-sentence>{{ card.sentence }}</p>
    <ForecastChart :spec="card.chart" :start="start" :end="end" :now="now" bare />
  </section>
</template>
