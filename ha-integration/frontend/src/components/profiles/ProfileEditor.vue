<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import CurveEditor from '@/components/profiles/CurveEditor.vue'
import GridEditor from '@/components/profiles/GridEditor.vue'
import { useProfileEditor } from '@/composables/useProfileEditor'
import { useSettingsStore } from '@/stores/settings'
import type { DeviceRef, DeviceType, OverrideKey, SingleKey } from '@/types/profiles'
import { SINGLE_KEYS } from '@/types/profiles'
import {
  activeOverride, COP_GRID, curveDefs, emptyCurve, gridDefs, hasStandby, HEAT_PUMP_TYPES, limitScales, readCurve, readGrid, scalesCurves, singleKey,
  standbyPower, xScales,
  type CurveDef, type GridDef, type Scale,
} from '@/utils/profileDocs'
import { roundTo, type Curve } from '@/utils/profileCurves'

/**
 * Characteristic maps of the devices: pick a device, see the maps EOS really uses for it (profile and the
 * constant values of the device together), change them in charts and tables and save. Nothing is written
 * when the page opens. A standard profile or one that other devices use is never changed in place: the
 * edited map is saved as a copy that only this device gets.
 */
const { host } = useSettingsStore()
const { t, decimal } = host
const editor = useProfileEditor(host)
const {
  status, devices, selected, row, answer, draft, heatGrid, dirty, docDirty, issues, clearing, setting, estimates, known, entry, sharedWith, copyNeeded,
  canPlace, saveMode, placeConfirmed, affected, isOverride, canDelete, deleting, name, overwrite,
  nameProblem, standard, canSave, saving, message, problems, switching, writable, loading, failed,
} = editor

onMounted(() => void editor.load())

const type = computed<DeviceType | null>(() => selected.value?.type ?? null)
const heat = computed(() => type.value === 'heat_pump')
const reference = computed(() => answer.value?.reference ?? null)
// The vehicle standard profile this EOS ships, if any; an older EOS applies the battery profile to a vehicle.
const vehicleStandard = computed(() => editor.overview.value?.vehicle_standard ?? null)
// A profile may fix the capacity its watt values refer to (the AC charging chain of a vehicle).
const referenceKwh = computed(() => {
  const wh = draft.value?.['efficiency_reference_capacity_wh']
  return typeof wh === 'number' && Number.isFinite(wh) && wh > 0 ? decimal(wh / 1000, 1) : null
})
const referenceLabel = computed(() => (reference.value ? t('profiles.standard_label', { name: reference.value.name }) : ''))
const unitText = (scale: Scale) => t(`profiles.unit_${scale.unit}`)
const deviceTitle = (device: DeviceRef) => `${t(`profiles.type_${device.type}`)} ${device.id}`

// The unit of each axis kind; the first one is the most informative one the data allows.
const choice = reactive<Record<string, number>>({ c_rate: 0, load: 0, limit: 0 })
const scaleOf = (kind: 'c_rate' | 'load' | 'temperature'): Scale => {
  const scales = xScales(kind, row.value, draft.value ?? undefined)
  return scales[Math.min(kind === 'temperature' ? 0 : choice[kind] ?? 0, scales.length - 1)] ?? scales[0]!
}
const limitScale = computed<Scale>(() => {
  const scales = limitScales(draft.value ?? {}, row.value)
  return scales[Math.min(choice['limit'] ?? 0, scales.length - 1)] ?? scales[0]!
})
const scaleChoices = (kind: 'c_rate' | 'load' | 'limit') => (kind === 'limit' ? limitScales(draft.value ?? {}, row.value) : xScales(kind, row.value, draft.value ?? undefined))
const pick = (kind: 'c_rate' | 'load' | 'limit', index: number) => { choice[kind] = index }

const curves = computed(() => {
  const doc = draft.value
  const kind = type.value
  if (!doc || !kind) return []
  const result: { def: CurveDef; points: Curve; reference: Curve | null; missing: boolean }[] = []
  for (const def of curveDefs(kind)) {
    const points = readCurve(doc, def)
    const base = reference.value ? readCurve(reference.value.document, def) : null
    if (points) result.push({ def, points, reference: base, missing: false })
    else if (def.optional) result.push({ def, points: [], reference: base, missing: true })
  }
  return result
})
const grids = computed(() => {
  const doc = draft.value
  const kind = type.value
  if (!doc || !kind) return []
  return gridDefs(kind).map(def => ({ def, grid: def.key === 'cop' ? heatGrid.value : readGrid(doc, def), reference: reference.value && def.key !== 'cop' ? readGrid(reference.value.document, def) : null }))
    .filter((item): item is { def: GridDef; grid: NonNullable<typeof item.grid>; reference: typeof item.reference } => item.grid !== null)
})

