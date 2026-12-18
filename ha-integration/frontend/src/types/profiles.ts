/** What the backend (bridge/profiles.py) answers for the characteristic maps of the settings page. */

/** Devices with a map: batteries and vehicles share the battery profile; the heat pump keeps its map in its own configuration. */
export type DeviceType = 'battery' | 'electric_vehicle' | 'inverter' | 'heat_pump'
export const DEVICE_TYPES: readonly DeviceType[] = ['battery', 'electric_vehicle', 'inverter', 'heat_pump']

/** A profile document as EOS stores it. Unknown fields stay as they are; only the edited maps change. */
export type Doc = Readonly<Record<string, unknown>>

export interface DeviceRef {
  readonly type: DeviceType
  readonly id: string
}

/** Constant values of the device that replace a curve of its profile while they are set. */
export interface Overrides {
  readonly charge_efficiency?: number
  readonly discharge_efficiency?: number
  readonly ac_to_dc_efficiency?: number
  readonly dc_to_ac_efficiency?: number
  readonly dc_to_ac_efficiency_curve?: readonly (readonly [number, number])[]
}
export type OverrideKey = keyof Overrides

/** The efficiencies a device can know as one number (a fraction); the backend scales or replaces the profile curve with them. */
export const SINGLE_KEYS = ['charge_efficiency', 'discharge_efficiency', 'dc_to_ac_efficiency', 'ac_to_dc_efficiency'] as const
export type SingleKey = (typeof SINGLE_KEYS)[number]
export type SingleValues = Readonly<Partial<Record<SingleKey, number>>>

export interface DeviceRow extends DeviceRef {
  /** Name of the battery or inverter profile; absent for a heat pump. */
  readonly profile?: string
  readonly overrides?: Overrides
  /** What EOS resolved for the device from profile and adjustment; null where it has no value. */
  readonly effective?: Readonly<Record<string, number | null>>
  readonly battery_id?: string | null
  /** Installation limits of an inverter that the fit of a known efficiency depends on. */
  readonly adjustment?: Readonly<Record<string, number | null>>
  readonly source?: 'preset' | 'custom'
  readonly preset?: string | null
  readonly profile_id?: string | null
  readonly heat_pump_type?: string | null
  /** The map has paired operating points; EOS then ignores its COP points. */
  readonly operating_points?: boolean
  readonly enabled?: boolean
}

export interface UserRef extends DeviceRef {}

export type ProfileKind = 'battery' | 'inverter'

export interface ProfileEntry {
  readonly name: string
  readonly source: 'user' | 'package'
  /** A packaged profile of this name exists (a user profile may replace it). */
  readonly packaged: boolean
  readonly users: readonly UserRef[]
}

export const OVERVIEW_STATUSES = ['available', 'unsupported', 'unavailable'] as const
export type OverviewStatus = (typeof OVERVIEW_STATUSES)[number]

/** The answer of the overview; an unavailable EOS answers without devices. */
export interface Overview {
  readonly status: OverviewStatus
  readonly reason?: string
  readonly devices?: readonly DeviceRow[]
  /** Profiles of the EOS store by kind, each with the devices that use it. */
  readonly profiles?: Readonly<Partial<Record<ProfileKind, readonly ProfileEntry[]>>>
  readonly heat_pump_presets?: readonly string[]
  /** The packaged standard profile of electric vehicles, null for an EOS that does not ship one yet. */
  readonly vehicle_standard?: string | null
  /** Saving is possible. Only false when the backend binds saving to the control of devices (`WRITE_NEEDS_CONTROL`). */
  readonly writable?: boolean
  readonly write_block?: string | null
}

export interface Reference {
  readonly name: string
  readonly document: Doc
}

export interface DocumentAnswer {
  readonly status: 'available' | 'rejected' | 'unavailable'
  readonly reason?: string
  readonly device: DeviceRow
  /** The profile of the device; null for a heat pump. */
  readonly profile: string | null
  readonly entry: ProfileEntry | null
  /** The profile document, or the custom map of a heat pump (null with a catalog preset). */
  readonly document: Doc | null
  readonly preset?: string | null
  readonly revision: string
  /** The packaged profile to compare with; null if EOS has none to read. */
  readonly reference: Reference | null
}

/**
 * What a known efficiency of a device leads to, as the backend derived it with the rule of EOS:
 * `scaled` the profile curve with all its losses scaled so the value holds at the maximum power (`y` over `x`, the
 * breakpoints of the profile curve), `constant` one value for every power (`fallback`: the curve could not be
 * scaled), `off` AC charging switched off, `replaced` a curve of the device takes precedence, `unknown` the
 * reference power is not known.
 */
export interface Estimate {
  readonly mode: 'scaled' | 'constant' | 'off' | 'replaced' | 'unknown'
  readonly x?: readonly number[]
  readonly y?: readonly number[]
  /** The x value (C-rate or load fraction) the known efficiency refers to. */
  readonly reference?: number
  readonly value?: number
  readonly fallback?: boolean
}
export type Estimates = Readonly<Partial<Record<SingleKey, Estimate>>>

export interface EstimateAnswer {
  readonly status: 'available' | 'rejected' | 'unavailable'
  readonly reason?: string
  readonly estimates?: Estimates
}

export interface Problem {
  readonly path: string
  readonly code: string
}

export type SaveStatus = 'saved' | 'saved_unpersisted' | 'partial' | 'rejected' | 'failed'

export interface SaveAnswer {
  readonly status: SaveStatus
  readonly reason?: string
  readonly problems?: readonly Problem[]
  readonly profile?: string | null
  readonly created?: boolean
  /** The message EOS gave with a refusal, as plain text. */
  readonly detail?: string
  /** The known efficiencies of the device that went with this save because their curve was drawn. */
  readonly removed?: readonly SingleKey[]
}

export interface SaveRequest {
  readonly device_type: DeviceType
  readonly device_id: string
  readonly base: { readonly profile: string | null; readonly revision: string | null }
  readonly document?: Doc | null
  readonly preset?: string | null
  readonly profile?: string
  readonly name?: string
  readonly overwrite?: boolean
  readonly clear?: readonly OverrideKey[]
  /** Known efficiencies (fractions; 0 only for `ac_to_dc_efficiency`) to store in the adjustment of the device. */
  readonly set?: SingleValues
}

/** Remove the user file that replaces a packaged profile; only after the person confirmed it affects every device using it. */
export interface DeleteRequest {
  readonly device_type: DeviceType
  readonly device_id: string
  readonly profile: string
  readonly confirm: true
  readonly clear?: readonly OverrideKey[]
}
