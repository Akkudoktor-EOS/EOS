/**
 * The loss model of an efficiency curve as the editor draws it. The maths (fit, samples, facts) is the backend's; this
 * file only decides how the numbers are shown (watt or kilowatt, percent) and how a drawn curve lands in the profile
 * document, so that EOS reads exactly the samples the backend computed.
 */
import type { CurveView, Doc } from '@/types/profiles'
import type { CurveDef } from './profileDocs'
import { writeCurve } from './profileDocs'

/** From this highest power on (W) the horizontal axis is shown in kilowatt. */
const KILOWATT_FROM_W = 2000
/** Below this the efficiency of a handle is no meaningful value to type or drag to. */
export const MIN_EFFICIENCY = 0.01
/** Above this neither: a curve without any loss does not exist. */
export const MAX_EFFICIENCY = 0.999

export interface AxisUnit {
  readonly unit: 'watt' | 'kilowatt' | 'percent' | 'c_rate'
  /** The shown number is the stored load times this. */
  readonly factor: number
  readonly digits: number
}

/** The unit of the horizontal axis: the watt of this device where EOS knows the scale, else the share of the rated power or the C-rate. */
export function axisUnit(view: Pick<CurveView, 'battery' | 'last' | 'scale_w'>): AxisUnit {
  const scale = view.scale_w
  if (typeof scale === 'number' && Number.isFinite(scale) && scale > 0) {
    const top = (view.last ?? 1) * scale
    return top >= KILOWATT_FROM_W ? { unit: 'kilowatt', factor: scale / 1000, digits: 1 } : { unit: 'watt', factor: scale, digits: 0 }
  }
  return view.battery ? { unit: 'c_rate', factor: 1, digits: 2 } : { unit: 'percent', factor: 100, digits: 0 }
}

/** The text of an axis unit: the symbols of watt and kilowatt are the same in every language, the others are translated. */
export const axisUnitText = (unit: AxisUnit['unit'], t: (key: string) => string): string => (unit === 'watt' ? 'W' : unit === 'kilowatt' ? 'kW' : t(`profiles.unit_${unit}`))

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)

/**
 * The profile document with the curve of one direction replaced by the samples of the model. Batteries get the interpolation
 * and the out-of-range rule their schema knows; a map that does not name them keeps it that way.
 */
export function writeModel(doc: Doc, def: CurveDef, view: CurveView): Doc {
  const curve = view.curve
  if (!curve) return doc
  const written = writeCurve(doc, def, curve.x.map((x, index) => ({ x, y: curve.y[index]! })))
  const map = written[def.key]
  if (!isRecord(map)) return written
  const rules = def.xKind === 'c_rate' || 'interpolation' in map
    ? { interpolation: 'linear', out_of_range_behavior: 'clamp_to_nearest' } : {}
  return { ...written, [def.key]: { ...map, ...rules, ...(view.description ? { description: view.description } : {}) } }
}
