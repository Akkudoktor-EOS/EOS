<script setup lang="ts">
import { useForecastsStore } from '@/stores/forecasts'
import type { PriceHeat } from '@/utils/forecastTabs'

/**
 * The price of every hour as days by hours: the shade follows the price, hatching marks hours that
 * are estimated rather than published, and the outline marks the cheapest hour of each day.
 */
defineProps<{ heat: PriceHeat }>()
const { host } = useForecastsStore()
const hours = Array.from({ length: 24 }, (_, hour) => hour)
</script>

<template>
  <section class="plan-panel fc-heat">
    <h3>{{ host.t('forecasts.heat_title') }}</h3>
    <div class="fc-heat-scroll">
      <table>
        <thead>
          <tr>
            <th scope="col"><span class="sr-only">{{ host.t('forecasts.col_day') }}</span></th>
            <th v-for="hour in hours" :key="hour" scope="col">{{ hour % 3 === 0 ? hour : '' }}<span v-if="hour % 3 !== 0" class="sr-only">{{ hour }}</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in heat.rows" :key="row.key">
            <th scope="row">{{ row.label }}</th>
            <td
              v-for="(cell, hour) in row.cells"
              :key="hour"
              :class="{ empty: !cell, cheapest: cell?.cheapest, estimated: cell?.estimated }"
              :style="cell ? { '--level': cell.level } : undefined"
              :title="cell?.label"
            >{{ cell?.text }}<span v-if="cell" class="sr-only"> {{ cell.label }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p class="footnote">{{ host.t('forecasts.heat_legend', { low: heat.low, high: heat.high }) }}</p>
  </section>
</template>
