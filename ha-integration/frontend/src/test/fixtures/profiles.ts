/**
 * Characteristic maps for the editor tests, and a small stand-in for the `profiles` backend action.
 * The synthetic documents have invented numbers in the shape of the EOS 0.4.1 profile documents; the packaged
 * profiles of EOS main (`packaged`) are unchanged copies of its public files; the curve fit and the physical checks come from the real Python backend.
 */
import { createRequire } from 'node:module'
import { backend as python } from '@/test/backend'
import type { CheckAnswer, CurveView, CurveViews, DeviceRow, Doc, DocumentAnswer, OperatingView, Overview, ProfileEntry, Reference, SaveAnswer } from '@/types/profiles'

const require = createRequire(import.meta.url)

/** A profile document as EOS main ships it (tests/fixtures/eos_profiles, byte-identical copies). */
export const packaged = (kind: 'battery' | 'inverter', name: string): Doc =>
  structuredClone(require(`../../../../tests/fixtures/eos_profiles/${kind}/${name}.json`) as Doc)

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

const operatingPoint = (outdoor: number, delivery: number, heat: number, electric: number) =>
  ({ outdoor_temperature_c: outdoor, delivery_temperature_c: delivery, thermal_power_w: heat, electric_power_w: electric })

/** A heat pump map with paired operating points (invented numbers): three outdoor temperatures at one delivery temperature, and one point without electric power. */
export const HEAT_PUMP_OPERATING: Doc = {
  profile_id: 'test-operating',
  heat_pump_type: 'air_to_water',
  cop_points: [],
  thermal_max_points: [{ outdoor_temperature_c: 7, delivery_temperature_c: 35, thermal_power_w: 7000 }],
  operating_points: [
    operatingPoint(-15, 35, 2000, 1000), operatingPoint(-15, 35, 4000, 2000), operatingPoint(-15, 35, 5000, 2800),
    operatingPoint(-7, 35, 2500, 1000), operatingPoint(-7, 35, 4500, 1800), operatingPoint(-7, 35, 6000, 2400),
    operatingPoint(7, 35, 3000, 800), operatingPoint(7, 35, 5000, 1100), operatingPoint(7, 35, 7000, 1500),
    operatingPoint(7, 35, 1000, 0),
  ],
  provenance: { source: 'user', quality: 'user_supplied' },
}