// A curve of the device (an own curve DC to AC) replaces the profile curve and takes precedence over a known efficiency.
const active = (def: CurveDef) => {
  const found = activeOverride(row.value, def)
  return found && Array.isArray(found.value) && !clearing.value.includes(found.key) ? found : null
}
const percent = (fraction: number) => `${decimal(fraction * 100, 1)} %`
const estimateOf = (def: CurveDef) => {
  const key = singleKey(def)
  return key ? estimates.value[key] ?? null : null
}
// One value for every power: from the estimate, and until it arrives from the value itself where the profile does not scale.
const constantOf = (def: CurveDef): number | null => {
  const key = singleKey(def)
  const value = key ? editor.valueOf(key) : null
  if (value === null || value <= 0 || active(def)) return null
  const estimate = estimateOf(def)
  if (estimate) return estimate.mode === 'constant' && typeof estimate.value === 'number' ? estimate.value : null
  return scalesCurves(draft.value) ? null : value
}
const estimateCurve = (def: CurveDef): Curve | null => {
  const estimate = estimateOf(def)
  if (!estimate || estimate.mode !== 'scaled' || !estimate.x || !estimate.y || active(def)) return null
  return estimate.x.map((x, index) => ({ x, y: estimate.y![index]! }))
}
const deviceCurveOf = (def: CurveDef): Curve | null => {
  const found = active(def)
  if (found && Array.isArray(found.value)) return found.value.map(([x, y]) => ({ x, y }))
  return estimateCurve(def)
}
const deviceCurveLabel = (def: CurveDef) => {
  const key = singleKey(def)
  const value = key ? editor.valueOf(key) : null
  return active(def) ? t('profiles.legend_device_curve') : t('profiles.legend_estimate', { value: percent(value ?? 0) })
}

// The own curve of the device is the one banner left: a known efficiency has its own input below the curve.
const overrides = computed(() => (Object.entries(row.value?.overrides ?? {}) as [OverrideKey, number | readonly (readonly [number, number])[]][])
  .filter(([key]) => !(SINGLE_KEYS as readonly string[]).includes(key)))
const overrideText = (key: OverrideKey, value: number | readonly unknown[]) => t(`profiles.override_${key}`, { value: typeof value === 'number' ? percent(value) : String(value.length) })

// --- a known efficiency (one number) of the device -------------------------------------------------------------------
// What is shown while the person types is kept as typed: a value that is not valid stays in the field with a mark.
const singleDraft = reactive<Record<string, string>>({})
const singleBad = reactive<Record<string, boolean>>({})
watch(answer, () => {
  for (const key of Object.keys(singleDraft)) delete singleDraft[key]
  for (const key of Object.keys(singleBad)) delete singleBad[key]
})
// A direction the person draws takes no value: what was typed for it is gone, and so is its mark.
watch(() => (SINGLE_KEYS as readonly SingleKey[]).filter(key => editor.measured(key)), keys => {
  for (const key of keys) {
    delete singleDraft[key]
    delete singleBad[key]
  }
})
const singleShown = (key: SingleKey): string => {
  if (editor.measured(key)) return ''
  const typed = singleDraft[key]
  if (typed !== undefined) return typed
  const value = editor.valueOf(key)
  return value === null ? '' : String(roundTo(value * 100, 4))
}
function typeSingle(key: SingleKey, event: Event) {
  if (editor.measured(key)) return
  const raw = (event.target as HTMLInputElement).value
  singleDraft[key] = raw
  if (raw.trim() === '') {
    singleBad[key] = false
    editor.setValue(key, null)
    return
  }
  const percentValue = Number(raw.trim().replace(',', '.'))
  const fraction = percentValue / 100
  // AC charging can be switched off with 0; no other efficiency is 0 or above 100 %.
  const valid = Number.isFinite(percentValue) && ((key === 'ac_to_dc_efficiency' && fraction === 0) || (fraction > 0 && fraction <= 1))
  singleBad[key] = !valid
  if (valid) editor.setValue(key, roundTo(fraction, 6))
}
function removeSingle(key: SingleKey) {
  delete singleDraft[key]
  singleBad[key] = false
  editor.setValue(key, null)
}
const singleHint = (key: SingleKey) => (scalesCurves(draft.value) ? t('profiles.single_hint_scaled') : t('profiles.single_hint_constant')) + (key === 'ac_to_dc_efficiency' ? ` ${t('profiles.single_hint_ac')}` : '')
// A user file (a drawn curve of the person or of somebody else) scales where the profile asks for it: a known efficiency of the device
// would scale those points once more.
const doubleScaling = (key: SingleKey) => editor.valueOf(key) !== null && scalesCurves(draft.value) && entry.value?.source === 'user'
const singleEstimate = (def: CurveDef): string => {
  const key = singleKey(def)
  const estimate = estimateOf(def)
  if (!key || !estimate) return ''
  const value = editor.valueOf(key)
  if (estimate.mode === 'scaled') return t('profiles.single_estimate_scaled', { value: percent(value ?? 0) })
  if (estimate.mode === 'constant') return t(estimate.fallback ? 'profiles.single_estimate_fallback' : 'profiles.single_estimate_constant', { value: percent(estimate.value ?? 0) })
  return t(`profiles.single_estimate_${estimate.mode}`)
}

