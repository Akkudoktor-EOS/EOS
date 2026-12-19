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

/** One efficiency curve as the backend draws it: the dense samples of the model, so a chart needs no maths. */
export interface CurveSamples {
  readonly x: readonly number[]
  readonly y: readonly number[]
}

export interface HandlePoint {
  readonly x: number
  readonly y: number
}

export interface FactPoint {
  readonly x: number
  readonly y: number
}

/**
 * One direction of a device as one physical loss model, `efficiency = x / (x + a + b*x + c*x^2)`: `x` is the share of the
 * rated power (inverter, charger) or the C-rate (battery). The backend fits it to what EOS uses for the device, to the five
 * handles a person moved or to the three values a person typed. `few`: fewer than three distinct loads, no fit; `lossless`: the
 * curve has no loss at all, which does not exist; both come with `start`, a model to begin from. `off`: AC charging is switched
 * off; `unused`: the device cannot do this direction; `invalid`: the profile holds no usable curve.
 */
export interface CurveView {
  readonly key: SingleKey
  readonly mode: 'fitted' | 'few' | 'lossless' | 'off' | 'unused' | 'invalid'
  /** Where the curve comes from: the stored curve, scaled to the known efficiency, that value alone, an own curve of the device, the handles or the three values. */
  readonly source?: 'stored' | 'scaled' | 'constant' | 'device' | 'handles' | 'typed'
  /** How a known efficiency of the device applies to the curve; null while none is in force. */
  readonly known?: string | null
  readonly battery?: boolean
  /** The highest load of the curve (the full load of an inverter, the highest C-rate of a battery). */
  readonly last?: number
  /** Watt that one unit of the axis stands for; null when EOS does not know the rated power or the capacity. */
  readonly scale_w?: number | null
  readonly loss?: { readonly a: number; readonly b: number; readonly c: number }
  /** The three values the model consists of: no-load loss (W), proportional loss (%), ohmic loss at full load (W); in percent of the rated power where `unit` is `percent`. */
  readonly shown?: { readonly idle: number; readonly proportional: number; readonly full: number; readonly unit: 'w' | 'percent' }
  /** Where a direction without a fit starts from: the stored efficiency as a constant (`few`, `lossless`). */
  readonly start?: { readonly idle: number; readonly proportional: number; readonly full: number; readonly unit: 'w' | 'percent' }
  readonly curve?: CurveSamples
  readonly handles?: readonly HandlePoint[]
  /** The points the model was fitted to: stored, or stored and scaled; null where there are none (handles, typed values, a constant). */
  readonly dots?: readonly HandlePoint[] | null
  /** Loads of stored points the fit leaves out because the efficiency is not defined at a power of zero. */
  readonly ignored?: readonly number[]
  /** The largest difference between the curve and the points it was fitted to, in percentage points; null for typed values. */
  readonly deviation_pp?: number | null
  readonly worst_x?: number | null
  readonly facts?: { readonly best: FactPoint; readonly full: FactPoint; readonly low: FactPoint }
  readonly description?: string
}
export type CurveViews = Readonly<Partial<Record<SingleKey, CurveView>>>

export interface CurveAnswer extends Partial<CurveView> {
  readonly status: 'available' | 'rejected' | 'unavailable'
  readonly reason?: string
}

/** A rule of physics a limit map or a COP table breaks. */
export interface CheckIssue {
  readonly code: string
  /** The limit map the issue is in (`charge_limit_crate`, `discharge_limit_crate`); absent for a COP table. */
  readonly map?: string
  readonly row?: number
  readonly col?: number
}

export interface CheckAnswer {
  readonly status: 'available' | 'rejected' | 'unavailable'
  readonly issues?: readonly CheckIssue[]
  /** The document with the limit maps made consistent (never higher than typed); null if there is nothing to fix. */
  readonly fixed?: Doc | null
  /** The COP table limited to the Carnot COP, and how many cells that changed. */
  readonly clamped?: readonly (readonly (number | null)[])[]
  readonly clamped_cells?: number
}

export interface Reference {
  readonly name: string
  readonly document: Doc
  /** The curves the device would use with this profile assigned. */
  readonly curves?: CurveViews
  /** The curves of the profile as the model draws them, without any known efficiency of the device. */
  readonly standard?: Readonly<Partial<Record<SingleKey, CurveSamples>>>
}

/** One measured operating point of a heat pump: heat output, electric power and their quotient. */
export interface OperatingPoint {
  readonly heat_w: number
  readonly electric_w: number
  readonly cop: number
}

/** The points of one pair of outdoor and delivery temperature, sorted by heat output. */
export interface OperatingSeries {
  readonly outdoor_c: number
  readonly delivery_c: number
  readonly points: readonly OperatingPoint[]
}

/** The paired operating points of a heat pump profile for the chart (backend `operating_point_view`); the series are sorted by temperature. */
export interface OperatingView {
  readonly series: readonly OperatingSeries[]
  /** More than one delivery temperature occurs: only then the tooltip and the table name it. */
  readonly delivery_varies: boolean
  readonly count: number
  /** Points left out because they are not finite, take no electric power or give negative heat. */
  readonly skipped: number
  readonly heat_max_w: number
  readonly cop_min: number
  readonly cop_max: number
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
  /** What EOS uses for each direction of the device: this profile with the known efficiencies applied. */
  readonly curves?: CurveViews
  /** The paired operating points of a custom heat pump map; null without a usable one. */
  readonly operating_view?: OperatingView | null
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
