/**
 * The maps inside an EOS profile document, as the editor sees them: curves (efficiency over power, derating
 * over temperature), grids (limits over temperature and state of charge, heat pump COP) and the units they
 * are shown in. Reading and writing touch only the arrays of the edited map; every other field of the
 * document stays as EOS delivered it.
 */
import { SINGLE_KEYS, type DeviceRow, type DeviceType, type Doc, type OverrideKey, type SingleKey } from '@/types/profiles'
import {
  gridProblems, insertBreakpoint, newBreakpoint, removeBreakpoint, setBreakpoint, setCell,
  curveProblems, roundTo,
  type Axis, type Curve, type CurveProblem, type CurveRules, type Grid, type GridProblem, type GridRules,
} from './profileCurves'

export type CurveKey = 'charge_efficiency' | 'discharge_efficiency' | 'ac_to_dc_efficiency' | 'dc_to_ac_efficiency' | 'power_derating'
export type GridKey = 'charge_limit_crate' | 'discharge_limit_crate' | 'cop'

/** What the x axis of a curve measures; it decides the units the person can switch between. */
export type XKind = 'c_rate' | 'load' | 'temperature'

export interface CurveDef {
  readonly key: CurveKey
  readonly xField: string
  readonly yField: string
  readonly xKind: XKind
  readonly rules: CurveRules
  /** The map may be missing in the document (a profile without derating). */
  readonly optional: boolean
  /** Constant values of the device that replace this curve, strongest first. */
  readonly overrides: readonly OverrideKey[]
}

const efficiency = (xMin: number, xDigits: number): CurveRules => ({ xMin, yMin: 0, yMax: 1, yMinOpen: true, minPoints: 2, xDigits, yDigits: 3 })

const BATTERY_CURVES: readonly CurveDef[] = [
  { key: 'charge_efficiency', xField: 'c_rate', yField: 'efficiency', xKind: 'c_rate', rules: efficiency(0, 4), optional: false, overrides: ['charge_efficiency'] },
  { key: 'discharge_efficiency', xField: 'c_rate', yField: 'efficiency', xKind: 'c_rate', rules: efficiency(0, 4), optional: false, overrides: ['discharge_efficiency'] },
]
const INVERTER_CURVES: readonly CurveDef[] = [
  { key: 'dc_to_ac_efficiency', xField: 'load_fraction', yField: 'efficiency', xKind: 'load', rules: efficiency(0, 4), optional: false, overrides: ['dc_to_ac_efficiency_curve', 'dc_to_ac_efficiency'] },
  { key: 'ac_to_dc_efficiency', xField: 'load_fraction', yField: 'efficiency', xKind: 'load', rules: efficiency(0, 4), optional: false, overrides: ['ac_to_dc_efficiency'] },
  { key: 'power_derating', xField: 'temperature_degC', yField: 'power_fraction', xKind: 'temperature', optional: true, overrides: [],
    rules: { yMin: 0, yMax: 1, minPoints: 2, xDigits: 1, yDigits: 3 } },
]
const CURVES: Readonly<Record<DeviceType, readonly CurveDef[]>> = {
  battery: BATTERY_CURVES, electric_vehicle: BATTERY_CURVES, inverter: INVERTER_CURVES, heat_pump: [],
}

export const curveDefs = (type: DeviceType): readonly CurveDef[] => CURVES[type]

/** The known efficiency (one number) that belongs to a curve; none for a derating curve. */
export const singleKey = (def: CurveDef): SingleKey | null => def.overrides.find((key): key is SingleKey => (SINGLE_KEYS as readonly string[]).includes(key)) ?? null

/**
 * The profile document asks EOS to scale its curves to a known efficiency (`scale_efficiency_curves`). Without the flag
 * (older EOS versions, `legacy-flat`) a known efficiency is one constant for every power.
 */
export const scalesCurves = (doc: Doc | null | undefined): boolean => doc?.['scale_efficiency_curves'] === true

/** The standby consumption (W) the document of an inverter states; null if its EOS version has no such field. */
export function standbyPower(doc: Doc | null | undefined): number | null {
  const value = doc?.['standby_power_w']
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}
export const hasStandby = (doc: Doc | null | undefined): boolean => doc != null && Object.hasOwn(doc, 'standby_power_w')
export const withStandbyPower = (doc: Doc, watt: number): Doc => ({ ...doc, standby_power_w: watt })

export interface GridDef {
  readonly key: GridKey
  readonly rules: GridRules
  /** What the rows and the columns are (the outdoor and delivery temperature of a heat pump). */
  readonly rowKind: 'temperature' | 'outdoor'
  readonly colKind: 'soc' | 'delivery'
  readonly valueKind: 'limit' | 'cop'
}