const battery = (id: string, profile: string, overrides: DeviceRow['overrides'] = {}, type: 'battery' | 'electric_vehicle' = 'battery',
  effective: Record<string, number | null> = {}): DeviceRow => ({
  type, id, profile, overrides,
  effective: { nominal_capacity_wh: 10000, max_charge_power_w: 5000, max_discharge_power_w: 5000, charging_efficiency: 0.96, discharging_efficiency: 0.95, ...effective },
})
const inverter = (id: string, profile: string, overrides: DeviceRow['overrides'] = {}): DeviceRow => ({
  type: 'inverter', id, profile, overrides, battery_id: null,
  adjustment: { nominal_power_w: 8000, max_power_w: null, max_ac_charge_power_w: null },
  effective: { nominal_power_w: 8000, max_power_w: 8000, max_ac_charge_power_w: 4000, dc_to_ac_efficiency: 0.96, ac_to_dc_efficiency: 0.95 },
})
const heatPump = (id: string, preset: string | null, operatingPoints = false): DeviceRow => ({
  type: 'heat_pump', id, source: preset ? 'preset' : 'custom', preset, profile_id: preset ? null : 'test-air-water',
  heat_pump_type: preset ? null : 'air_to_water', operating_points: operatingPoints, enabled: false,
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
  /** The packaged profile a user file of the same name hides, by kind and name; deleting the file brings it back. */
  behind?: Partial<Record<'battery' | 'inverter', Record<string, Doc>>>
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
    name, source: item.source, packaged: item.source === 'package' || name in (state.behind?.[kind] ?? {}),
    users: state.devices.filter(device => kindOf(device.type) === kind && device.profile === name).map(device => ({ type: device.type, id: device.id })),
  }))
  // The devices that use the same profile share its curves; the axis of a battery curve ends at the fastest of them.
  const peersOf = (device: DeviceRow) => state.devices.filter(other => kindOf(other.type) === kindOf(device.type) && other.profile === device.profile)
  const find = (values: Record<string, unknown>) => state.devices.find(device => device.type === values['device_type'] && device.id === values['device_id'])

  const handle = async (action: string, sent: Record<string, unknown> = {}): Promise<unknown> => {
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
    // The physical checks need no device: they only look at what the page sends.
    if (op === 'check') return python<CheckAnswer>('profileCheck', values)
    const device = find(values)
    if (!device) return { status: 'rejected', reason: 'device_missing' }
    if (op === 'document') {
      if (device.type === 'heat_pump') {
        const profile = state.heatPumps[device.id] ?? null
        // The chart series come from the real backend, like the curve fits.
        const operatingView = python<OperatingView | null>('operatingView', { document: profile })
        return {
          status: 'available', device, profile: null, entry: null, document: profile, preset: device.preset ?? null, revision: hash(profile ?? device.preset), reference: null,
          operating_view: operatingView,
        } satisfies DocumentAnswer
      }
      const kind = kindOf(device.type)!
      const wanted = typeof values['profile'] === 'string' ? values['profile'] : device.profile!
      const own = state.documents[kind][wanted]
      if (!own) return { status: 'rejected', reason: 'profile_unknown' }
      // The packaged profile of the same name, else the packaged default of the kind; a user file that hides a package one leaves none.
      const reference = [device.profile!, standardOf(state, device)].find(candidate => state.documents[kind][candidate]?.source === 'package')
      const referenceDoc = reference ? state.documents[kind][reference]!.doc : null
      const model = python<{ curves: CurveViews; reference: Pick<Reference, 'curves' | 'standard'> | null }>('profileCurves', {
        device_type: device.type, row: device, peers: peersOf(device), document: own.doc, reference: referenceDoc,
      })
      return {
        status: 'available', device, profile: wanted, entry: entries(kind).find(entry => entry.name === wanted),
        document: own.doc, revision: hash(own.doc), curves: model.curves,
        reference: reference && referenceDoc ? { name: reference, document: referenceDoc, ...model.reference } : null,
      }
    }
    if (op === 'curve') {
      const view = python<CurveView>('profileCurve', { request: values, row: device, peers: peersOf(device) })
      return { status: 'available', ...view }
    }
    if (op === 'delete') {
      if (!state.writable) return { status: 'rejected', reason: 'read_mode' }
      const kind = kindOf(device.type)!
      const name = values['profile'] as string
      const original = state.behind?.[kind]?.[name]
      if (values['confirm'] !== true || state.documents[kind][name]?.source !== 'user' || !original) return { status: 'rejected', reason: 'delete_refused' }
      state.documents[kind][name] = { source: 'package', doc: original }
      delete state.behind![kind]![name]
      const cleared = new Set(values['clear'] as string[] | undefined)
      const index = state.devices.indexOf(device)
      state.devices[index] = { ...device, overrides: Object.fromEntries(Object.entries(device.overrides ?? {}).filter(([key]) => !cleared.has(key))) }
      return { status: 'saved', profile: name, created: false } satisfies SaveAnswer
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
    // A curve the person drew applies as drawn: the known efficiency of the device for that direction goes, the document stays.
    const cleared = new Set(values['clear'] as string[] | undefined)
    const known: Record<string, number> = { ...(values['set'] as Record<string, number> | undefined) }
    const removed: string[] = []
    if (typeof values['profile'] !== 'string') {
      const base = state.documents[kind][device.profile!]?.doc ?? {}
      const document = values['document'] as Doc
      const directions = kind === 'inverter' ? ['dc_to_ac_efficiency', 'ac_to_dc_efficiency'] : ['charge_efficiency', 'discharge_efficiency']
      const drawn = directions.filter(key => JSON.stringify(document[key]) !== JSON.stringify(base[key]))
      for (const key of drawn) {
        if (key === 'ac_to_dc_efficiency' && (known[key] ?? device.overrides?.[key]) === 0) continue
        delete known[key]
        if (key in (device.overrides ?? {}) && !cleared.has(key)) {
          cleared.add(key)
          removed.push(key)
        }
      }
    }
    if (typeof values['profile'] === 'string') {
      target = values['profile']
    } else {
      const entry = entries(kind).find(item => item.name === device.profile)!
      const shared = entry.users.some(user => user.id !== device.id || user.type !== device.type)
      const name = typeof values['name'] === 'string' ? values['name'] : null
      // Under its own name a profile that others use (or a user file over a packaged one) changes for everybody: only when confirmed.
      if (entry.source === 'user' && name === device.profile && (shared || entry.packaged) && values['overwrite'] !== true) return { status: 'rejected', reason: 'shared_unconfirmed' }
      if (entry.source === 'package' && name === device.profile) return { status: 'rejected', reason: 'name_packaged' }
      if (entry.source === 'package' || shared || (name && name !== device.profile) || (entry.packaged && name === device.profile)) {
        if (!name) return { status: 'rejected', reason: 'name_missing' }
        created = !state.documents[kind][name]
        target = name
      }
      state.documents[kind][target] = { source: 'user', doc: values['document'] as Doc }
    }
    const index = state.devices.indexOf(device)
    const kept = Object.fromEntries(Object.entries(device.overrides ?? {}).filter(([key]) => !cleared.has(key)))
    state.devices[index] = { ...device, profile: target, overrides: { ...kept, ...known } }
    return { status: 'saved', profile: target, created, ...(removed.length ? { removed } : {}) } as SaveAnswer
  }
  // The answer crosses the iframe boundary as a copy: the panel never holds the objects this fake keeps.
  const request = async (action: string, sent: Record<string, unknown> = {}): Promise<unknown> => structuredClone(await handle(action, sent))
  return { request, calls }
}
