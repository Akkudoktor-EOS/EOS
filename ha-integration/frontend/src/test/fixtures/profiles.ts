/**
 * Synthetic characteristic maps for the editor tests, and a small stand-in for the `profiles` backend action.
 * The numbers are invented; they only have the shape of the EOS 0.4.1 profile documents.
 */
import type { DeviceRow, Doc, DocumentAnswer, Overview, ProfileEntry, SaveAnswer } from '@/types/profiles'

export const BATTERY_STANDARD: Doc = {
  schema_version: '1.0',
  battery_model: 'Test battery',
  chemistry: 'LFP',
  nominal_voltage_v: null,
  units: { temperature: 'degC', soc: 'percent', limit: 'C-rate' },
  interpolation: 'bilinear',
  axes: { temperature_degC: [0, 25, 45], soc_percent: [0, 50, 100] },
  charge_limit_crate: { description: 'charge', values: [[0.2, 0.2, 0.1], [1, 1, 0.5], [0.5, 0.5, 0.3]] },
  discharge_limit_crate: { description: 'discharge', values: [[0.3, 0.3, 0.3], [0.5, 0.5, 0.5], [0.3, 0.3, 0.3]] },
  charge_efficiency: { description: 'charge curve', c_rate: [0.1, 0.5, 1], efficiency: [0.98, 0.96, 0.94], interpolation: 'linear', out_of_range_behavior: 'clamp_to_nearest' },
  discharge_efficiency: { description: 'discharge curve', c_rate: [0.1, 0.5], efficiency: [0.97, 0.95], interpolation: 'linear', out_of_range_behavior: 'clamp_to_nearest' },
  hard_cutoffs: { charge_allowed_below_degC: 0, charge_allowed_above_degC: 60 },
}

/** The shape of the packaged vehicle profile of newer EOS versions (AC chain with on-board charger, fixed reference capacity). */
export const VEHICLE_STANDARD: Doc = {
  schema_version: '1.0',
  battery_model: 'Test AC vehicle including on-board charger',
  chemistry: null,
  nominal_voltage_v: null,
  technical_min_soc_percent: 0,
  technical_max_soc_percent: 100,
  efficiency_reference_capacity_wh: 50000,
  units: { temperature: 'degC', soc: 'percent', limit: 'C-rate' },
  interpolation: 'bilinear',
  out_of_range_behavior: 'clamp_to_nearest',
  axes: { temperature_degC: [-50, 100], soc_percent: [0, 100] },
  charge_limit_crate: { description: 'AC charging up to 1 C', values: [[1, 1], [1, 1]] },
  discharge_limit_crate: { description: 'Unidirectional charging only.', values: [[0, 0], [0, 0]] },
  charge_efficiency: { description: 'AC input to stored energy', c_rate: [0.028, 0.046, 0.082, 0.22], efficiency: [0.8, 0.858, 0.906, 0.931], interpolation: 'linear', out_of_range_behavior: 'clamp_to_nearest' },
  discharge_efficiency: { description: 'Unused', c_rate: [0, 1], efficiency: [1, 1] },
  hard_cutoffs: { charge_allowed_below_degC: -50, charge_allowed_above_degC: 100, discharge_allowed_below_degC: -50, discharge_allowed_above_degC: 100 },
}

export const INVERTER_STANDARD: Doc = {
  schema_version: '1.0',
  inverter_model: 'Test inverter',
  standby_power_w: 13,
  nominal_power_w: null,
  ac_charge_limits_total_charge: false,
  dc_to_ac_efficiency: { description: 'dc to ac', load_fraction: [0.1, 0.5, 1], efficiency: [0.92, 0.97, 0.96] },
  ac_to_dc_efficiency: { description: 'ac to dc', load_fraction: [0.1, 0.5, 1], efficiency: [0.9, 0.96, 0.95] },
  power_derating: { description: 'derating', temperature_degC: [-25, 45, 60], power_fraction: [1, 1, 0.5] },
}

export const HEAT_PUMP_PROFILE: Doc = {
  profile_id: 'test-air-water',
  heat_pump_type: 'air_to_water',
  cop_points: [
    { outdoor_temperature_c: -7, delivery_temperature_c: 35, cop: 2.6 },
    { outdoor_temperature_c: -7, delivery_temperature_c: 45, cop: 2.2 },
    { outdoor_temperature_c: 7, delivery_temperature_c: 35, cop: 4.1 },
    { outdoor_temperature_c: 7, delivery_temperature_c: 45, cop: 3.3 },
  ],
  thermal_max_points: [{ outdoor_temperature_c: 7, delivery_temperature_c: 35, thermal_power_w: 6000 }],
  provenance: { source: 'user', quality: 'user_supplied' },
}

const battery = (id: string, profile: string, overrides: DeviceRow['overrides'] = {}, type: 'battery' | 'electric_vehicle' = 'battery'): DeviceRow => ({
  type, id, profile, overrides,
  effective: { nominal_capacity_wh: 10000, max_charge_power_w: 5000, max_discharge_power_w: 5000, charging_efficiency: 0.96, discharging_efficiency: 0.95 },
})
const inverter = (id: string, profile: string, overrides: DeviceRow['overrides'] = {}): DeviceRow => ({
  type: 'inverter', id, profile, overrides, battery_id: null,
  effective: { nominal_power_w: 8000, max_power_w: 8000, max_ac_charge_power_w: 4000, dc_to_ac_efficiency: 0.96, ac_to_dc_efficiency: 0.95 },
})
const heatPump = (id: string, preset: string | null): DeviceRow => ({
  type: 'heat_pump', id, source: preset ? 'preset' : 'custom', preset, profile_id: preset ? null : 'test-air-water',
  heat_pump_type: preset ? null : 'air_to_water', operating_points: false, enabled: false,
})

