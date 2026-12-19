<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import EfficiencyChart from '@/components/profiles/EfficiencyChart.vue'
import { useSettingsStore } from '@/stores/settings'
import type { CurveSamples, CurveView, SingleKey } from '@/types/profiles'
import { roundTo } from '@/utils/profileCurves'
import { axisUnit, axisUnitText, deviationBound, efficiencyPercent, MAX_EFFICIENCY } from '@/utils/profileModel'

/**
 * One direction of a device (charging, discharging, DC to AC, AC to DC) as one picture: the efficiency curve of the device
 * with its five handles, the three values the loss model consists of, what follows from them, and the efficiency of the
 * device's data sheet as an optional extra. Everything shown comes from the backend (`view`); this component sends what the
 * person moved or typed.
 */
const props = defineProps<{
  id: SingleKey
  title: string
  view: CurveView | undefined
  /** The standard as the model draws it; null where it equals the curve of the device. */
  standard: CurveSamples | null
  /** The known efficiency of the device in force for this direction (a fraction), if any. */
  known: number | null
  /** The person drew this direction: the known efficiency does not apply any more. */
  measured: boolean
  /** A value of 0 switches AC charging off (the AC to DC direction of an inverter). */
  switchable: boolean
  /** The profile asks EOS to scale its curve to a known efficiency. */
  scales: boolean
  /** A known efficiency would scale a curve somebody measured a second time. */
  doubleScaling: boolean
  /** Counts the times the shown document was replaced as a whole (loaded, discarded, another base): typed text is dropped then. */
  epoch: number
}>()
const emit = defineEmits<{
  commit: [points: (readonly [number, number])[]]
  typed: [shown: { idle: number; proportional: number; full: number }]
  known: [fraction: number | null]
  start: [shown: { idle: number; proportional: number; full: number }]
}>()
const { host } = useSettingsStore()
const { t, decimal } = host

const FIELDS = ['idle', 'proportional', 'full'] as const
type Field = (typeof FIELDS)[number]

const fitted = computed(() => (props.view?.mode === 'fitted' ? props.view : null))
const unit = computed(() => (fitted.value ? axisUnit(fitted.value) : null))
const unitText = computed(() => (unit.value ? axisUnitText(unit.value.unit, t) : ''))
const percent = (fraction: number) => `${decimal(fraction * 100, 1)} %`
const at = (load: number) => `${decimal(load * (unit.value?.factor ?? 1), unit.value?.digits ?? 0)} ${unitText.value}`

// --- the three values ----------------------------------------------------------------------------------------------------
const typed = reactive<Partial<Record<Field, string>>>({})
const bad = reactive<Partial<Record<Field, boolean>>>({})
watch(() => props.view, () => {
  for (const field of FIELDS) {
    delete typed[field]
    delete bad[field]
  }
})
const inWatt = (field: Field): boolean => field !== 'proportional' && fitted.value?.shown?.unit !== 'percent'
const fieldUnit = (field: Field): string => (field === 'proportional' ? '%' : inWatt(field) ? 'W' : t('profiles.unit_percent'))
// Watts are shown whole and percent with at most two decimals; the exact values stay in the view, so a value that is not
// typed keeps its full precision in what is sent and saved.
const shownValue = (field: Field): string => typed[field] ?? String(roundTo(fitted.value?.shown?.[field] ?? 0, inWatt(field) ? 0 : 2))
function typeValue(field: Field, event: Event) {
  const shown = fitted.value?.shown
  if (!shown) return
  const raw = (event.target as HTMLInputElement).value
  typed[field] = raw
  const value = Number(raw.trim().replace(',', '.'))
  bad[field] = raw.trim() === '' || !Number.isFinite(value) || value < 0
  if (bad[field]) return
  emit('typed', { idle: shown.idle, proportional: shown.proportional, full: shown.full, [field]: roundTo(value, 4) })
}

