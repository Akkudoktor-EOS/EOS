<script setup lang="ts">
import { computed, ref } from 'vue'
import { useSettingsStore } from '@/stores/settings'
import type { OperatingView } from '@/types/profiles'
import { axisOf } from '@/utils/forecastGeometry'
import { legendGradient, outdoorColor } from '@/utils/operatingColors'

/**
 * The paired operating points of a heat pump, read-only: the coefficient of performance over the heat output, one line per pair of
 * outdoor and delivery temperature. The colour of a line encodes the outdoor temperature (blue cold, grey around 0 °C, orange
 * warm); the coldest and the warmest line are named at their end. Every point shows its values on hover and on focus and has the
 * same text as its label; the table below the chart holds all points. The backend delivers the series (`operating_point_view`),
 * the chart only draws and formats them.
 */
const props = defineProps<{ id: string; view: OperatingView }>()
const { host } = useSettingsStore()
const { t } = host

// Room right of the plot for the name of a line at its end.
const PAD_LEFT = 2
const PAD_RIGHT = 15
const PAD_Y = 3
const FLIP_FROM = 55

const active = ref<{ series: number; point: number } | null>(null)

/** Decimal places the ticks of an axis need. */
const digitsOf = (ticks: readonly number[]) => [0, 1, 2].find(digits => ticks.every(tick => Math.abs(tick - Number(tick.toFixed(digits))) < 1e-9)) ?? 2
const temperature = (value: number) => `${host.decimal(value, 0).replace('-', '\u2212')} °C`

const model = computed(() => {
  const view = props.view
  const x = axisOf(0, view.heat_max_w / 1000, 5)
  // From zero, unless the values lie so high that the bottom part would be empty.
  const y = axisOf(view.cop_min > 0.6 * view.cop_max ? view.cop_min * 0.9 : 0, view.cop_max * 1.05, 4)
  const px = (kilowatt: number) => PAD_LEFT + ((kilowatt - x.min) / (x.max - x.min)) * (100 - PAD_LEFT - PAD_RIGHT)
  const py = (cop: number) => 100 - PAD_Y - ((cop - y.min) / (y.max - y.min)) * (100 - 2 * PAD_Y)
  const outdoor = view.series.map(entry => entry.outdoor_c)
  const low = Math.min(...outdoor)
  const high = Math.max(...outdoor)
  const xDigits = digitsOf(x.ticks)
  const yDigits = digitsOf(y.ticks)
  const series = view.series.map((entry, index) => {
    const points = entry.points.map((point, at) => ({ at, left: px(point.heat_w / 1000), top: py(point.cop), data: point }))
    const last = points[points.length - 1]!
    return {
      index, entry, points, color: outdoorColor(entry.outdoor_c, low, high),
      line: points.length > 1 ? points.map(point => `${point.left.toFixed(2)},${point.top.toFixed(2)}`).join(' ') : '',
      end: { left: last.left, top: last.top },
    }
  })
  // The coldest and the warmest line are named (one line only once).
  const named = new Set([series.findIndex(item => item.entry.outdoor_c === low), series.findIndex(item => item.entry.outdoor_c === high)])
  return {
    series, low, high, named,
    xTicks: x.ticks.map(value => ({ left: px(value), label: host.decimal(value, xDigits) })),
    yTicks: y.ticks.map(value => ({ top: py(value), label: host.decimal(value, yDigits) })),
    gradient: legendGradient(low, high),
  }
})

/** The values of one point as text, the same words for the tooltip and the label of the focusable point. */
function lines(seriesIndex: number, pointIndex: number): string[] {
  const entry = props.view.series[seriesIndex]!
  const point = entry.points[pointIndex]!
  return [
    `${t('profiles.axis_outdoor')} ${temperature(entry.outdoor_c)}`,
    ...(props.view.delivery_varies ? [`${t('profiles.axis_delivery')} ${temperature(entry.delivery_c)}`] : []),
    `${t('profiles.op_heat')} ${host.decimal(point.heat_w / 1000, 2)} kW`,
    `${t('profiles.op_electric')} ${host.decimal(point.electric_w, 0)} W`,
    `${t('profiles.op_cop')} ${host.decimal(point.cop, 2)}`,
  ]
}
const label = (seriesIndex: number, pointIndex: number) => lines(seriesIndex, pointIndex).join(', ')

const tooltip = computed(() => {
  const current = active.value
  const item = current ? model.value.series[current.series]?.points[current.point] : undefined
  if (!current || !item) return null
  return { left: item.left, top: item.top, lines: lines(current.series, current.point) }
})

