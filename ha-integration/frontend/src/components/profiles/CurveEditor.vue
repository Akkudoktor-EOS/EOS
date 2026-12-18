<script setup lang="ts">
import { computed, ref } from 'vue'
import { useSettingsStore } from '@/stores/settings'
import { axisOf } from '@/utils/forecastGeometry'
import {
  curveProblems, insertPoint, movePoint, removePoint, roundTo, setCoordinate,
  type Curve, type CurveProblem, type CurveRules,
} from '@/utils/profileCurves'
import { fromDisplay, toDisplay, type Scale } from '@/utils/profileDocs'

/**
 * One curve of a profile as a chart with points that can be dragged and a table with the same values.
 * A point moves with the pointer or the arrow keys (Shift for ten steps); a double click on the chart
 * adds a point and Delete removes the one in focus. The standard stays visible as a dashed curve.
 * An efficiency is shown in percent; the x axis is shown in the unit chosen by the parent.
 */
const props = defineProps<{
  id: string
  title: string
  points: Curve
  rules: CurveRules
  /** What the x axis measures, with the unit it is shown in. */
  xLabel: string
  xScale: Scale
  xUnitText: string
  yLabel: string
  yUnitText: string
  /** The packaged profile to compare with, and its name. */
  reference?: Curve | null
  referenceLabel?: string
  /** A constant value of the device that replaces the curve (fraction), and the text for it. */
  constant?: number | null
  constantLabel?: string
  /** A curve of the device that replaces the profile curve, or the curve a known efficiency leads to. */
  deviceCurve?: Curve | null
  deviceCurveLabel?: string
  /**
   * The estimated curve at the breakpoints of the profile curve, shown as an extra read-only column of the table
   * (only where its x value is the one of the row), with the heading for it.
   */
  estimate?: Curve | null
  estimateHeader?: string
  problems?: readonly CurveProblem[] | undefined
}>()
const emit = defineEmits<{ change: [curve: Curve] }>()
const { host } = useSettingsStore()
const { t } = host

const PAD = 2
const SPAN = 100 - 2 * PAD
const Y_FACTOR = 100
const plot = ref<HTMLElement | null>(null)
const dragging = ref<number | null>(null)

const finite = (curve: Curve | null | undefined): Curve => (curve ?? []).filter(point => Number.isFinite(point.x) && Number.isFinite(point.y))

const model = computed(() => {
  const everything = [...finite(props.points), ...finite(props.reference), ...finite(props.deviceCurve)]
  const xs = everything.map(point => point.x * props.xScale.factor)
  const ys = everything.map(point => point.y * Y_FACTOR)
  if (props.constant != null) ys.push(props.constant * Y_FACTOR)
  if (!xs.length) return null
  const low = props.rules.xMin === 0 ? 0 : Math.min(...xs)
  const high = Math.max(...xs)
  const x = axisOf(low, high + (high - low) * 0.04, 5)
  const lowY = props.rules.yMinOpen ? Math.max(0, Math.min(...ys) - 3) : 0
  const y = axisOf(lowY, props.rules.yMax * Y_FACTOR, 4)
  const px = (value: number) => PAD + ((value * props.xScale.factor - x.min) / (x.max - x.min)) * SPAN
  const py = (value: number) => 100 - PAD - ((value * Y_FACTOR - y.min) / (y.max - y.min)) * SPAN
  const path = (curve: Curve) => finite(curve).map((point, index) => `${index === 0 ? 'M' : 'L'}${px(point.x).toFixed(2)} ${py(point.y).toFixed(2)}`).join('')
  return {
    x, y, px, py,
    xTicks: x.ticks.map(value => ({ left: PAD + ((value - x.min) / (x.max - x.min)) * SPAN, label: host.decimal(value, props.xScale.digits) })),
    yTicks: y.ticks.map(value => ({ top: 100 - PAD - ((value - y.min) / (y.max - y.min)) * SPAN, label: `${host.decimal(value, 0)}` })),
    line: path(props.points),
    referenceLine: props.reference ? path(props.reference) : '',
    deviceLine: props.deviceCurve ? path(props.deviceCurve) : '',
    constantTop: props.constant != null ? py(props.constant) : null,
    marks: props.points.map((point, index) => ({ index, left: px(point.x), top: py(point.y) })),
  }
})