// The standby consumption of an inverter profile (W); older EOS versions have no such field.
const standby = computed(() => (type.value === 'inverter' && hasStandby(draft.value) ? standbyPower(draft.value) : null))
const standbyShown = ref<string | null>(null)
watch(answer, () => { standbyShown.value = null })
function typeStandby(event: Event) {
  const raw = (event.target as HTMLInputElement).value
  standbyShown.value = raw
  const watt = Number(raw.trim().replace(',', '.'))
  if (raw.trim() !== '' && Number.isFinite(watt) && watt >= 0) editor.setStandby(roundTo(watt, 3))
}
const standbyBad = computed(() => standbyShown.value !== null && !(standbyShown.value.trim() !== '' && Number(standbyShown.value.trim().replace(',', '.')) >= 0))

// The choice of another profile of the store for this device.
const pickable = computed(() => (type.value && type.value !== 'heat_pump' ? known.value : []))
const picked = computed(() => standard.value ?? answer.value?.profile ?? '')
const profileOption = (item: { readonly name: string; readonly source: string }) => (item.source === 'user' ? `${item.name} · ${t('profiles.option_user')}` : item.name)
const affectedText = computed(() => affected.value.map(deviceTitle).join(', '))

const effective = computed(() => {
  const values = row.value?.effective
  if (!values || !type.value) return []
  const kwh = (value: number | null | undefined) => (typeof value === 'number' ? `${decimal(value / 1000, 2)} kWh` : '—')
  const watt = (value: number | null | undefined) => (typeof value === 'number' ? `${decimal(value, 0)} W` : '—')
  const share = (value: number | null | undefined) => (typeof value === 'number' ? percent(value) : '—')
  if (type.value === 'inverter') {
    return [
      ['nominal_power_w', watt(values['nominal_power_w'])], ['max_ac_charge_power_w', watt(values['max_ac_charge_power_w'])],
      ['dc_to_ac_efficiency', share(values['dc_to_ac_efficiency'])], ['ac_to_dc_efficiency', share(values['ac_to_dc_efficiency'])],
    ] as const
  }
  return [
    ['nominal_capacity_wh', kwh(values['nominal_capacity_wh'])], ['max_charge_power_w', watt(values['max_charge_power_w'])],
    ['max_discharge_power_w', watt(values['max_discharge_power_w'])], ['charging_efficiency', share(values['charging_efficiency'])],
    ['discharging_efficiency', share(values['discharging_efficiency'])],
  ] as const
})

const badge = computed(() => {
  if (heat.value) return answer.value?.document ? 'custom' : 'preset'
  const current = entry.value
  if (!current) return null
  return current.source === 'package' ? 'standard' : current.packaged ? 'replaces' : 'custom'
})

const canRestore = computed(() => {
  const base = reference.value
  return !!base && !heat.value && (answer.value?.profile !== base.name || JSON.stringify(draft.value) !== JSON.stringify(base.document))
})
const sharedText = computed(() => sharedWith.value.map(deviceTitle).join(', '))

const nameLabel = computed(() => (nameProblem.value ? t(`profiles.${nameProblem.value}`) : ''))
const blocked = computed(() => (dirty.value && !writable.value ? 'read_mode' : dirty.value && issues.value && issues.value.count > 0 ? 'invalid' : null))
// The result of a save appears under the device head, not in the bar (which is gone once nothing is unsaved): bring it into view.
const statusBlock = ref<HTMLElement | null>(null)
const messageText = computed(() => {
  const current = message.value
  if (!current) return ''
  const first = host.lookup(`profiles.${current.key}`) ? t(`profiles.${current.key}`, current.values ?? {}) : t('profiles.reason_failed')
  return current.extra && host.lookup(`profiles.${current.extra}`) ? `${first} ${t(`profiles.${current.extra}`)}` : first
})
watch(messageText, async text => {
  if (!text) return
  await nextTick()
  statusBlock.value?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' })
})
const problemText = (path: string, code: string) => `${path || t('profiles.problem_document')}: ${host.lookup(`profiles.problem_${code}`) ?? code}`

