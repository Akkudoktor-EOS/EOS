<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import CurveEditor from '@/components/profiles/CurveEditor.vue'
import DirectionEditor from '@/components/profiles/DirectionEditor.vue'
import GridEditor from '@/components/profiles/GridEditor.vue'
import OperatingPointsChart from '@/components/profiles/OperatingPointsChart.vue'
import { DIRECTIONS, useProfileEditor } from '@/composables/useProfileEditor'
import { useSettingsStore } from '@/stores/settings'
import type { CheckIssue, DeviceRef, DeviceType, OverrideKey, SingleKey } from '@/types/profiles'
import { SINGLE_KEYS } from '@/types/profiles'
import {
  COP_GRID, curveDefs, emptyCurve, gridDefs, hasStandby, HEAT_PUMP_TYPES, limitScales, readCurve, readGrid, scalesCurves, standbyPower,
  type CurveDef, type GridDef, type Scale,
} from '@/utils/profileDocs'
import { roundTo, type Curve } from '@/utils/profileCurves'

/**
 * Characteristic maps of the devices: pick a device and see what EOS really uses for it as one curve per direction, with
 * handles to move it and three values it consists of; the limit maps and the heat pump COP are tables. Nothing is written when
 * the page opens. A standard or a curve that other devices use is never changed in place: the edited curve is saved as a
 * copy that only this device gets, unless the person asks to change it for all.
 */