const LIMIT_RULES: GridRules = {
  minAxis: 2, valueMin: 0, valueMax: 1_000_000, allowEmpty: false, colRange: [0, 100], rowDigits: 1, colDigits: 1, valueDigits: 3,
}
const BATTERY_GRIDS: readonly GridDef[] = [
  { key: 'charge_limit_crate', rules: LIMIT_RULES, rowKind: 'temperature', colKind: 'soc', valueKind: 'limit' },
  { key: 'discharge_limit_crate', rules: LIMIT_RULES, rowKind: 'temperature', colKind: 'soc', valueKind: 'limit' },
]
export const COP_GRID: GridDef = {
  key: 'cop', rowKind: 'outdoor', colKind: 'delivery', valueKind: 'cop',
  rules: { minAxis: 1, valueMin: 0, valueMax: 100, valueMinOpen: true, allowEmpty: true, rowDigits: 1, colDigits: 1, valueDigits: 2 },
}
const GRIDS: Readonly<Record<DeviceType, readonly GridDef[]>> = {
  battery: BATTERY_GRIDS, electric_vehicle: BATTERY_GRIDS, inverter: [], heat_pump: [COP_GRID],
}
export const gridDefs = (type: DeviceType): readonly GridDef[] => GRIDS[type]

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
const numbers = (value: unknown): number[] | null => (Array.isArray(value) && value.every(item => typeof item === 'number') ? (value as number[]) : null)

export function readCurve(doc: Doc, def: CurveDef): Curve | null {
  const map = doc[def.key]
  if (!isRecord(map)) return null
  const xs = numbers(map[def.xField])
  const ys = numbers(map[def.yField])
  if (!xs || !ys) return null
  // A curve whose arrays differ in length is shown as far as both reach; EOS refuses it when saved.
  return xs.slice(0, Math.min(xs.length, ys.length)).map((x, index) => ({ x, y: ys[index]! }))
}

export function writeCurve(doc: Doc, def: CurveDef, curve: Curve): Doc {
  const current = doc[def.key]
  const map = isRecord(current) ? current : {}
  return { ...doc, [def.key]: { ...map, [def.xField]: curve.map(point => point.x), [def.yField]: curve.map(point => point.y) } }
}

/** A profile without derating gets its curve when someone adds one: full power over the temperature range. */
export function emptyCurve(def: CurveDef, xs: readonly number[]): Curve {
  return xs.map(x => ({ x, y: def.rules.yMax }))
}

// --- grids ---------------------------------------------------------------------------------------------------------

const otherLimit = (key: GridKey): GridKey => (key === 'charge_limit_crate' ? 'discharge_limit_crate' : 'charge_limit_crate')

function limitGrid(doc: Doc, key: GridKey): Grid | null {
  const axes = doc['axes']
  const map = doc[key]
  if (!isRecord(axes) || !isRecord(map)) return null
  const rows = numbers(axes['temperature_degC'])
  const cols = numbers(axes['soc_percent'])
  const values = map['values']
  if (!rows || !cols || !Array.isArray(values)) return null
  const lines = values.map(line => (Array.isArray(line) ? line.map(item => (typeof item === 'number' ? item : null)) : []))
  // Rows and columns that do not fit the axes are shown as far as they reach; EOS refuses them when saved.
  return { rows, cols, values: rows.map((_, row) => cols.map((__, col) => lines[row]?.[col] ?? null)) }
}

function writeLimitGrid(doc: Doc, key: GridKey, grid: Grid): Doc {
  const axes = isRecord(doc['axes']) ? doc['axes'] : {}
  const map = isRecord(doc[key]) ? doc[key] : {}
  return { ...doc, axes: { ...axes, temperature_degC: [...grid.rows], soc_percent: [...grid.cols] }, [key]: { ...map, values: grid.values.map(line => line.map(value => value ?? 0)) } }
}

export function readGrid(doc: Doc, def: GridDef): Grid | null {
  return def.key === 'cop' ? copGrid(doc) : limitGrid(doc, def.key)
}

export type GridEdit =
  | { readonly kind: 'cell'; readonly row: number; readonly col: number; readonly value: number | null }
  | { readonly kind: 'breakpoint'; readonly axis: Axis; readonly index: number; readonly value: number }
  | { readonly kind: 'add'; readonly axis: Axis; readonly value?: number }
  | { readonly kind: 'remove'; readonly axis: Axis; readonly index: number }