export const rows = { battery, inverter, heatPump }

export interface FakeState {
  writable: boolean
  devices: DeviceRow[]
  /** Packaged and user profiles by kind and name. */
  documents: Record<'battery' | 'inverter', Record<string, { source: 'user' | 'package'; doc: Doc }>>
  presets: string[]
  heatPumps: Record<string, Doc | null>
  /** The next save answers this instead of working. */
  refuse?: SaveAnswer | undefined
  /** The packaged vehicle profile of this EOS; null for an EOS that ships none (0.4.1). */
  vehicleStandard?: string | null
}

export function freshState(): FakeState {
  return {
    writable: true,
    devices: [battery('bat_a', 'generic-lfp'), battery('bat_b', 'generic-lfp'), inverter('inv_a', 'generic-hybrid')],
    documents: {
      battery: { 'generic-lfp': { source: 'package', doc: BATTERY_STANDARD } },
      inverter: { 'generic-hybrid': { source: 'package', doc: INVERTER_STANDARD } },
    },
    presets: ['aira_6', 'stiebel_07_2'],
    heatPumps: {},
  }
}

const kindOf = (type: string): 'battery' | 'inverter' | null => (type === 'inverter' ? 'inverter' : type === 'heat_pump' ? null : 'battery')
const DEFAULT = { battery: 'generic-lfp', inverter: 'generic-hybrid' } as const
/** The packaged profile EOS gives a device of this type: a vehicle gets the vehicle standard where EOS ships one. */
const standardOf = (state: FakeState, device: DeviceRow): string => {
  const kind = kindOf(device.type)!
  return device.type === 'electric_vehicle' && state.vehicleStandard ? state.vehicleStandard : DEFAULT[kind]
}
const hash = (value: unknown) => JSON.stringify(value ?? null).length.toString(16) + JSON.stringify(value ?? null).slice(0, 24)

/** The backend of the `profiles` action in memory: it keeps what was saved, so reloading shows it. */
export function profileBackend(state: FakeState) {
  const calls: Record<string, unknown>[] = []
  const entries = (kind: 'battery' | 'inverter'): ProfileEntry[] => Object.entries(state.documents[kind]).sort().map(([name, item]) => ({
    name, source: item.source, packaged: item.source === 'package',
    users: state.devices.filter(device => kindOf(device.type) === kind && device.profile === name).map(device => ({ type: device.type, id: device.id })),
  }))
  const find = (values: Record<string, unknown>) => state.devices.find(device => device.type === values['device_type'] && device.id === values['device_id'])

  const request = async (action: string, sent: Record<string, unknown> = {}): Promise<unknown> => {
    if (action !== 'profiles') return {}
    // The panel lives in an iframe and talks to Home Assistant through postMessage: a reactive proxy cannot be sent.
    const values = structuredClone(sent)
    calls.push(values)
    const op = values['op']
    if (op === 'overview') {
      return {
        status: 'available', devices: state.devices, profiles: { battery: entries('battery'), inverter: entries('inverter') },
        heat_pump_presets: state.presets, vehicle_standard: state.vehicleStandard ?? null, writable: state.writable, write_block: state.writable ? null : 'read_mode',
      } satisfies Overview
    }
    const device = find(values)
    if (!device) return { status: 'rejected', reason: 'device_missing' }
    if (op === 'document') {
      if (device.type === 'heat_pump') {
        const profile = state.heatPumps[device.id] ?? null
        return { status: 'available', device, profile: null, entry: null, document: profile, preset: device.preset ?? null, revision: hash(profile ?? device.preset), reference: null } satisfies DocumentAnswer
      }
      const kind = kindOf(device.type)!
      const own = state.documents[kind][device.profile!]!
      const packaged = state.documents[kind][device.profile!]?.source === 'package' ? device.profile! : standardOf(state, device)
      return {
        status: 'available', device, profile: device.profile, entry: entries(kind).find(entry => entry.name === device.profile),
        document: own.doc, revision: hash(own.doc), reference: { name: packaged, document: state.documents[kind][packaged]!.doc },
      }
    }
    // save
    if (state.refuse) {
      const answer = state.refuse
      state.refuse = undefined
      return answer
    }
    if (!state.writable) return { status: 'rejected', reason: 'read_mode' }
    if (device.type === 'heat_pump') {
      state.heatPumps[device.id] = (values['document'] as Doc | null) ?? null
      const index = state.devices.indexOf(device)
      state.devices[index] = values['preset'] ? heatPump(device.id, String(values['preset'])) : heatPump(device.id, null)
      return { status: 'saved', profile: null, created: false } satisfies SaveAnswer
    }
    const kind = kindOf(device.type)!
    let target = device.profile!
    let created = false
    if (typeof values['profile'] === 'string') {
      target = values['profile']
    } else {
      const entry = entries(kind).find(item => item.name === device.profile)!
      const shared = entry.users.some(user => user.id !== device.id || user.type !== device.type)
      const name = typeof values['name'] === 'string' ? values['name'] : null
      if (entry.source === 'package' || shared || (name && name !== device.profile)) {
        if (!name) return { status: 'rejected', reason: 'name_missing' }
        created = !state.documents[kind][name]
        target = name
      }
      state.documents[kind][target] = { source: 'user', doc: values['document'] as Doc }
    }
    const index = state.devices.indexOf(device)
    const cleared = new Set(values['clear'] as string[] | undefined)
    state.devices[index] = { ...device, profile: target, overrides: Object.fromEntries(Object.entries(device.overrides ?? {}).filter(([key]) => !cleared.has(key))) }
    return { status: 'saved', profile: target, created } satisfies SaveAnswer
  }
  return { request, calls }
}