const show = (series: number, point: number) => { active.value = { series, point } }
const hide = () => { active.value = null }
const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') hide() }
</script>

<template>
  <div class="op-chart" :data-operating-chart="id">
    <div class="chart forecast pe-chart">
      <div class="forecast-axis" aria-hidden="true">
        <span v-for="tick in model.yTicks" :key="tick.top" :style="{ top: `${tick.top}%` }">{{ tick.label }}</span>
      </div>
      <div class="interactive-plot pe-plot op-plot">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" :aria-label="t('profiles.op_chart_aria', { count: view.count, lines: view.series.length })">
          <path v-for="tick in model.yTicks" :key="`y${tick.top}`" class="guide" :d="`M0 ${tick.top.toFixed(2)}H100`" />
          <path v-for="tick in model.xTicks" :key="`x${tick.left}`" class="guide day" :d="`M${tick.left.toFixed(2)} 0V100`" />
          <polyline v-for="item in model.series.filter(entry => entry.line)" :key="item.index" class="op-line" data-operating-line :points="item.line" :style="{ '--series': item.color }" />
        </svg>
        <template v-for="item in model.series" :key="`s${item.index}`">
          <button
            v-for="point in item.points"
            :key="`${item.index}-${point.at}`"
            type="button"
            class="op-point"
            data-operating-point
            :style="{ left: `${point.left}%`, top: `${point.top}%`, '--series': item.color }"
            :aria-label="label(item.index, point.at)"
            @pointerenter="show(item.index, point.at)"
            @pointerleave="hide"
            @focus="show(item.index, point.at)"
            @blur="hide"
            @keydown="onKey"
          />
        </template>
        <template v-for="item in model.series" :key="`n${item.index}`">
          <span v-if="model.named.has(item.index)" class="op-name" data-operating-name aria-hidden="true" :style="{ left: `${item.end.left}%`, top: `${item.end.top}%` }">{{ temperature(item.entry.outdoor_c) }}</span>
        </template>
        <div
          v-if="tooltip"
          class="op-tip"
          :class="{ flip: tooltip.left > FLIP_FROM, up: tooltip.top > FLIP_FROM }"
          data-operating-tooltip
          aria-hidden="true"
          :style="{ left: `${tooltip.left}%`, top: `${tooltip.top}%` }"
        >
          <span v-for="line in tooltip.lines" :key="line">{{ line }}</span>
        </div>
      </div>
      <div class="pe-xaxis" aria-hidden="true"><span v-for="tick in model.xTicks" :key="tick.left" :style="{ left: `${tick.left}%` }">{{ tick.label }}</span></div>
    </div>
    <p class="footnote op-axes">{{ t('profiles.op_axes') }}</p>
    <p v-if="view.skipped" class="footnote" role="status" data-operating-skipped>{{ t('profiles.op_skipped', { count: view.skipped }) }}</p>
    <div v-if="model.low !== model.high" class="op-legend" data-operating-legend>
      <span>{{ t('profiles.axis_outdoor') }}</span>
      <span class="op-legend-end">{{ temperature(model.low) }}</span>
      <i aria-hidden="true" :style="{ background: model.gradient }" />
      <span class="op-legend-end">{{ temperature(model.high) }}</span>
    </div>
    <details class="pe-fold op-table" data-operating-table>
      <summary>{{ t('profiles.op_table_title') }}</summary>
      <div class="op-scroll">
        <table class="pe-table">
          <thead>
            <tr>
              <th>{{ t('profiles.axis_outdoor') }}</th>
              <th v-if="view.delivery_varies">{{ t('profiles.axis_delivery') }}</th>
              <th>{{ t('profiles.op_heat') }}</th>
              <th>{{ t('profiles.op_electric') }}</th>
              <th>{{ t('profiles.op_cop') }}</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="entry in view.series" :key="`${entry.outdoor_c}/${entry.delivery_c}`">
              <tr v-for="(point, at) in entry.points" :key="at" data-operating-row>
                <td>{{ temperature(entry.outdoor_c) }}</td>
                <td v-if="view.delivery_varies">{{ temperature(entry.delivery_c) }}</td>
                <td>{{ host.decimal(point.heat_w / 1000, 2) }} kW</td>
                <td>{{ host.decimal(point.electric_w, 0) }} W</td>
                <td>{{ host.decimal(point.cop, 2) }}</td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </details>
  </div>
</template>