function addDerating(def: CurveDef) {
  editor.setCurve(def, emptyCurve(def, [25, 60]))
}

// A heat pump on a catalog preset: the preset to switch to, or the start of an own map.
const preset = ref('')
const heatPumpType = ref<string>(HEAT_PUMP_TYPES[0])
const thermalMax = ref('')
const presets = computed(() => editor.overview.value?.heat_pump_presets ?? [])
const choosePreset = computed(() => preset.value || row.value?.preset || presets.value[0] || '')
const thermalValid = computed(() => Number(thermalMax.value) > 0)
</script>

<template>
  <section class="pe" data-profile-editor>
    <p v-if="status === 'loading'" class="footnote" role="status">{{ t('profiles.loading') }}</p>
    <p v-else-if="status === 'unsupported'" class="footnote" role="status" data-profiles-state="unsupported">{{ t('profiles.unsupported') }}</p>
    <div v-else-if="status === 'unavailable'" data-profiles-state="unavailable">
      <p class="footnote" role="status">{{ t('profiles.unavailable') }}</p>
      <p><button type="button" class="btn ghost" @click="editor.load()">{{ t('profiles.retry') }}</button></p>
    </div>
    <p v-else-if="!devices.length" class="footnote" role="status" data-profiles-state="empty">{{ t('profiles.no_devices') }}</p>
    <template v-else>
      <p class="footnote">{{ t('profiles.intro') }}</p>
      <div class="fc-choice pe-devices" role="group" :aria-label="t('profiles.devices')">
        <button
          v-for="device in devices"
          :key="`${device.type}-${device.id}`"
          type="button"
          :aria-pressed="selected?.type === device.type && selected?.id === device.id"
          :data-device="`${device.type}:${device.id}`"
          @click="editor.select(device)"
        >{{ deviceTitle(device) }}</button>
      </div>
      <div v-if="switching" class="notice-card tone-warn pe-switch" role="alert" data-profiles-switch>
        <span class="sev">{{ t('profiles.unsaved') }}</span>
        <div><b>{{ t('profiles.switch_title') }}</b><small>{{ t('profiles.switch_text') }}</small></div>
        <span class="savebar-actions">
          <button type="button" class="btn ghost" @click="editor.cancelSwitch()">{{ t('profiles.keep_editing') }}</button>
          <button type="button" class="btn primary" @click="editor.confirmSwitch()">{{ t('profiles.discard_and_switch') }}</button>
        </span>
      </div>
      <p v-if="loading && !answer" class="footnote" role="status">{{ t('profiles.loading') }}</p>
      <p v-else-if="failed" class="footnote field-error" role="alert" data-profiles-state="failed">{{ messageText || t('profiles.reason_eos_unreachable') }}</p>
      <article v-else-if="answer && row && type" class="pe-device" :data-device-open="`${type}:${row.id}`">
        <div class="pe-head">
          <div>
            <h2>{{ deviceTitle(row) }}</h2>
            <p v-if="!heat" class="footnote">{{ t('profiles.profile_name') }}: <b data-profile-name>{{ answer.profile }}</b></p>
            <label v-if="!heat && pickable.length > 1" class="footnote pe-pick">{{ t('profiles.profile_pick') }}
              <select name="profile_pick" data-profile-pick :value="picked" :disabled="saving || loading" @change="editor.choose(($event.target as HTMLSelectElement).value)">
                <option v-for="item in pickable" :key="item.name" :value="item.name">{{ profileOption(item) }}</option>
              </select>
            </label>
            <p v-else-if="row.preset" class="footnote">{{ t('profiles.preset_name') }}: <b data-profile-name>{{ row.preset }}</b></p>
            <p v-else-if="row.profile_id" class="footnote">{{ t('profiles.profile_name') }}: <b data-profile-name>{{ row.profile_id }}</b></p>
          </div>
          <div class="pe-badges">
            <span v-if="badge" class="tag" :class="{ accent: badge !== 'standard' && badge !== 'preset' }" data-badge>{{ t(`profiles.badge_${badge}`) }}</span>
            <span v-if="dirty" class="tag accent" data-dirty>{{ t('profiles.badge_changed') }}</span>
            <button v-if="!heat" type="button" class="btn ghost pe-restore" data-restore :disabled="!canRestore || saving" :title="reference ? t('profiles.restore_title', { name: reference.name }) : t('profiles.restore_missing')" @click="editor.restoreStandard()">{{ t('profiles.restore') }}</button>
          </div>
        </div>
        <div v-if="messageText || !writable || (!heat && !reference)" ref="statusBlock" class="pe-status pe-notes" data-profile-status>
          <p v-if="!writable" class="footnote" data-read-mode>{{ t('profiles.read_mode_idle') }}</p>
          <p v-if="!heat && !reference" class="footnote" data-no-reference>{{ t('profiles.restore_missing') }}</p>
          <p v-if="messageText" class="pe-message" :class="message?.tone" role="status" data-profiles-message>{{ messageText }}</p>
          <p v-if="message?.detail" class="footnote pe-detail" data-profiles-detail>{{ t('profiles.eos_says') }} {{ message.detail }}</p>
        </div>
        <p v-if="sharedWith.length" class="footnote pe-shared" data-shared>{{ t('profiles.shared', { devices: sharedText }) }}<template v-if="canPlace">{{ ` ${t('profiles.shared_place_hint')}` }}</template></p>
        <div v-if="isOverride" class="notice-card tone-info pe-override" data-override-file>
          <span class="sev">{{ t('profiles.override_file_label') }}</span>
          <div>
            <b>{{ t('profiles.override_file_title', { profile: answer.profile ?? '' }) }}</b>
            <small>{{ t('profiles.override_file_text') }}</small>
          </div>
          <button type="button" class="btn ghost" data-delete-override :disabled="!canDelete" @click="editor.askDelete()">{{ t('profiles.delete_override') }}</button>
        </div>
        <div v-if="deleting" class="notice-card tone-warn pe-override" role="alert" data-delete-confirm>
          <span class="sev">{{ t('profiles.delete_confirm_label') }}</span>
          <div>
            <b>{{ t('profiles.delete_confirm_title', { profile: answer.profile ?? '' }) }}</b>
            <small>{{ t('profiles.delete_confirm_text', { devices: affectedText || deviceTitle(row), profile: answer.profile ?? '' }) }}</small>
          </div>
          <span class="savebar-actions">
            <button type="button" class="btn ghost" data-delete-cancel @click="editor.cancelDelete()">{{ t('profiles.delete_cancel') }}</button>
            <button type="button" class="btn primary" data-delete-go :disabled="saving" @click="editor.deleteOverride()">{{ t('profiles.delete_go') }}</button>
          </span>
        </div>
        <p v-if="type === 'electric_vehicle'" class="footnote" data-ev-note>{{ vehicleStandard ? t('profiles.ev_note', { name: vehicleStandard }) : t('profiles.ev_note_old', { name: 'generic-ev' }) }}</p>
        <p v-if="referenceKwh !== null" class="footnote" data-reference-capacity>{{ t('profiles.reference_capacity', { kwh: referenceKwh }) }}</p>

        <div v-if="effective.length" class="kpis pe-effective" :aria-label="t('profiles.effective_title')">
          <div v-for="[key, value] in effective" :key="key"><small>{{ t(`profiles.effective_${key}`) }}</small><strong>{{ value }}</strong></div>
        </div>
        <p v-if="effective.length" class="footnote">{{ t('profiles.effective_note') }}</p>
        <p v-if="!heat" class="footnote" data-curve-note>{{ t('profiles.curve_before_note') }}</p>

        <div v-for="[key, value] in overrides" :key="key" class="notice-card tone-info pe-override" :class="{ cleared: clearing.includes(key) }" :data-override="key">
          <span class="sev">{{ t('profiles.override_label') }}</span>
          <div>
            <b>{{ overrideText(key, value) }}</b>
            <small>{{ clearing.includes(key) ? t('profiles.override_removed') : t('profiles.override_hint') }}</small>
          </div>
          <button type="button" class="btn ghost" @click="editor.clearOverride(key, !clearing.includes(key))">{{ clearing.includes(key) ? t('profiles.override_keep') : t('profiles.override_remove') }}</button>
        </div>

        <!-- batteries, vehicles and inverters: curves -->
        <template v-if="!heat">
          <section v-for="group in (['c_rate', 'load'] as const)" v-show="curves.some(item => item.def.xKind === group)" :key="group" class="pe-section" :data-section="group">
            <div class="pe-section-head">
              <h3>{{ t(`profiles.section_${group}`) }}</h3>
              <div class="fc-choice" role="group" :aria-label="t('profiles.unit_choice')">
                <button v-for="(scale, index) in scaleChoices(group)" :key="scale.unit" type="button" :aria-pressed="(choice[group] ?? 0) === index || scaleChoices(group).length === 1" :data-unit="scale.unit" @click="pick(group, index)">{{ unitText(scale) }}</button>
              </div>
            </div>
            <template v-for="item in curves.filter(entryItem => entryItem.def.xKind === group)" :key="item.def.key">
              <CurveEditor
                :id="item.def.key"
                :title="t(type === 'electric_vehicle' && item.def.key === 'charge_efficiency' ? 'profiles.curve_charge_efficiency_ev' : `profiles.curve_${item.def.key}`)"
                :points="item.points"
                :rules="item.def.rules"
                :x-label="t('profiles.axis_power')"
                :x-scale="scaleOf(item.def.xKind)"
                :x-unit-text="unitText(scaleOf(item.def.xKind))"
                :y-label="t('profiles.axis_efficiency')"
                y-unit-text="%"
                :reference="item.reference"
                :reference-label="referenceLabel"
                :constant="constantOf(item.def)"
                :constant-label="t('profiles.legend_constant', { value: percent(constantOf(item.def) ?? 0) })"
                :device-curve="deviceCurveOf(item.def)"
                :device-curve-label="deviceCurveLabel(item.def)"
                :estimate="estimateCurve(item.def)"
                :estimate-header="t('profiles.estimate_header')"
                :problems="issues?.curves[item.def.key]"
                @change="editor.setCurve(item.def, $event)"
              />
              <div v-if="singleKey(item.def)" class="pe-single" :data-single="singleKey(item.def)">
                <div class="pe-single-row">
                  <label>{{ t('profiles.single_label') }}
                    <input
                      type="number" step="any" inputmode="decimal" :name="`single_${singleKey(item.def)}`" :data-single-input="singleKey(item.def)"
                      :class="{ bad: singleBad[singleKey(item.def)!] }" :value="singleShown(singleKey(item.def)!)" :disabled="editor.measured(singleKey(item.def)!)"
                      @input="typeSingle(singleKey(item.def)!, $event)" @change="typeSingle(singleKey(item.def)!, $event)"
                    >
                  </label>
                  <button v-if="!editor.measured(singleKey(item.def)!) && (editor.valueOf(singleKey(item.def)!) !== null || singleDraft[singleKey(item.def)!])" type="button" class="btn ghost" data-single-remove @click="removeSingle(singleKey(item.def)!)">{{ t('profiles.single_remove') }}</button>
                </div>
                <p v-if="editor.measured(singleKey(item.def)!)" class="footnote" data-single-measured>{{ t('profiles.single_measured') }}</p>
                <p v-else class="footnote" data-single-hint>{{ singleHint(singleKey(item.def)!) }}</p>
                <p v-if="singleBad[singleKey(item.def)!]" class="field-error" role="alert" data-single-bad>{{ t(singleKey(item.def) === 'ac_to_dc_efficiency' ? 'profiles.single_invalid_ac' : 'profiles.single_invalid') }}</p>
                <p v-if="singleEstimate(item.def)" class="footnote pe-single-estimate" data-single-estimate>{{ singleEstimate(item.def) }}</p>
                <p v-if="doubleScaling(singleKey(item.def)!)" class="footnote" data-single-double>{{ t('profiles.single_double') }}</p>
              </div>
            </template>
          </section>
          <section v-if="curves.some(item => item.def.xKind === 'temperature')" class="pe-section" data-section="temperature">
            <h3>{{ t('profiles.section_temperature') }}</h3>
            <template v-for="item in curves.filter(entryItem => entryItem.def.xKind === 'temperature')" :key="item.def.key">
              <div v-if="item.missing" class="pe-empty" :data-curve="item.def.key">
                <p class="footnote">{{ t('profiles.derating_none') }}</p>
                <p><button type="button" class="btn ghost" data-add-curve @click="addDerating(item.def)">{{ t('profiles.derating_add') }}</button></p>
              </div>
              <CurveEditor
                v-else
                :id="item.def.key"
                :title="t(`profiles.curve_${item.def.key}`)"
                :points="item.points"
                :rules="item.def.rules"
                :x-label="t('profiles.axis_temperature')"
                :x-scale="scaleOf('temperature')"
                :x-unit-text="unitText(scaleOf('temperature'))"
                :y-label="t('profiles.axis_derating')"
                y-unit-text="%"
                :reference="item.reference"
                :reference-label="referenceLabel"
                :problems="issues?.curves[item.def.key]"
                @change="editor.setCurve(item.def, $event)"
              />
            </template>
          </section>

          <!-- inverters: the standby consumption (only EOS versions that have the field) -->
          <section v-if="standby !== null" class="pe-section" data-section="standby">
            <h3>{{ t('profiles.section_standby') }}</h3>
            <label class="pe-single-row">{{ t('profiles.standby_label') }}
              <input type="number" min="0" step="any" inputmode="decimal" name="standby_power_w" data-standby :class="{ bad: standbyBad || issues?.standby }"
                     :value="standbyShown ?? String(standby)" @input="typeStandby($event)" @change="typeStandby($event)">
            </label>
            <p class="footnote" data-standby-note>{{ t('profiles.standby_note') }}</p>
            <p v-if="standbyBad || issues?.standby" class="field-error" role="alert">{{ t('profiles.standby_invalid') }}</p>
          </section>

          <!-- batteries and vehicles: limits over temperature and state of charge -->
          <section v-if="grids.length" class="pe-section" data-section="limits">
            <div class="pe-section-head">
              <h3>{{ t('profiles.section_limits') }}</h3>
              <div v-if="scaleChoices('limit').length > 1" class="fc-choice" role="group" :aria-label="t('profiles.unit_choice')">
                <button v-for="(scale, index) in scaleChoices('limit')" :key="scale.unit" type="button" :aria-pressed="(choice['limit'] ?? 0) === index" :data-unit="scale.unit" @click="pick('limit', index)">{{ unitText(scale) }}</button>
              </div>
            </div>
            <GridEditor
              v-for="item in grids"
              :id="item.def.key"
              :key="item.def.key"
              :title="t(`profiles.grid_${item.def.key}`)"
              :grid="item.grid"
              :rules="item.def.rules"
              :row-label="t('profiles.axis_temperature')"
              row-unit="°C"
              :col-label="t('profiles.axis_soc')"
              col-unit="%"
              :value-label="t('profiles.axis_limit')"
              :value-unit="unitText(limitScale)"
              :factor="limitScale.factor"
              :digits="limitScale.digits"
              :reference="item.reference"
              :reference-label="referenceLabel"
              tone="limit"
              @edit="editor.editGrid(item.def, $event)"
            />
            <p class="footnote">{{ t('profiles.limits_shared_axes') }}</p>
          </section>
        </template>

        <!-- heat pump -->
        <template v-else>
          <section class="pe-section" data-section="cop">
            <h3>{{ t('profiles.section_cop') }}</h3>
            <template v-if="draft && heatGrid">
              <p v-if="row.operating_points" class="footnote" data-operating-points>{{ t('profiles.cop_operating_points') }}</p>
              <template v-else>
                <GridEditor
                  :id="COP_GRID.key"
                  :title="t('profiles.grid_cop')"
                  :grid="heatGrid"
                  :rules="COP_GRID.rules"
                  :row-label="t('profiles.axis_outdoor')"
                  row-unit="°C"
                  :col-label="t('profiles.axis_delivery')"
                  col-unit="°C"
                  value-label="COP"
                  value-unit="COP"
                  :factor="1"
                  :digits="2"
                  tone="cop"
                  @edit="editor.editGrid(COP_GRID, $event)"
                />
                <p class="footnote">{{ t('profiles.cop_note') }}</p>
              </template>
            </template>
            <template v-else>
              <p class="footnote" data-preset-note>{{ t('profiles.preset_note', { preset: row.preset ?? '' }) }}</p>
              <div class="fields pe-preset">
                <label>{{ t('profiles.preset_choose') }}
                  <select name="heat_pump_preset" :value="choosePreset" @change="preset = ($event.target as HTMLSelectElement).value">
                    <option v-for="item in presets" :key="item" :value="item">{{ item }}</option>
                  </select>
                </label>
              </div>
              <p><button type="button" class="btn ghost" data-use-preset :disabled="!writable || saving || !choosePreset || choosePreset === row.preset" @click="editor.usePreset(choosePreset)">{{ t('profiles.preset_use') }}</button></p>
              <h3>{{ t('profiles.custom_title') }}</h3>
              <p class="footnote">{{ t('profiles.custom_note') }}</p>
              <div class="fields pe-preset">
                <label>{{ t('profiles.custom_type') }}
                  <select v-model="heatPumpType" name="heat_pump_type"><option v-for="item in HEAT_PUMP_TYPES" :key="item" :value="item">{{ t(`profiles.heat_pump_type_${item}`) }}</option></select>
                </label>
                <label>{{ t('profiles.custom_thermal_max') }}
                  <input v-model="thermalMax" name="thermal_max_w" type="number" min="1" step="any">
                </label>
              </div>
              <p><button type="button" class="btn ghost" data-start-custom :disabled="!thermalValid" @click="editor.startCustom({ heatPumpType, thermalMaxW: Number(thermalMax) })">{{ t('profiles.custom_start') }}</button></p>
            </template>
            <template v-if="draft && heatGrid && presets.length">
              <p class="footnote">{{ t('profiles.back_to_preset') }}</p>
              <div class="fields pe-preset">
                <label>{{ t('profiles.preset_choose') }}
                  <select name="heat_pump_preset" :value="choosePreset" @change="preset = ($event.target as HTMLSelectElement).value">
                    <option v-for="item in presets" :key="item" :value="item">{{ item }}</option>
                  </select>
                </label>
              </div>
              <p><button type="button" class="btn ghost" data-use-preset :disabled="!writable || saving || !choosePreset || dirty" @click="editor.usePreset(choosePreset)">{{ t('profiles.preset_use') }}</button></p>
            </template>
          </section>
        </template>

        <div v-if="(dirty && !heat) || standard || problems.length" class="pe-save-info" data-save-info>
          <div v-if="canPlace && docDirty && !heat && !standard" class="pe-mode" role="radiogroup" :aria-label="t('profiles.mode_title')" data-save-mode>
            <label><input v-model="saveMode" type="radio" name="save_mode" value="copy" data-mode-copy> {{ t('profiles.mode_copy') }}</label>
            <label><input v-model="saveMode" type="radio" name="save_mode" value="place" data-mode-place> {{ t('profiles.mode_place') }}</label>
          </div>
          <div v-if="saveMode === 'place' && canPlace && docDirty && !heat && !standard" class="notice-card tone-warn pe-confirm" role="alert" data-place-warning>
            <span class="sev">{{ t('profiles.place_label') }}</span>
            <div>
              <b>{{ t('profiles.place_title', { profile: answer.profile ?? '' }) }}</b>
              <small>{{ t('profiles.place_warning', { devices: affectedText || deviceTitle(row), profile: answer.profile ?? '' }) }}</small>
            </div>
            <label class="switch"><b>{{ t('profiles.place_confirm') }}</b><input v-model="placeConfirmed" name="place_confirm" type="checkbox" class="toggle" data-place-confirm></label>
          </div>
          <div v-else-if="docDirty && !heat && !standard" class="pe-name">
            <label>{{ copyNeeded ? t('profiles.name_copy') : t('profiles.name_place') }}
              <input v-model="name" name="profile_name" type="text" maxlength="100" autocomplete="off" :class="{ bad: nameProblem }" :placeholder="copyNeeded ? '' : answer.profile ?? ''">
            </label>
            <p class="footnote">{{ copyNeeded ? t('profiles.copy_explain', { profile: answer.profile ?? '', device: deviceTitle(row) }) : t('profiles.place_explain', { profile: answer.profile ?? '' }) }}</p>
            <label v-if="nameProblem === 'name_exists'" class="switch"><b>{{ t('profiles.overwrite') }}</b><input v-model="overwrite" name="overwrite" type="checkbox" class="toggle"></label>
            <p v-if="nameLabel" class="field-error" role="alert">{{ nameLabel }}</p>
          </div>
          <p v-else-if="dirty && !docDirty && !heat && !standard" class="footnote" data-value-note>{{ t('profiles.value_only_note', { profile: answer.profile ?? '', device: deviceTitle(row) }) }}</p>
          <p v-if="standard" class="footnote" data-standard-note>{{ standard === reference?.name ? t('profiles.assign_standard', { name: standard }) : t('profiles.assign_profile', { name: standard }) }}</p>
          <ul v-if="problems.length" class="footnote pe-problems">
            <li v-for="(item, index) in problems" :key="index">{{ problemText(item.path, item.code) }}</li>
          </ul>
        </div>
        <div v-if="dirty || standard" class="pe-actions" data-profile-actions>
          <div v-if="blocked" class="pe-status" data-profile-blocked>
            <p v-if="blocked === 'read_mode'" class="footnote" role="status" data-read-mode-blocked>{{ t('profiles.read_mode') }}</p>
            <p v-else class="field-error" role="status">{{ t('profiles.invalid') }}</p>
          </div>
          <div class="savebar-actions pe-buttons">
            <button type="button" class="btn primary" data-save :disabled="!canSave" @click="editor.save()">{{ saving ? t('profiles.saving') : t('profiles.save') }}</button>
            <button type="button" class="btn ghost" data-discard :disabled="!dirty || saving" @click="editor.discard()">{{ t('profiles.cancel') }}</button>
          </div>
        </div>
      </article>
    </template>
  </section>
</template>