// The model a direction without a fit begins from (the backend derives it from the stored efficiency).
const startValues = computed(() => {
  const start = props.view?.start
  return start ? { idle: start.idle, proportional: start.proportional, full: start.full } : null
})

// --- the facts and the deviation ---------------------------------------------------------------------------------------------
const deviation = computed(() => {
  const view = fitted.value
  if (!view || view.deviation_pp == null || view.worst_x == null) return null
  return { pp: decimal(deviationBound(view.deviation_pp), 2), x: at(view.worst_x) }
})
const fitText = computed(() => {
  const found = deviation.value
  const view = fitted.value
  if (!found || !view) return ''
  if (view.source === 'handles') return view.deviation_pp! < 0.05 ? '' : t('profiles.deviation_handles', { pp: found.pp, x: found.x })
  if (!view.dots) return ''
  return view.source === 'scaled' ? t('profiles.deviation_scaled', { pp: found.pp, x: found.x }) : t('profiles.deviation_stored', { pp: found.pp, x: found.x })
})
// The efficiency is not defined at a power of zero, so a stored point there is not used by the fit: say so.
const ignoredText = computed(() => {
  const loads = fitted.value?.ignored ?? []
  return fitted.value?.dots && loads.length ? t('profiles.deviation_ignored', { x: at(loads[0]!) }) : ''
})
const deviationText = computed(() => [fitText.value, ignoredText.value].filter(Boolean).join(' '))
const facts = computed(() => {
  const found = fitted.value?.facts
  if (!found) return []
  return [
    t('profiles.fact_best', { y: decimal(efficiencyPercent(found.best.y), 1), x: at(found.best.x) }),
    t('profiles.fact_full', { y: decimal(efficiencyPercent(found.full.y), 1) }),
    t('profiles.fact_low', { y: decimal(efficiencyPercent(found.low.y), 1) }),
  ]
})
const sourceNote = computed(() => {
  const view = fitted.value
  if (!view) return ''
  if (view.source === 'device') return t('profiles.source_device')
  if (view.source === 'constant') return t(view.known === 'fallback' ? 'profiles.single_estimate_fallback' : 'profiles.single_estimate_constant', { value: percent(props.known ?? 0) })
  if (view.source === 'scaled') return t('profiles.known_scaled', { value: percent(props.known ?? 0) })
  return ''
})

// --- the efficiency from the data sheet ----------------------------------------------------------------------------------------
// What is shown while the person types is kept as typed: a value that is not valid stays in the field with a mark.
const knownDraft = ref<string | null>(null)
const knownBad = ref(false)
watch(() => [props.epoch, props.measured], () => {
  knownDraft.value = null
  knownBad.value = false
})
const knownShown = computed(() => {
  if (props.measured) return ''
  if (knownDraft.value !== null) return knownDraft.value
  return props.known === null ? '' : String(roundTo(props.known * 100, 2))
})
function typeKnown(event: Event) {
  if (props.measured) return
  const raw = (event.target as HTMLInputElement).value
  knownDraft.value = raw
  if (raw.trim() === '') {
    knownBad.value = false
    emit('known', null)
    return
  }
  const number = Number(raw.trim().replace(',', '.'))
  const fraction = number / 100
  // AC charging can be switched off with 0; no other efficiency is 0, and none is 100 % or more: that would be a direction without losses.
  const valid = Number.isFinite(number) && ((props.switchable && fraction === 0) || (fraction > 0 && roundTo(fraction, 6) <= MAX_EFFICIENCY))
  knownBad.value = !valid
  if (valid) emit('known', roundTo(fraction, 6))
}
function removeKnown() {
  knownDraft.value = null
  knownBad.value = false
  emit('known', null)
}
const knownHint = computed(() => (props.scales ? t('profiles.single_hint_scaled') : t('profiles.single_hint_constant')) + (props.switchable ? ` ${t('profiles.single_hint_ac')}` : ''))
</script>