const problems = computed(() => props.problems ?? curveProblems(props.points, props.rules))
const bad = (index: number, field?: 'x' | 'y') => problems.value.some(item => item.index === index && (!field || (field === 'x') === (item.code === 'x_order' || item.code === 'x_range')))
const text = (value: number, scale: Scale) => String(roundTo(toDisplay(value, scale), scale.digits + 2))
const yText = (value: number) => String(roundTo(value * Y_FACTOR, 2))
const SAME = 1e-9
const estimateAt = (index: number): number | null => {
  const point = props.points[index]
  const found = point ? props.estimate?.find(item => Math.abs(item.x - point.x) < SAME) : undefined
  return found ? found.y : null
}
const showEstimate = computed(() => !!props.estimate && props.points.some((_, index) => estimateAt(index) !== null))
const estimateText = (index: number): string => {
  const value = estimateAt(index)
  return value === null ? '—' : host.decimal(value * Y_FACTOR, 2)
}
const yScale: Scale = { unit: 'percent', factor: Y_FACTOR, digits: 1 }
const pointLabel = (index: number) => t('profiles.point_label', {
  number: index + 1,
  x: host.decimal(toDisplay(props.points[index]?.x ?? 0, props.xScale), props.xScale.digits),
  xUnit: props.xUnitText,
  y: host.decimal((props.points[index]?.y ?? 0) * Y_FACTOR, 1),
  yUnit: props.yUnitText,
})

function nativeAt(event: PointerEvent): { x: number; y: number } | null {
  const box = plot.value?.getBoundingClientRect()
  const current = model.value
  if (!box || !current || box.width <= 0 || box.height <= 0) return null
  const across = ((event.clientX - box.left) / box.width) * 100
  const down = ((event.clientY - box.top) / box.height) * 100
  const x = current.x.min + ((across - PAD) / SPAN) * (current.x.max - current.x.min)
  const y = current.y.min + ((100 - PAD - down) / SPAN) * (current.y.max - current.y.min)
  return { x: fromDisplay(x, props.xScale), y: y / Y_FACTOR }
}

function start(event: PointerEvent, index: number) {
  dragging.value = index
  ;(event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId)
  event.preventDefault()
}
function drag(event: PointerEvent) {
  if (dragging.value === null) return
  const target = nativeAt(event)
  if (target) emit('change', movePoint(props.points, dragging.value, target.x, target.y, props.rules))
}
const stop = () => { dragging.value = null }

function key(event: KeyboardEvent, index: number) {
  const point = props.points[index]
  if (!point) return
  const factor = event.shiftKey ? 10 : 1
  const xStep = 10 ** -props.xScale.digits * factor
  const horizontal = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0
  const vertical = event.key === 'ArrowUp' ? 1 : event.key === 'ArrowDown' ? -1 : 0
  if (event.key === 'Delete' || event.key === 'Backspace') {
    event.preventDefault()
    emit('change', removePoint(props.points, index, props.rules))
  } else if (horizontal || vertical) {
    event.preventDefault()
    emit('change', movePoint(props.points, index,
      fromDisplay(toDisplay(point.x, props.xScale) + horizontal * xStep, props.xScale),
      point.y + (vertical * 0.001 * factor), props.rules))
  }
}

function add(event?: MouseEvent) {
  let at: number | undefined
  if (event && plot.value && model.value) {
    const box = plot.value.getBoundingClientRect()
    if (box.width > 0) {
      const across = ((event.clientX - box.left) / box.width) * 100
      at = fromDisplay(model.value.x.min + ((across - PAD) / SPAN) * (model.value.x.max - model.value.x.min), props.xScale)
    }
  }
  const result = insertPoint(props.points, props.rules, at)
  if (result) emit('change', result.curve)
}

function commit(index: number, axis: 'x' | 'y', event: Event) {
  const input = event.target as HTMLInputElement
  const value = Number(input.value)
  if (input.value.trim() === '' || !Number.isFinite(value)) {
    input.value = axis === 'x' ? text(props.points[index]?.x ?? 0, props.xScale) : yText(props.points[index]?.y ?? 0)
    return
  }
  const digits = axis === 'x' ? props.rules.xDigits : props.rules.yDigits + 1
  emit('change', setCoordinate(props.points, index, axis, roundTo(axis === 'x' ? fromDisplay(value, props.xScale) : value / Y_FACTOR, digits)))
}
</script>