const { host } = useSettingsStore()
const { t, decimal } = host
const editor = useProfileEditor(host)
const {
  status, devices, selected, row, answer, draft, heatGrid, dirty, docDirty, issues, clearing, views, standards, known, entry, sharedWith, copyNeeded,
  canPlace, saveMode, placeConfirmed, affected, isOverride, canDelete, deleting, name, overwrite, nameProblem, standard, canSave, saving, message,
  problems, switching, writable, loading, failed, limitIssues, canMakeConsistent, copIssues, copClamped,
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
/** A standard by a readable name; another name stays as it is. */
const readable = (profile: string) => (host.lookup(`profiles.standard_name_${profile}`) ? t(`profiles.standard_name_${profile}`) : profile)
const baseLabel = (item: { readonly name: string; readonly source: string }) => (item.source === 'user' ? t('profiles.own_curve_name', { name: item.name }) : readable(item.name))
const baseName = computed(() => {
  if (heat.value) return row.value?.preset ? t('profiles.base_preset', { name: row.value.preset }) : t('profiles.own_curve')
  // The name of an own curve (often made by the page) is only shown where several are told apart.
  return entry.value?.source === 'user' ? t('profiles.own_curve') : readable(answer.value?.profile ?? '')
})
const referenceLabel = computed(() => (reference.value ? t('profiles.standard_label', { name: readable(reference.value.name) }) : ''))
const unitText = (scale: Scale) => t(`profiles.unit_${scale.unit}`)
const deviceTitle = (device: DeviceRef) => `${t(`profiles.type_${device.type}`)} ${device.id}`
const percent = (fraction: number) => `${decimal(fraction * 100, 1)} %`

// --- the curves ---------------------------------------------------------------------------------------------------------------
const directions = computed<readonly SingleKey[]>(() => (type.value ? DIRECTIONS[type.value] : []))
const directionTitle = (key: SingleKey) => t(type.value === 'electric_vehicle' && key === 'charge_efficiency' ? 'profiles.curve_charge_efficiency_ev' : `profiles.curve_${key}`)
// A user file (a drawn curve of the person or of somebody else) scales where the profile asks for it: a known efficiency of the device
// would scale those points once more.
const doubleScaling = (key: SingleKey) => editor.valueOf(key) !== null && scalesCurves(draft.value) && entry.value?.source === 'user'
const deratingDef = computed<CurveDef | null>(() => (type.value ? curveDefs(type.value).find(def => def.key === 'power_derating') ?? null : null))
const derating = computed(() => {
  const def = deratingDef.value
  const doc = draft.value
  if (!def || !doc) return null
  const points = readCurve(doc, def)
  const base = reference.value ? readCurve(reference.value.document, def) : null
  return { def, points: points ?? [], reference: base, missing: points === null }
})
function addDerating(def: CurveDef) {
  editor.setCurve(def, emptyCurve(def, [25, 60]))
}

// An own curve of the device (DC to AC) takes precedence; it goes with the next save when a curve was drawn, or on request.
const overrides = computed(() => (Object.entries(row.value?.overrides ?? {}) as [OverrideKey, number | readonly unknown[]][])
  .filter(([key]) => !(SINGLE_KEYS as readonly string[]).includes(key)))
const overrideText = (key: OverrideKey, value: number | readonly unknown[]) => t(`profiles.override_${key}`, { value: typeof value === 'number' ? percent(value) : String(value.length) })

// --- the grids --------------------------------------------------------------------------------------------------------------------
const choice = reactive<Record<string, number>>({ limit: 0 })
const limitScale = computed<Scale>(() => {
  const scales = limitScales(draft.value ?? {}, row.value)
  return scales[Math.min(choice['limit'] ?? 0, scales.length - 1)] ?? scales[0]!
})
const scaleChoices = computed(() => limitScales(draft.value ?? {}, row.value))
const grids = computed(() => {
  const doc = draft.value
  const kind = type.value
  if (!doc || !kind) return []
  return gridDefs(kind).map(def => ({ def, grid: def.key === 'cop' ? heatGrid.value : readGrid(doc, def), reference: reference.value && def.key !== 'cop' ? readGrid(reference.value.document, def) : null }))
    .filter((item): item is { def: GridDef; grid: NonNullable<typeof item.grid>; reference: typeof item.reference } => item.grid !== null)
})
const MAX_LISTED = 5
const limitTexts = computed(() => {
  const seen = new Set<string>()
  const lines: string[] = []
  for (const item of limitIssues.value) {
    const key = `${item.map ?? ''}:${item.code}`
    if (seen.has(key)) continue
    seen.add(key)
    lines.push(t(`profiles.limit_issue_${item.code}`, { map: t(`profiles.grid_${item.map ?? 'charge_limit_crate'}`) }))
  }
  return lines
})
const copText = (item: CheckIssue): string => {
  const grid = heatGrid.value
  const outdoor = grid && item.row !== undefined ? grid.rows[item.row] : undefined
  const delivery = grid && item.col !== undefined ? grid.cols[item.col] : undefined
  return t(`profiles.cop_issue_${item.code}`, { outdoor: outdoor === undefined ? '' : String(outdoor), delivery: delivery === undefined ? '' : String(delivery) })
}
const copTexts = computed(() => copIssues.value.map(copText))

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

// The choice of another base for this device.
const picking = ref(false)
const pickable = computed(() => (type.value && type.value !== 'heat_pump' ? known.value : []))
const picked = computed(() => standard.value ?? answer.value?.profile ?? '')
const affectedText = computed(() => affected.value.map(deviceTitle).join(', '))
const sharedText = computed(() => sharedWith.value.map(deviceTitle).join(', '))
async function pick(event: Event) {
  await editor.choose((event.target as HTMLSelectElement).value)
  picking.value = false
}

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

const nameLabel = computed(() => (nameProblem.value ? t(`profiles.${nameProblem.value}`) : ''))
const blocked = computed(() => (dirty.value && !writable.value ? 'read_mode' : dirty.value && issues.value && issues.value.count > 0 ? 'invalid' : dirty.value && nameProblem.value ? 'name' : null))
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

// A heat pump on a catalog preset: the preset to switch to, or the start of an own map.
const preset = ref('')
const heatPumpType = ref<string>(HEAT_PUMP_TYPES[0])
const thermalMax = ref('')
const presets = computed(() => editor.overview.value?.heat_pump_presets ?? [])
const choosePreset = computed(() => preset.value || row.value?.preset || presets.value[0] || '')
const thermalValid = computed(() => Number(thermalMax.value) > 0)
const placing = computed(() => saveMode.value === 'place' && canPlace.value)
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
            <p class="footnote pe-base" data-base>
              <span data-base-name>{{ t('profiles.base_line', { name: baseName }) }}</span>
              <template v-if="pickable.length > 1">
                · <button type="button" class="pe-link" data-base-change :aria-expanded="picking" @click="picking = !picking">{{ t('profiles.base_change') }}</button>
              </template>
            </p>
            <label v-if="picking && pickable.length > 1" class="footnote pe-pick">{{ t('profiles.base_pick') }}
              <select name="profile_pick" data-profile-pick :value="picked" :disabled="saving || loading" @change="pick($event)">
                <option v-for="item in pickable" :key="item.name" :value="item.name">{{ baseLabel(item) }}</option>
              </select>
            </label>
          </div>
          <div class="pe-badges">
            <span v-if="dirty" class="tag accent" data-dirty>{{ t('profiles.badge_changed') }}</span>
            <button v-if="!heat" type="button" class="btn ghost pe-restore" data-restore :disabled="!canRestore || saving" :title="reference ? t('profiles.restore_title', { name: readable(reference.name) }) : t('profiles.restore_missing')" @click="editor.restoreStandard()">{{ t('profiles.restore') }}</button>
          </div>
        </div>
        <div v-if="messageText || !writable || (!heat && !reference)" ref="statusBlock" class="pe-status pe-notes" data-profile-status>
          <p v-if="!writable" class="footnote" data-read-mode>{{ t('profiles.read_mode_idle') }}</p>
          <p v-if="!heat && !reference" class="footnote" data-no-reference>{{ t('profiles.restore_missing') }}</p>
          <p v-if="messageText" class="pe-message" :class="message?.tone" role="status" data-profiles-message>{{ messageText }}</p>
          <p v-if="message?.detail" class="footnote pe-detail" data-profiles-detail>{{ t('profiles.eos_says') }} {{ message.detail }}</p>
        </div>
        <p v-if="sharedWith.length && !(canPlace && docDirty && !standard)" class="footnote pe-shared" data-shared>{{ t('profiles.shared', { devices: sharedText }) }}</p>
        <p v-if="type === 'electric_vehicle'" class="footnote" data-ev-note>{{ vehicleStandard ? t('profiles.ev_note', { name: readable(vehicleStandard) }) : t('profiles.ev_note_old', { name: readable('generic-ev') }) }}</p>
        <p v-if="referenceKwh !== null" class="footnote" data-reference-capacity>{{ t('profiles.reference_capacity', { kwh: referenceKwh }) }}</p>

        <div v-for="[key, value] in overrides" :key="key" class="notice-card tone-info pe-override" :class="{ cleared: clearing.includes(key) }" :data-override="key">
          <span class="sev">{{ t('profiles.override_label') }}</span>
          <div>
            <b>{{ overrideText(key, value) }}</b>
            <small>{{ clearing.includes(key) ? t('profiles.override_removed') : t('profiles.override_hint') }}</small>
          </div>
          <button type="button" class="btn ghost" @click="editor.clearOverride(key, !clearing.includes(key))">{{ clearing.includes(key) ? t('profiles.override_keep') : t('profiles.override_remove') }}</button>
        </div>

        <!-- batteries, vehicles and inverters: one picture per direction -->
        <template v-if="!heat">
          <DirectionEditor
            v-for="key in directions"
            :id="key"
            :key="key"
            :title="directionTitle(key)"
            :view="views[key]"
            :standard="standards[key] ?? null"
            :known="editor.valueOf(key)"
            :measured="editor.measured(key)"
            :switchable="key === 'ac_to_dc_efficiency'"
            :scales="scalesCurves(draft)"
            :double-scaling="doubleScaling(key)"
            :epoch="editor.epoch.value"
            @commit="editor.fitCurve(key, { points: $event })"
            @typed="editor.fitCurve(key, { shown: $event })"
            @known="editor.setValue(key, $event)"
            @start="editor.fitCurve(key, { shown: $event })"
          />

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

          <details v-if="derating" class="pe-fold" data-section="temperature">
            <summary>{{ t('profiles.section_temperature') }}</summary>
            <div v-if="derating.missing" class="pe-empty" :data-curve="derating.def.key">
              <p class="footnote">{{ t('profiles.derating_none') }}</p>
              <p><button type="button" class="btn ghost" data-add-curve @click="addDerating(derating.def)">{{ t('profiles.derating_add') }}</button></p>
            </div>
            <CurveEditor
              v-else
              :id="derating.def.key"
              :title="t(`profiles.curve_${derating.def.key}`)"
              :points="derating.points"
              :rules="derating.def.rules"
              :x-label="t('profiles.axis_temperature')"
              :x-scale="{ unit: 'degC', factor: 1, digits: 1 }"
              :x-unit-text="t('profiles.unit_degC')"
              :y-label="t('profiles.axis_derating')"
              y-unit-text="%"
              :reference="derating.reference"
              :reference-label="referenceLabel"
              :problems="issues?.curves[derating.def.key]"
              @change="editor.setCurve(derating.def, $event)"
            />
          </details>

          <!-- batteries and vehicles: limits over temperature and state of charge -->
          <details v-if="grids.length" class="pe-fold" data-section="limits" :open="limitIssues.length > 0 || undefined">
            <summary>{{ t('profiles.section_limits') }}<span v-if="limitIssues.length" class="tag warn pe-count" data-limit-count>{{ t('profiles.issue_count', { count: limitTexts.length }) }}</span></summary>
            <div v-if="scaleChoices.length > 1" class="fc-choice" role="group" :aria-label="t('profiles.unit_choice')">
              <button v-for="(scale, index) in scaleChoices" :key="scale.unit" type="button" :aria-pressed="(choice['limit'] ?? 0) === index" :data-unit="scale.unit" @click="choice['limit'] = index">{{ unitText(scale) }}</button>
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
            <div v-if="limitTexts.length" class="notice-card tone-warn pe-physics" role="status" data-limit-issues>
              <span class="sev">{{ t('profiles.issue_label') }}</span>
              <div>
                <b>{{ t('profiles.limit_issues_title') }}</b>
                <small v-for="(line, index) in limitTexts" :key="index">{{ line }}</small>
                <small>{{ t('profiles.limit_fix_note') }}</small>
              </div>
              <button type="button" class="btn ghost" data-limit-fix :disabled="!canMakeConsistent || saving" @click="editor.makeConsistent()">{{ t('profiles.limit_fix') }}</button>
            </div>
          </details>
        </template>

        <!-- heat pump -->
        <template v-else>
          <section class="pe-section" data-section="cop">
            <h3>{{ t(row.operating_points && answer?.operating_view ? 'profiles.section_operating' : 'profiles.section_cop') }}</h3>
            <template v-if="draft && heatGrid">
              <template v-if="row.operating_points">
                <template v-if="answer?.operating_view">
                  <p class="footnote" data-operating-points>{{ t('profiles.op_explain') }}</p>
                  <OperatingPointsChart id="operating-points" :view="answer.operating_view" />
                </template>
                <p v-else class="footnote" data-operating-points data-operating-none>{{ t('profiles.op_none') }}</p>
              </template>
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
                <p v-if="copClamped" class="footnote" role="status" data-cop-clamped>{{ t('profiles.cop_clamped', { count: copClamped }) }}</p>
                <div v-if="copTexts.length" class="notice-card tone-warn pe-physics" role="status" data-cop-issues>
                  <span class="sev">{{ t('profiles.issue_label') }}</span>
                  <div>
                    <b>{{ t('profiles.cop_issues_title') }}</b>
                    <small v-for="(line, index) in copTexts.slice(0, MAX_LISTED)" :key="index">{{ line }}</small>
                    <small v-if="copTexts.length > MAX_LISTED">{{ t('profiles.issues_more', { count: copTexts.length - MAX_LISTED }) }}</small>
                  </div>
                </div>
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
          <label v-if="canPlace && docDirty && !heat && !standard" class="switch pe-place" data-save-mode>
            <b>{{ sharedWith.length ? t('profiles.place_ask_shared', { devices: sharedText }) : t('profiles.place_ask_own') }}</b>
            <input type="checkbox" class="toggle" name="place_for_all" data-place :checked="placing" @change="editor.setPlace(($event.target as HTMLInputElement).checked)">
          </label>
          <div v-if="placing && docDirty && !heat && !standard" class="notice-card tone-warn pe-confirm" role="alert" data-place-warning>
            <span class="sev">{{ t('profiles.place_label') }}</span>
            <div>
              <b>{{ t('profiles.place_title') }}</b>
              <small>{{ t('profiles.place_warning', { devices: affectedText || deviceTitle(row) }) }}</small>
            </div>
          </div>
          <p v-else-if="docDirty && !heat && !standard" class="footnote" data-copy-note>{{ copyNeeded ? t('profiles.copy_plain', { device: deviceTitle(row) }) : t('profiles.place_plain') }}</p>
          <p v-else-if="dirty && !docDirty && !heat && !standard" class="footnote" data-value-note>{{ t('profiles.value_only_note', { device: deviceTitle(row) }) }}</p>
          <p v-if="standard" class="footnote" data-standard-note>{{ t('profiles.assign_plain', { name: readable(standard) }) }}</p>
          <ul v-if="problems.length" class="footnote pe-problems">
            <li v-for="(item, index) in problems" :key="index">{{ problemText(item.path, item.code) }}</li>
          </ul>
        </div>
        <div v-if="dirty || standard" class="pe-actions" data-profile-actions>
          <div v-if="blocked" class="pe-status" data-profile-blocked>
            <p v-if="blocked === 'read_mode'" class="footnote" role="status" data-read-mode-blocked>{{ t('profiles.read_mode') }}</p>
            <p v-else-if="blocked === 'name'" class="field-error" role="alert">{{ nameLabel }}</p>
            <p v-else class="field-error" role="status">{{ t('profiles.invalid') }}</p>
          </div>
          <div class="savebar-actions pe-buttons">
            <button type="button" class="btn primary" data-save :disabled="!canSave" @click="editor.save()">{{ saving ? t('profiles.saving') : t('profiles.save') }}</button>
            <button type="button" class="btn ghost" data-discard :disabled="!dirty || saving" @click="editor.discard()">{{ t('profiles.cancel') }}</button>
          </div>
        </div>

        <!-- file names, copies and the values EOS resolved: for people who want to see behind it -->
        <details class="pe-fold pe-advanced" data-advanced>
          <summary>{{ t('profiles.advanced') }}</summary>
          <div v-if="effective.length" class="kpis pe-effective" :aria-label="t('profiles.effective_title')">
            <div v-for="[key, value] in effective" :key="key"><small>{{ t(`profiles.effective_${key}`) }}</small><strong>{{ value }}</strong></div>
          </div>
          <p v-if="effective.length" class="footnote">{{ t('profiles.effective_note') }}</p>
          <p v-if="!heat" class="footnote">{{ t('profiles.profile_name') }}: <b data-profile-name>{{ answer.profile }}</b></p>
          <p v-else-if="row.preset" class="footnote">{{ t('profiles.preset_name') }}: <b data-profile-name>{{ row.preset }}</b></p>
          <p v-else-if="row.profile_id" class="footnote">{{ t('profiles.profile_name') }}: <b data-profile-name>{{ row.profile_id }}</b></p>
          <p v-if="badge" class="footnote"><span class="tag" :class="{ accent: badge !== 'standard' && badge !== 'preset' }" data-badge>{{ t(`profiles.badge_${badge}`) }}</span></p>
          <div v-if="docDirty && !heat && !standard && !placing" class="pe-name">
            <label>{{ copyNeeded ? t('profiles.name_copy') : t('profiles.name_place') }}
              <input v-model="name" name="profile_name" type="text" maxlength="100" autocomplete="off" :class="{ bad: nameProblem }" :placeholder="copyNeeded ? '' : answer.profile ?? ''">
            </label>
            <p class="footnote">{{ copyNeeded ? t('profiles.copy_explain', { profile: answer.profile ?? '', device: deviceTitle(row) }) : t('profiles.place_explain', { profile: answer.profile ?? '' }) }}</p>
            <label v-if="nameProblem === 'name_exists'" class="switch"><b>{{ t('profiles.overwrite') }}</b><input v-model="overwrite" name="overwrite" type="checkbox" class="toggle"></label>
            <p v-if="nameLabel" class="field-error" role="alert">{{ nameLabel }}</p>
          </div>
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
        </details>
      </article>
    </template>
  </section>
</template>