/** One edit of a grid. The result is the new grid and the position of an added breakpoint, if any. */
export function editGridValues(grid: Grid, edit: GridEdit, rules: GridRules): { readonly grid: Grid; readonly index: number | null } {
  if (edit.kind === 'cell') return { grid: setCell(grid, edit.row, edit.col, edit.value), index: null }
  if (edit.kind === 'breakpoint') return { grid: setBreakpoint(grid, edit.axis, edit.index, edit.value), index: null }
  if (edit.kind === 'remove') return { grid: removeBreakpoint(grid, edit.axis, edit.index, rules.minAxis), index: null }
  const digits = edit.axis === 'row' ? rules.rowDigits : rules.colDigits
  const added = insertBreakpoint(grid, edit.axis, edit.value ?? newBreakpoint(edit.axis === 'row' ? grid.rows : grid.cols, digits), digits, rules.valueDigits)
  return added ? { grid: added.grid, index: added.index } : { grid, index: null }
}

/**
 * One edit of a limit map of a battery document. Both limit maps share the temperature and the SOC
 * axis, so a changed or added breakpoint changes both maps; only a cell belongs to one.
 */
export function editLimitGrid(doc: Doc, def: GridDef, edit: GridEdit): Doc {
  const own = limitGrid(doc, def.key)
  if (!own) return doc
  if (edit.kind === 'cell') return writeLimitGrid(doc, def.key, editGridValues(own, edit, def.rules).grid)
  // Resolve the position once, so that the other map gets the same breakpoint.
  const resolved: GridEdit = edit.kind === 'add'
    ? { ...edit, value: edit.value ?? newBreakpoint(edit.axis === 'row' ? own.rows : own.cols, edit.axis === 'row' ? def.rules.rowDigits : def.rules.colDigits) }
    : edit
  let next = doc
  for (const key of [def.key, otherLimit(def.key)] as const) {
    const grid = limitGrid(doc, key)
    if (grid) next = writeLimitGrid(next, key, editGridValues(grid, resolved, def.rules).grid)
  }
  return next
}

// --- heat pump COP points ---------------------------------------------------------------------------------------------

interface CopPoint {
  readonly outdoor_temperature_c: number
  readonly delivery_temperature_c: number
  readonly cop: number
}

const isCopPoint = (value: unknown): value is CopPoint =>
  isRecord(value) && ['outdoor_temperature_c', 'delivery_temperature_c', 'cop'].every(field => typeof value[field] === 'number')

/** The COP points of a heat pump profile as a table: outdoor temperatures down, delivery temperatures across. */
export function copGrid(doc: Doc): Grid {
  const points = (Array.isArray(doc['cop_points']) ? doc['cop_points'] : []).filter(isCopPoint)
  const rows = [...new Set(points.map(point => point.outdoor_temperature_c))].sort((a, b) => a - b)
  const cols = [...new Set(points.map(point => point.delivery_temperature_c))].sort((a, b) => a - b)
  const values = rows.map(row => cols.map(col => points.find(point => point.outdoor_temperature_c === row && point.delivery_temperature_c === col)?.cop ?? null))
  return { rows, cols, values }
}

/** The table back into COP points: every filled cell is one point, empty cells stay empty. */
export function writeCop(doc: Doc, grid: Grid): Doc {
  const points: CopPoint[] = []
  grid.rows.forEach((outdoor, row) => grid.cols.forEach((delivery, col) => {
    const value = grid.values[row]?.[col] ?? null
    if (value !== null) points.push({ outdoor_temperature_c: outdoor, delivery_temperature_c: delivery, cop: value })
  }))
  return { ...doc, cop_points: points }
}

export const HEAT_PUMP_TYPES = ['air_to_water', 'air_to_air', 'brine_to_water', 'water_to_water', 'brine_to_air', 'water_to_air'] as const

/**
 * The document of a new own heat pump map. EOS has no endpoint for the values of its catalog presets, so the
 * map starts without COP values; the person enters them. EOS also needs one maximum heat output.
 */
export function newHeatPumpProfile(input: { readonly profileId: string; readonly heatPumpType: string; readonly thermalMaxW: number; readonly outdoor: number; readonly delivery: number; readonly grid: Grid }): Doc {
  return writeCop({
    profile_id: input.profileId,
    heat_pump_type: input.heatPumpType,
    cop_points: [],
    thermal_max_points: [{ outdoor_temperature_c: input.outdoor, delivery_temperature_c: input.delivery, thermal_power_w: input.thermalMaxW }],
    provenance: { source: 'user', quality: 'user_supplied' },
  }, input.grid)
}

/** A table of empty cells to start a new COP map from: two outdoor and two delivery temperatures. */
export const startGrid = (outdoor: readonly number[], delivery: readonly number[]): Grid => ({
  rows: outdoor, cols: delivery, values: outdoor.map(() => delivery.map(() => null)),
})

// --- problems ---------------------------------------------------------------------------------------------------------

export interface DocumentIssues {
  readonly curves: Readonly<Partial<Record<CurveKey, readonly CurveProblem[]>>>
  readonly grids: Readonly<Partial<Record<GridKey, readonly GridProblem[]>>>
  /** A field of the document that is not a map: the standby power of an inverter must not be negative. */
  readonly standby: boolean
  readonly count: number
}

