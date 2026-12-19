<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useSettingsStore } from '@/stores/settings'
import type { CurveSamples, CurveView } from '@/types/profiles'
import { axisOf } from '@/utils/forecastGeometry'
import { roundTo } from '@/utils/profileCurves'
import { axisUnit, axisUnitText, efficiencyPercent, MAX_EFFICIENCY, MIN_EFFICIENCY } from '@/utils/profileModel'

/**
 * The efficiency of one direction over the power of the device: the curve of the physical loss model as a solid line, the
 * standard as a dashed one, the stored points as small dots and five handles at fixed loads. A handle moves vertically only
 * (pointer or arrow keys); when it is released the backend fits the model to the handles again and sends the curve back, and
 * the handles snap onto it. The chart draws and sends what was moved; it computes no curve itself.
 */
const props = defineProps<{
  id: string
  title: string
  view: CurveView
  /** The standard as the model draws it; absent where it equals the curve of the device. */
  standard?: CurveSamples | null
  disabled?: boolean
}>()
const emit = defineEmits<{ commit: [points: (readonly [number, number])[]] }>()
const { host } = useSettingsStore()
const { t } = host

const PAD = 2
const SPAN = 100 - 2 * PAD
const KEY_DELAY_MS = 450
const plot = ref<HTMLElement | null>(null)
const dragging = ref<number | null>(null)
// The efficiency of every handle while it is being moved: the answer of the backend replaces it.
const local = ref<number[]>([])
let timer: ReturnType<typeof setTimeout> | null = null
// The vertical scale while a handle is being moved: it follows the lowest value seen, so a handle dragged below the picture
// would run away from the pointer. It stays as it was when the move began and is recalculated when the handle is released.
const frozen = ref<ReturnType<typeof axisOf> | null>(null)
watch(() => props.view, view => { local.value = (view.handles ?? []).map(handle => handle.y) }, { immediate: true })
onBeforeUnmount(() => { if (timer) clearTimeout(timer) })

const unit = computed(() => axisUnit(props.view))
const unitText = computed(() => axisUnitText(unit.value.unit, t))

const model = computed(() => {
  const curve = props.view.curve
  if (!curve || !curve.x.length) return null
  const factor = unit.value.factor
  const standard = props.standard
  const top = Math.max(...curve.x, ...(standard?.x ?? []))
  const x = axisOf(0, top * factor, 5)
  // The vertical range follows what matters: the handles and the stored points. The collapse towards zero load runs out of the chart.
  const seen = [...local.value, ...(props.view.dots ?? []).map(dot => dot.y)]
  const low = Math.max(0, Math.floor(Math.min(...seen, 1) * 100 - 6))
  const y = frozen.value ?? axisOf(Math.min(low, 94), 100, 4)
  const px = (value: number) => PAD + ((value * factor - x.min) / (x.max - x.min)) * SPAN
  const py = (value: number) => 100 - PAD - ((value * 100 - y.min) / (y.max - y.min)) * SPAN
  const path = (samples: CurveSamples) => samples.x.map((value, index) => `${index === 0 ? 'M' : 'L'}${px(value).toFixed(2)} ${py(samples.y[index]!).toFixed(2)}`).join('')
  return {
    x, y, px, py,
    xTicks: x.ticks.map(value => ({ left: PAD + ((value - x.min) / (x.max - x.min)) * SPAN, label: host.decimal(value, unit.value.digits) })),
    yTicks: y.ticks.map(value => ({ top: 100 - PAD - ((value - y.min) / (y.max - y.min)) * SPAN, label: host.decimal(value, 0) })),
    line: path(curve),
    standardLine: standard && standard.x.length ? path(standard) : '',
    dots: (props.view.dots ?? []).map((dot, index) => ({ index, left: px(dot.x), top: py(dot.y) })),
    marks: (props.view.handles ?? []).map((handle, index) => ({ index, left: px(handle.x), top: py(local.value[index] ?? handle.y) })),
  }
})

const pointLabel = (index: number) => t('profiles.point_label', {
  number: index + 1,
  x: host.decimal((props.view.handles?.[index]?.x ?? 0) * unit.value.factor, unit.value.digits),
  xUnit: unitText.value,
  y: host.decimal(efficiencyPercent(local.value[index] ?? 0), 1),
  yUnit: '%',
})

