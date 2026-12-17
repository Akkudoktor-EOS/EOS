<script setup lang="ts">
import { computed, ref } from 'vue'
import { useCarStore } from '@/stores/car'

/**
 * Which vehicle is at this wallbox. The backend detects it (vehicle_assignment.py); the user can
 * choose another vehicle or a guest vehicle until the wallbox is unplugged.
 */
const { host, vehicle } = useCarStore()
const assignment = computed(() => vehicle.value?.assignment ?? null)
const status = ref('')
const saving = ref(false)

/** The selected entry: 'auto' unless the user chose a vehicle or a guest. */
const selected = computed(() => {
  const value = assignment.value
  if (!value?.manual) return 'auto'
  return value.vehicle ?? 'auto'
})
const automatic = computed(() => {
  const value = assignment.value
  if (!value || value.manual) return host.t('car.assignment_auto_plain')
  const name = value.vehicle === 'guest' ? host.t('car.assignment_guest') : value.name
  return name ? host.t('car.assignment_auto', { name }) : host.t('car.assignment_auto_none')
})
const source = computed(() => {
  const value = assignment.value
  if (!value) return ''
  return host.lookup(`car.assignment_source_${value.source}`) ?? ''
})
const pending = computed(() => (assignment.value?.pending
  ? host.t('car.assignment_pending', { minutes: host.decimal(assignment.value.window_s / 60, 0) })
  : ''))
const socNote = computed(() => {
  const value = assignment.value?.soc_source
  return value === 'none' ? host.t('car.no_soc') : value === 'wallbox' ? host.t('car.soc_wallbox') : ''
})

async function choose(event: Event) {
  const choice = (event.target as HTMLSelectElement).value
  const values: Record<string, unknown> = { assigned_vehicle: choice }
  if (vehicle.value?.id) values.vehicle_id = vehicle.value.id
  saving.value = true
  status.value = host.t('car.saving')
  try {
    await host.request('settings', values)
    status.value = host.t('settings.saved')
  } catch (error) {
    status.value = error instanceof Error ? error.message : String(error)
  } finally {
    saving.value = false
  }
  await host.refresh()
}
</script>

<template>
  <section v-if="assignment" id="vehicle-assignment" class="plan-panel">
    <div class="panel-heading">
      <h2>{{ host.t('car.assignment') }}</h2>
      <output class="tag" role="status">{{ status }}</output>
    </div>
    <label>{{ host.t('car.assignment_choice') }}
      <select name="assigned_vehicle" :value="selected" :disabled="saving" @change="choose">
        <option value="auto">{{ automatic }}</option>
        <option v-for="item in assignment.choices" :key="item.id" :value="item.id">{{ item.name }}</option>
        <option value="guest">{{ host.t('car.assignment_guest') }}</option>
      </select>
    </label>
    <p class="footnote assignment-source">{{ [source, pending].filter(Boolean).join(' ') }}</p>
    <p v-if="socNote" class="footnote assignment-soc">{{ socNote }}</p>
  </section>
</template>