/** Every rule of EOS that the edited maps break; the editor does not send a document with problems. */
export function documentIssues(type: DeviceType, doc: Doc, heatGrid?: Grid): DocumentIssues {
  const curves: Partial<Record<CurveKey, readonly CurveProblem[]>> = {}
  const grids: Partial<Record<GridKey, readonly GridProblem[]>> = {}
  let count = 0
  for (const def of curveDefs(type)) {
    const curve = readCurve(doc, def)
    const problems = curve ? curveProblems(curve, def.rules) : def.optional ? [] : [{ index: null, code: 'too_few' as const }]
    if (problems.length) curves[def.key] = problems
    count += problems.length
  }
  for (const def of gridDefs(type)) {
    const grid = def.key === 'cop' ? heatGrid ?? copGrid(doc) : limitGrid(doc, def.key)
    const problems = grid ? gridProblems(grid, def.rules) : [{ code: 'no_value' as const }]
    if (problems.length) grids[def.key] = problems
    count += problems.length
  }
  // The standby power is a plain number of watt; a document of an older EOS has none.
  const standby = type === 'inverter' && hasStandby(doc) && !((standbyPower(doc) ?? -1) >= 0)
  return { curves, grids, standby, count: count + (standby ? 1 : 0) }
}

// --- units ------------------------------------------------------------------------------------------------------------

/** The unit a value is shown in: the number shown is the stored number times `factor`. */
export interface Scale {
  readonly unit: 'c_rate' | 'watt' | 'ampere' | 'percent' | 'degC'
  readonly factor: number
  readonly digits: number
}

const positive = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0

/**
 * The capacity the C-rate of the efficiency curves is multiplied with to get watt: the fixed reference capacity of the
 * profile where it names one (the AC chain of a vehicle), else the capacity of the device. EOS does the same.
 */
export function efficiencyCapacity(doc: Doc | undefined, row: DeviceRow | undefined): number | null {
  const fixed = doc?.['efficiency_reference_capacity_wh']
  if (positive(fixed)) return fixed
  const capacity = row?.effective?.['nominal_capacity_wh']
  return positive(capacity) ? capacity : null
}

/** The units of the x axis. Watt needs the capacity of the battery or the nominal power of the inverter. */
export function xScales(kind: XKind, row: DeviceRow | undefined, doc?: Doc): readonly Scale[] {
  if (kind === 'temperature') return [{ unit: 'degC', factor: 1, digits: 1 }]
  if (kind === 'c_rate') {
    const capacity = efficiencyCapacity(doc, row)
    return [...(positive(capacity) ? [{ unit: 'watt', factor: capacity, digits: 0 } as const] : []), { unit: 'c_rate', factor: 1, digits: 2 }]
  }
  const power = row?.effective?.['nominal_power_w']
  return [...(positive(power) ? [{ unit: 'watt', factor: power, digits: 0 } as const] : []), { unit: 'percent', factor: 100, digits: 0 }]
}

/** The unit of the limit maps: EOS stores C-rate, watt or ampere; only a C-rate converts to watt. */
export function limitScales(doc: Doc, row: DeviceRow | undefined): readonly Scale[] {
  const units = doc['units']
  const stored = isRecord(units) && typeof units['limit'] === 'string' ? units['limit'] : 'C-rate'
  if (stored !== 'C-rate') return [{ unit: stored === 'A' ? 'ampere' : 'watt', factor: 1, digits: stored === 'A' ? 1 : 0 }]
  const capacity = row?.effective?.['nominal_capacity_wh']
  return [...(positive(capacity) ? [{ unit: 'watt', factor: capacity, digits: 0 } as const] : []), { unit: 'c_rate', factor: 1, digits: 2 }]
}

/** The stored unit of the limit maps (for the label when the document has watt or ampere limits). */
export const limitUnit = (doc: Doc): 'C-rate' | 'W' | 'A' => {
  const units = doc['units']
  const stored = isRecord(units) ? units['limit'] : undefined
  return stored === 'W' || stored === 'A' ? stored : 'C-rate'
}

export const toDisplay = (value: number, scale: Scale): number => roundTo(value * scale.factor, scale.digits + 2)
export const fromDisplay = (value: number, scale: Scale): number => value / scale.factor

/** Which constant of a device is in force for a curve, and its value; null while the curve of the profile applies. */
export function activeOverride(row: DeviceRow | undefined, def: CurveDef): { readonly key: OverrideKey; readonly value: number | readonly (readonly [number, number])[] } | null {
  if (!row?.overrides) return null
  for (const key of def.overrides) {
    const value = row.overrides[key]
    if (value !== undefined && value !== null) return { key, value }
  }
  return null
}
