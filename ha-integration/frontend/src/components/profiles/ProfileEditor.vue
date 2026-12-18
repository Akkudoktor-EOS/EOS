<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import CurveEditor from '@/components/profiles/CurveEditor.vue'
import GridEditor from '@/components/profiles/GridEditor.vue'
import { useProfileEditor } from '@/composables/useProfileEditor'
import { useSettingsStore } from '@/stores/settings'
import type { DeviceRef, DeviceType, OverrideKey } from '@/types/profiles'
import {
  activeOverride, COP_GRID, curveDefs, emptyCurve, gridDefs, HEAT_PUMP_TYPES, limitScales, readCurve, readGrid, xScales,
  type CurveDef, type GridDef, type Scale,
} from '@/utils/profileDocs'
import type { Curve } from '@/utils/profileCurves'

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
  status, devices, selected, row, answer, draft, heatGrid, dirty, issues, clearing, entry, sharedWith, copyNeeded, name, overwrite,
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

const active = (def: CurveDef) => {
  const found = activeOverride(row.value, def)
  return found && !clearing.value.includes(found.key) ? found : null
}
const constantOf = (def: CurveDef): number | null => {
  const found = active(def)
  return found && typeof found.value === 'number' ? found.value : null
}
const deviceCurveOf = (def: CurveDef): Curve | null => {
  const found = active(def)
  return found && Array.isArray(found.value) ? found.value.map(([x, y]) => ({ x, y })) : null
}
const percent = (fraction: number) => `${decimal(fraction * 100, 1)} %`

const overrides = computed(() => (Object.entries(row.value?.overrides ?? {}) as [OverrideKey, number | readonly (readonly [number, number])[]][]))
const overrideText = (key: OverrideKey, value: number | readonly unknown[]) => {
  if (key === 'ac_to_dc_efficiency' && value === 0) return t('profiles.override_ac_off')
  return t(`profiles.override_${key}`, { value: typeof value === 'number' ? percent(value) : String(value.length) })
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
const sharedText = computed(() => sharedWith.value.map(deviceTitle).join(', '))

const nameLabel = computed(() => (nameProblem.value ? t(`profiles.${nameProblem.value}`) : ''))
const blocked = computed(() => (dirty.value && !writable.value ? 'read_mode' : dirty.value && issues.value && issues.value.count > 0 ? 'invalid' : null))
// The result of a save appears under the device head, not in the bar (which is gone once nothing is unsaved): bring it into view.
const statusBlock = ref<HTMLElement | null>(null)
const messageText = computed(() => {
  const current = message.value
  if (!current) return ''
  return host.lookup(`profiles.${current.key}`) ? t(`profiles.${current.key}`, current.values ?? {}) : t('profiles.reason_failed')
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
        </div>
        <p v-if="sharedWith.length" class="footnote pe-shared" data-shared>{{ t('profiles.shared', { devices: sharedText }) }}</p>
        <p v-if="type === 'electric_vehicle'" class="footnote" data-ev-note>{{ vehicleStandard ? t('profiles.ev_note', { name: vehicleStandard }) : t('profiles.ev_note_old', { name: 'generic-ev' }) }}</p>
        <p v-if="referenceKwh !== null" class="footnote" data-reference-capacity>{{ t('profiles.reference_capacity', { kwh: referenceKwh }) }}</p>

        <div v-if="effective.length" class="kpis pe-effective" :aria-label="t('profiles.effective_title')">
          <div v-for="[key, value] in effective" :key="key"><small>{{ t(`profiles.effective_${key}`) }}</small><strong>{{ value }}</strong></div>
        </div>
        <p v-if="effective.length" class="footnote">{{ t('profiles.effective_note') }}</p>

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
                :device-curve-label="t('profiles.legend_device_curve')"
                :problems="issues?.curves[item.def.key]"
                @change="editor.setCurve(item.def, $event)"
              />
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

        <div v-if="(dirty && !heat && !standard) || standard || problems.length" class="pe-save-info" data-save-info>
          <div v-if="dirty && !heat && !standard" class="pe-name">
            <label>{{ copyNeeded ? t('profiles.name_copy') : t('profiles.name_place') }}
              <input v-model="name" name="profile_name" type="text" maxlength="100" autocomplete="off" :class="{ bad: nameProblem }" :placeholder="copyNeeded ? '' : answer.profile ?? ''">
            </label>
            <p class="footnote">{{ copyNeeded ? t('profiles.copy_explain', { profile: answer.profile ?? '', device: deviceTitle(row) }) : t('profiles.place_explain', { profile: answer.profile ?? '' }) }}</p>
            <label v-if="nameProblem === 'name_exists'" class="switch"><b>{{ t('profiles.overwrite') }}</b><input v-model="overwrite" name="overwrite" type="checkbox" class="toggle"></label>
            <p v-if="nameLabel" class="field-error" role="alert">{{ nameLabel }}</p>
          </div>
          <p v-if="standard" class="footnote" data-standard-note>{{ t('profiles.assign_standard', { name: standard }) }}</p>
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