<template>
  <section class="pe-curve" :data-curve="id">
    <h3>{{ title }}</h3>
    <div class="series-legend">
      <span><i :style="{ '--series': deviceCurve || constant != null ? 'var(--dim)' : 'var(--accent)' }" />{{ t('profiles.legend_profile') }}</span>
      <span v-if="reference"><i class="dashed" style="--series: var(--dim)" />{{ referenceLabel }}</span>
      <span v-if="constant != null"><i style="--series: var(--heat)" />{{ constantLabel }}</span>
      <span v-if="deviceCurve"><i style="--series: var(--heat)" />{{ deviceCurveLabel }}</span>
    </div>
    <div v-if="model" class="chart forecast pe-chart">
      <div class="forecast-axis" aria-hidden="true">
        <span v-for="tick in model.yTicks" :key="tick.top" :style="{ top: `${tick.top}%` }">{{ tick.label }}</span>
      </div>
      <div ref="plot" class="interactive-plot pe-plot" @dblclick="add($event)" @pointermove="drag" @pointerup="stop" @pointercancel="stop">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" :aria-label="t('profiles.chart_aria', { title })">
          <path v-for="tick in model.yTicks" :key="`y${tick.top}`" class="guide" :d="`M0 ${tick.top.toFixed(2)}H100`" />
          <path v-for="tick in model.xTicks" :key="`x${tick.left}`" class="guide day" :d="`M${tick.left.toFixed(2)} 0V100`" />
          <path v-if="model.referenceLine" class="curve reference" :d="model.referenceLine" />
          <path v-if="model.deviceLine" class="curve device" :d="model.deviceLine" />
          <path v-if="model.constantTop !== null" class="curve device" :d="`M0 ${model.constantTop.toFixed(2)}H100`" />
          <path class="curve" :class="{ inactive: constant != null || !!deviceCurve }" :d="model.line" />
        </svg>
        <button
          v-for="mark in model.marks"
          :key="mark.index"
          type="button"
          class="pe-point"
          :class="{ bad: bad(mark.index), active: dragging === mark.index }"
          :style="{ left: `${mark.left}%`, top: `${mark.top}%` }"
          :aria-label="pointLabel(mark.index)"
          :data-point="mark.index"
          @pointerdown="start($event, mark.index)"
          @keydown="key($event, mark.index)"
        />
      </div>
      <div class="pe-xaxis" aria-hidden="true"><span v-for="tick in model.xTicks" :key="tick.left" :style="{ left: `${tick.left}%` }">{{ tick.label }}</span></div>
    </div>
    <p class="footnote pe-axes">{{ xLabel }} ({{ xUnitText }}) · {{ yLabel }} ({{ yUnitText }})</p>
    <div class="fc-table-scroll">
      <table class="pe-table">
        <thead>
          <tr><th scope="col">#</th><th scope="col">{{ xLabel }} ({{ xUnitText }})</th><th scope="col">{{ yLabel }} ({{ yUnitText }})</th><th v-if="showEstimate" scope="col" data-estimate-header>{{ estimateHeader }}</th><th scope="col"><span class="sr-only">{{ t('profiles.remove_point') }}</span></th></tr>
        </thead>
        <tbody>
          <tr v-for="(point, index) in points" :key="index">
            <th scope="row">{{ index + 1 }}</th>
            <td><input type="number" step="any" :class="{ bad: bad(index, 'x') }" :aria-label="`${xLabel} ${index + 1}`" :value="text(point.x, xScale)" :data-x="index" @change="commit(index, 'x', $event)"></td>
            <td><input type="number" step="any" :class="{ bad: bad(index, 'y') }" :aria-label="`${yLabel} ${index + 1}`" :value="yText(point.y)" :data-y="index" @change="commit(index, 'y', $event)"></td>
            <td v-if="showEstimate" class="pe-estimate" :data-estimate="index">{{ estimateText(index) }}</td>
            <td><button type="button" class="btn ghost pe-remove" :disabled="points.length <= rules.minPoints" :aria-label="t('profiles.remove_point_n', { number: index + 1 })" @click="emit('change', removePoint(points, index, rules))">×</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-for="item in problems.filter(entry => entry.index === null)" :key="item.code" class="field-error" role="alert">{{ t(`profiles.problem_curve_${item.code}`) }}</p>
    <p v-if="problems.some(entry => entry.index !== null)" class="field-error" role="alert">{{ t('profiles.problem_curve_points') }}</p>
    <p class="pe-tools"><button type="button" class="btn ghost" @click="add()">{{ t('profiles.add_point') }}</button><span class="footnote">{{ t('profiles.chart_hint') }}</span></p>
  </section>
</template>
