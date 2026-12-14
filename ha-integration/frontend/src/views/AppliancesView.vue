<script setup lang="ts">
import { computed, nextTick, reactive, ref } from 'vue'
import DeviceIcon from '@/components/overview/DeviceIcon.vue'
import { useHost } from '@/composables/useHost'
import type { Appliance, DeviceSnapshot } from '@/types/device'
import { RequestError } from '@/utils/bridge'
import { createFormat, isNumber } from '@/utils/format'

/**
 * Household appliances: create them, assign the Home Assistant entity that starts them and let EOS
 * plan their runs. The backend validates everything, decides about starts and describes the state.
 */
const props = defineProps<{ snapshot: DeviceSnapshot; toast: (message: string) => void }>()
const host = useHost()
const { t } = host
const format = createFormat(host, () => props.snapshot.zone)

const KINDS = ['dishwasher', 'washer', 'dryer', 'water_heater', 'pump', 'other'] as const
interface Choice { readonly entity: string; readonly name: string }
interface Answer { readonly appliances: readonly Appliance[]; readonly choices: { readonly control: readonly Choice[]; readonly power: readonly Choice[] } }
type Operation = 'save' | 'remove' | 'schedule' | 'cancel' | 'start' | 'finish'

const appliances = computed(() => props.snapshot.appliances ?? [])
const unreadable = computed(() => props.snapshot.appliances_status === 'unreadable')
const busy = ref(false)
const choices = ref<Answer['choices'] | null>(null)

// Requests ------------------------------------------------------------------------------------
const errors = reactive<Record<string, string>>({})
const message = ref('')
function explain(error: unknown) {
  const failure = error instanceof RequestError ? error : null
  const text = (failure?.reason && host.lookup(`appliances.error_${failure.reason}`)) || (error instanceof Error ? error.message : String(error))
  for (const field of failure?.fields ?? []) errors[field] = text
  return text
}
async function send(operation: Operation, value: unknown): Promise<boolean> {
  busy.value = true
  message.value = ''
  for (const field of Object.keys(errors)) delete errors[field]
  try {
    await host.request<Answer>('appliances', { [operation]: value })
    await host.refresh()
    return true
  } catch (error) {
    message.value = explain(error)
    if (!draft.value) props.toast(message.value)
    return false
  } finally {
    busy.value = false
  }
}
async function remove(item: Appliance) {
  if (globalThis.confirm(t('appliances.remove_confirm', { name: item.name }))) await send('remove', item.id)
}

// Form ----------------------------------------------------------------------------------------
interface Draft { id: string | null; name: string; kind: string; entity: string; power_entity: string; kwh: number | ''; hours: number | ''; window_start: string; window_end: string; repeat: string; auto: boolean }
const draft = ref<Draft | null>(null)
const form = ref<HTMLElement | null>(null)

async function edit(item?: Appliance) {
  for (const field of Object.keys(errors)) delete errors[field]
  message.value = ''
  draft.value = item
    ? { id: item.id, name: item.name, kind: item.kind, entity: item.entity, power_entity: item.power_entity, kwh: item.energy_wh / 1000, hours: item.duration_min / 60, window_start: item.window_start, window_end: item.window_end, repeat: item.repeat, auto: item.auto }
    : { id: null, name: '', kind: 'dishwasher', entity: '', power_entity: '', kwh: 1, hours: 3, window_start: '00:00', window_end: '00:00', repeat: 'request', auto: false }
  await nextTick()
  form.value?.scrollIntoView?.({ block: 'nearest' })
  form.value?.querySelector<HTMLInputElement>('[name="name"]')?.focus()
  try {
    choices.value = (await host.request<Answer>('appliances', {})).choices
  } catch (error) {
    // The entity id can still be typed; the backend checks it.
    message.value = explain(error)
  }
}
const entityName = (entity: string, kind: 'control' | 'power') => choices.value?.[kind].find(item => item.entity === entity)?.name ?? ''
const wholeDay = computed(() => draft.value !== null && draft.value.window_start === draft.value.window_end)