function efficiencyAt(event: PointerEvent): number | null {
  const box = plot.value?.getBoundingClientRect()
  const current = model.value
  if (!box || !current || box.height <= 0) return null
  const down = ((event.clientY - box.top) / box.height) * 100
  const value = (current.y.min + ((100 - PAD - down) / SPAN) * (current.y.max - current.y.min)) / 100
  return Math.min(MAX_EFFICIENCY, Math.max(Math.max(MIN_EFFICIENCY, current.y.min / 100), value))
}

/** True while a handle sits somewhere else than the curve put it: a click without moving does not change the document. */
const moved = () => (props.view.handles ?? []).some((handle, index) => Math.abs((local.value[index] ?? handle.y) - handle.y) > 1e-9)

function freeze() {
  if (!frozen.value && model.value) frozen.value = model.value.y
}

function send() {
  if (timer) clearTimeout(timer)
  timer = null
  frozen.value = null
  if (!moved()) return
  const handles = props.view.handles ?? []
  emit('commit', handles.map((handle, index) => [handle.x, roundTo(local.value[index] ?? handle.y, 5)] as const))
}

/** A handle that lost the focus (e.g. to the save button) sends what was moved at once instead of after the key pause. */
function leave(event: FocusEvent) {
  const next = event.relatedTarget
  if (!timer || (next instanceof Node && plot.value?.contains(next))) return
  send()
}

function start(event: PointerEvent, index: number) {
  if (props.disabled) return
  freeze()
  dragging.value = index
  const handle = event.currentTarget as HTMLElement
  handle.setPointerCapture?.(event.pointerId)
  // A cancelled pointerdown does not focus the handle by itself; the arrow keys should work right after a press.
  handle.focus({ preventScroll: true })
  event.preventDefault()
}
function drag(event: PointerEvent) {
  const index = dragging.value
  if (index === null) return
  const value = efficiencyAt(event)
  if (value !== null) local.value = local.value.map((item, at) => (at === index ? value : item))
}
function stop() {
  if (dragging.value === null) return
  dragging.value = null
  send()
}

function key(event: KeyboardEvent, index: number) {
  if (props.disabled) return
  const direction = event.key === 'ArrowUp' || event.key === 'ArrowRight' ? 1 : event.key === 'ArrowDown' || event.key === 'ArrowLeft' ? -1 : 0
  if (!direction) return
  event.preventDefault()
  freeze()
  const step = event.shiftKey ? 0.01 : 0.001
  local.value = local.value.map((item, at) => (at === index ? Math.min(MAX_EFFICIENCY, Math.max(MIN_EFFICIENCY, item + direction * step)) : item))
  // Several key presses in a row make one request.
  if (timer) clearTimeout(timer)
  timer = setTimeout(send, KEY_DELAY_MS)
}
</script>

<template>
  <div v-if="model" class="chart forecast pe-chart" :data-efficiency-chart="id">
    <div class="forecast-axis" aria-hidden="true">
      <span v-for="tick in model.yTicks" :key="tick.top" :style="{ top: `${tick.top}%` }">{{ tick.label }}</span>
    </div>
    <div ref="plot" class="interactive-plot pe-plot" @pointermove="drag" @pointerup="stop" @pointercancel="stop">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" :aria-label="t('profiles.chart_aria', { title })">
        <path v-for="tick in model.yTicks" :key="`y${tick.top}`" class="guide" :d="`M0 ${tick.top.toFixed(2)}H100`" />
        <path v-for="tick in model.xTicks" :key="`x${tick.left}`" class="guide day" :d="`M${tick.left.toFixed(2)} 0V100`" />
        <path v-if="model.standardLine" class="curve reference" data-standard-line :d="model.standardLine" />
        <path class="curve" data-device-line :d="model.line" />
      </svg>
      <span v-for="dot in model.dots" :key="`dot${dot.index}`" class="pe-dot" data-stored-dot aria-hidden="true" :style="{ left: `${dot.left}%`, top: `${dot.top}%` }" />
      <button
        v-for="mark in model.marks"
        :key="mark.index"
        type="button"
        class="pe-point"
        :class="{ active: dragging === mark.index }"
        :style="{ left: `${mark.left}%`, top: `${mark.top}%` }"
        :aria-label="pointLabel(mark.index)"
        :aria-disabled="disabled ? 'true' : undefined"
        :data-point="mark.index"
        @pointerdown="start($event, mark.index)"
        @keydown="key($event, mark.index)"
        @blur="leave"
      />
    </div>
    <div class="pe-xaxis" aria-hidden="true"><span v-for="tick in model.xTicks" :key="tick.left" :style="{ left: `${tick.left}%` }">{{ tick.label }}</span></div>
  </div>
</template>