<template>
  <section class="pe-curve pe-direction" :data-curve="id" :data-direction="id">
    <h3>{{ title }}</h3>
    <template v-if="fitted">
      <div class="series-legend">
        <span><i style="--series: var(--accent)" />{{ t('profiles.legend_device') }}</span>
        <span v-if="standard"><i class="dashed" style="--series: var(--dim)" />{{ t('profiles.legend_standard') }}</span>
        <span v-if="fitted.dots"><i class="pe-dot-key" />{{ fitted.source === 'scaled' ? t('profiles.legend_scaled') : t('profiles.legend_stored') }}</span>
      </div>
      <EfficiencyChart :id="id" :title="title" :view="fitted" :standard="standard" @commit="emit('commit', $event)" />
      <p class="footnote pe-axes">{{ t('profiles.axes_efficiency', { unit: unitText }) }} · {{ t('profiles.chart_hint_model') }}</p>
      <p v-if="deviationText" class="footnote" data-deviation>{{ deviationText }}</p>
      <p v-if="sourceNote" class="footnote" data-source-note>{{ sourceNote }}</p>
      <div class="pe-values" data-values>
        <label v-for="field in FIELDS" :key="field">
          <span>{{ t(`profiles.value_${field}`) }} ({{ fieldUnit(field) }})</span>
          <input
            type="number" min="0" step="any" inputmode="decimal" :class="{ bad: bad[field] }" :name="`value_${id}_${field}`" :data-value="field"
            :value="shownValue(field)" @change="typeValue(field, $event)"
          >
        </label>
      </div>
      <ul class="pe-facts" data-facts><li v-for="(fact, index) in facts" :key="index">{{ fact }}</li></ul>
    </template>
    <template v-else-if="view?.mode === 'few'">
      <p class="footnote" data-direction-few>{{ t('profiles.few_points') }}</p>
      <p><button type="button" class="btn ghost" data-start-model :disabled="!startValues" @click="startValues && emit('start', startValues)">{{ t('profiles.few_start') }}</button></p>
    </template>
    <template v-else-if="view?.mode === 'lossless'">
      <p class="footnote" data-direction-lossless>{{ t('profiles.direction_lossless') }}</p>
      <p><button type="button" class="btn ghost" data-start-model :disabled="!startValues" @click="startValues && emit('start', startValues)">{{ t('profiles.lossless_start') }}</button></p>
    </template>
    <p v-else-if="view?.mode === 'off'" class="footnote" data-direction-off>{{ t('profiles.direction_off') }}</p>
    <p v-else-if="view?.mode === 'unused'" class="footnote" data-direction-unused>{{ t('profiles.direction_unused') }}</p>
    <p v-else-if="view?.mode === 'invalid'" class="footnote" data-direction-invalid>{{ t('profiles.direction_invalid') }}</p>

    <div v-if="view?.mode !== 'unused'" class="pe-single" :data-single="id">
      <div class="pe-single-row">
        <label>{{ t('profiles.single_label') }}
          <input
            type="number" step="any" inputmode="decimal" :name="`single_${id}`" :data-single-input="id" :class="{ bad: knownBad }"
            :value="knownShown" :disabled="measured" @input="typeKnown($event)" @change="typeKnown($event)"
          >
        </label>
        <button v-if="!measured && (known !== null || knownDraft)" type="button" class="btn ghost" data-single-remove @click="removeKnown()">{{ t('profiles.single_remove') }}</button>
      </div>
      <p v-if="measured" class="footnote" data-single-measured>{{ t('profiles.single_measured') }}</p>
      <p v-else class="footnote" data-single-hint>{{ knownHint }}</p>
      <p v-if="knownBad" class="field-error" role="alert" data-single-bad>{{ t(switchable ? 'profiles.single_invalid_ac' : 'profiles.single_invalid') }}</p>
      <p v-if="doubleScaling" class="footnote" data-single-double>{{ t('profiles.single_double') }}</p>
    </div>
  </section>
</template>