async function save() {
  const value = draft.value
  if (!value) return
  const saved = await send('save', {
    ...(value.id ? { id: value.id } : {}),
    name: value.name, kind: value.kind, entity: value.entity.trim(), power_entity: value.power_entity.trim(),
    // An empty or unreadable number is sent as 0, which the backend refuses with its field.
    energy_wh: isNumber(value.kwh) ? Math.round(value.kwh * 1000) : 0,
    duration_min: isNumber(value.hours) ? Math.round(value.hours * 60) : 0,
    window_start: value.window_start, window_end: value.window_end, repeat: value.repeat,
    auto: value.auto && value.entity.trim() !== '',
  })
  if (saved) {
    draft.value = null
    props.toast(t('appliances.saved'))
  } else {
    await nextTick()
    form.value?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus()
  }
}

// State ---------------------------------------------------------------------------------------
const stateText = (item: Appliance) => t(`appliances.state_${item.state}`, {
  start: format.whenDated(item.start), end: format.whenDated(item.end),
  earliest: format.whenDated(item.earliest), deadline: format.whenDated(item.deadline),
})
const summary = (item: Appliance) => [
  `${host.decimal(item.energy_wh / 1000, 2)} kWh`,
  t('appliances.hours', { hours: host.decimal(item.duration_min / 60, 2) }),
  item.window_start === item.window_end ? t('appliances.any_time') : `${item.window_start}–${item.window_end}`,
  t(`appliances.repeat_${item.repeat}`),
].join(' · ')
const controlText = (item: Appliance) => (item.entity ? t(item.auto ? 'appliances.auto_on' : 'appliances.auto_off', { entity: item.entity }) : t('appliances.no_entity'))
const running = (item: Appliance) => item.state === 'starting' || item.state === 'running' || item.state === 'stopping'
// A start button cannot stop the appliance; its run can only be reported as finished.
const switched = (item: Appliance) => /^(switch|input_boolean)\./.test(item.entity)
const open = (item: Appliance) => item.state !== 'off' && item.state !== 'missed'
</script>

<template>
  <div class="page-top">
    <div><p class="eyebrow">{{ t('appliances.eyebrow') }}</p><h1>{{ t('nav.appliances') }}</h1></div>
    <button v-if="!draft && !unreadable" type="button" class="btn primary" data-appliance-action="add" @click="edit()">+ {{ t('appliances.add') }}</button>
  </div>
  <p class="footnote">{{ t('appliances.intro') }}</p>
  <p v-if="snapshot.appliances_status" class="appliance-alert" role="status">{{ t(`appliances.status_${snapshot.appliances_status}`) }}</p>

  <form v-if="draft" id="appliance-form" ref="form" class="appliance-form" novalidate @submit.prevent="save">
    <h2>{{ draft.id ? t('appliances.edit_title') : t('appliances.add') }}</h2>
    <div class="fields">
      <label>{{ t('appliances.name') }}<input v-model="draft.name" name="name" type="text" maxlength="40" required :aria-invalid="Boolean(errors.name)"><small v-if="errors.name" class="field-error">{{ errors.name }}</small></label>
      <label>{{ t('appliances.kind') }}
        <select v-model="draft.kind" name="kind"><option v-for="kind in KINDS" :key="kind" :value="kind">{{ t(`appliances.kind_${kind}`) }}</option></select>
      </label>
      <label>{{ t('appliances.energy') }}<input v-model="draft.kwh" name="energy_wh" type="number" min="0.001" max="50" step="any" required :aria-invalid="Boolean(errors.energy_wh)"><small v-if="errors.energy_wh" class="field-error">{{ errors.energy_wh }}</small></label>
      <label>{{ t('appliances.duration') }}<input v-model="draft.hours" name="duration_min" type="number" min="0.25" max="23" step="0.25" required :aria-invalid="Boolean(errors.duration_min)"><small v-if="errors.duration_min" class="field-error">{{ errors.duration_min }}</small></label>
      <label>{{ t('appliances.window_start') }}<input v-model="draft.window_start" name="window_start" type="time" required :aria-invalid="Boolean(errors.window_start)"><small v-if="errors.window_start" class="field-error">{{ errors.window_start }}</small></label>
      <label>{{ t('appliances.window_end') }}<input v-model="draft.window_end" name="window_end" type="time" required :aria-invalid="Boolean(errors.window_end)"><small v-if="errors.window_end" class="field-error">{{ errors.window_end }}</small><small v-else-if="wholeDay">{{ t('appliances.any_time') }}</small></label>
      <label>{{ t('appliances.repeat') }}
        <select v-model="draft.repeat" name="repeat"><option value="request">{{ t('appliances.repeat_request') }}</option><option value="daily">{{ t('appliances.repeat_daily') }}</option></select>
      </label>
    </div>
    <h3>{{ t('appliances.assignment') }}</h3>
    <div class="fields">
      <label>{{ t('appliances.entity') }}
        <input v-model="draft.entity" name="entity" type="text" list="appliance-control" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="switch.…" :aria-invalid="Boolean(errors.entity)">
        <small v-if="errors.entity" class="field-error">{{ errors.entity }}</small><small v-else>{{ entityName(draft.entity, 'control') || t('appliances.entity_info') }}</small>
      </label>
      <label>{{ t('appliances.power_entity') }}
        <input v-model="draft.power_entity" name="power_entity" type="text" list="appliance-power" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="sensor.…" :aria-invalid="Boolean(errors.power_entity)">
        <small v-if="errors.power_entity" class="field-error">{{ errors.power_entity }}</small><small v-else>{{ entityName(draft.power_entity, 'power') || t('appliances.power_info') }}</small>
      </label>
    </div>
    <datalist id="appliance-control"><option v-for="item in choices?.control" :key="item.entity" :value="item.entity">{{ item.name }}</option></datalist>
    <datalist id="appliance-power"><option v-for="item in choices?.power" :key="item.entity" :value="item.entity">{{ item.name }}</option></datalist>
    <label class="check"><input v-model="draft.auto" name="auto" type="checkbox" :disabled="!draft.entity.trim()">{{ t('appliances.auto') }}</label>
    <p class="footnote">{{ t('appliances.auto_info') }}</p>
    <p v-if="message" class="field-error" role="alert">{{ message }}</p>
    <div class="status-actions">
      <button type="submit" class="btn primary" :disabled="busy">{{ t('settings.save') }}</button>
      <button type="button" class="btn ghost" data-appliance-action="close" :disabled="busy" @click="draft = null">{{ t('control.cancel') }}</button>
    </div>
  </form>

  <p v-if="!appliances.length && !draft && !unreadable" class="appliance-empty">{{ t('appliances.empty') }}</p>
  <div class="appliance-list">
    <article v-for="item in appliances" :key="item.id" class="appliance-card" :data-appliance="item.id" :data-state="item.state">
      <DeviceIcon :kind="item.kind" />
      <div class="appliance-text">
        <h2>{{ item.name }}</h2>
        <p class="appliance-state" role="status">{{ stateText(item) }}</p>
        <p v-if="item.error" class="field-error">{{ t('appliances.command_failed') }}</p>
        <small>{{ summary(item) }}</small>
        <small>{{ controlText(item) }}</small>
      </div>
      <div class="appliance-actions">
        <button v-if="!open(item)" type="button" class="btn primary" data-appliance-action="schedule" :disabled="busy" @click="send('schedule', item.id)">{{ t('appliances.schedule') }}</button>
        <button v-if="!running(item)" type="button" class="btn" :class="{ primary: item.state === 'due' }" data-appliance-action="start" :disabled="busy" @click="send('start', item.id)">{{ t(item.entity ? 'appliances.start' : 'appliances.report_start') }}</button>
        <button v-if="running(item)" type="button" class="btn" data-appliance-action="finish" :disabled="busy" @click="send('finish', item.id)">{{ t(switched(item) ? 'appliances.finish' : 'appliances.report_finish') }}</button>
        <template v-else>
          <button v-if="open(item)" type="button" class="btn ghost" data-appliance-action="cancel" :disabled="busy" @click="send('cancel', item.id)">{{ t('appliances.cancel') }}</button>
          <button type="button" class="btn ghost" data-appliance-action="edit" :disabled="busy" @click="edit(item)">{{ t('appliances.edit') }}</button>
        </template>
        <button v-if="item.state !== 'starting' && item.state !== 'running'" type="button" class="btn ghost" data-appliance-action="remove" :disabled="busy" @click="remove(item)">{{ t('appliances.remove') }}</button>
      </div>
    </article>
  </div>
</template>
