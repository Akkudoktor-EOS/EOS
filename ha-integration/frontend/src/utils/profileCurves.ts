/**
 * Points of a curve and cells of a grid of the characteristic map editor, with the rules EOS checks
 * when a profile is stored (strictly increasing axes, efficiency in (0, 1], limits not negative).
 * Pure functions: every change returns a new curve or grid.
 */

export interface Point {
  readonly x: number
  readonly y: number
}
export type Curve = readonly Point[]

export interface CurveRules {
  /** Lowest and highest x the profile accepts; open when absent. */
  readonly xMin?: number
  readonly xMax?: number
  readonly yMin: number
  readonly yMax: number
  /** y must be greater than yMin (an efficiency is in (0, 1]). */
  readonly yMinOpen?: boolean
  readonly minPoints: number
  /** Digits kept after the decimal point; the smallest step of x follows from them. */
  readonly xDigits: number
  readonly yDigits: number
}

export type CurveProblemCode = 'too_few' | 'not_number' | 'x_order' | 'x_range' | 'y_range'
export interface CurveProblem {
  /** The point the problem belongs to; null for the curve as a whole. */
  readonly index: number | null
  readonly code: CurveProblemCode
}

export const roundTo = (value: number, digits: number): number => {
  const factor = 10 ** digits
  return Math.round(value * factor) / factor
}
export const clamp = (value: number, low: number, high: number): number => Math.min(high, Math.max(low, value))

const lowestY = (rules: CurveRules): number => (rules.yMinOpen ? rules.yMin + 10 ** -rules.yDigits : rules.yMin)

/** The value of the curve at x: linear between points, held at the first and the last value outside. */
export function interpolate(curve: Curve, x: number): number | null {
  const first = curve[0]
  const last = curve[curve.length - 1]
  if (!first || !last) return null
  if (x <= first.x) return first.y
  if (x >= last.x) return last.y
  for (let index = 1; index < curve.length; index++) {
    const right = curve[index]!
    const left = curve[index - 1]!
    if (x <= right.x) return right.x === left.x ? right.y : left.y + ((right.y - left.y) * (x - left.x)) / (right.x - left.x)
  }
  return last.y
}

/** Move a point; x stays between its neighbours and inside the rules, y inside the rules. */
export function movePoint(curve: Curve, index: number, x: number, y: number, rules: CurveRules): Curve {
  const point = curve[index]
  if (!point || !Number.isFinite(x) || !Number.isFinite(y)) return curve
  const gap = 10 ** -rules.xDigits
  const before = curve[index - 1]
  const after = curve[index + 1]
  const low = Math.max(rules.xMin ?? -Infinity, before ? before.x + gap : -Infinity)
  const high = Math.min(rules.xMax ?? Infinity, after ? after.x - gap : Infinity)
  const nextX = low <= high ? roundTo(clamp(x, low, high), rules.xDigits) : point.x
  const nextY = roundTo(clamp(y, lowestY(rules), rules.yMax), rules.yDigits)
  return curve.map((item, position) => (position === index ? { x: nextX, y: nextY } : item))
}

/** Write one coordinate as typed, without moving it into the rules: the table shows what is wrong. */
export function setCoordinate(curve: Curve, index: number, axis: 'x' | 'y', value: number): Curve {
  return curve.map((item, position) => (position === index ? { ...item, [axis]: value } : item))
}

/**
 * Add a point on the curve: at `at`, else in the middle of the widest gap. The new point lies on the
 * curve, so the shape does not change. Null if the place is taken or outside the rules.
 */
export function insertPoint(curve: Curve, rules: CurveRules, at?: number): { readonly curve: Curve; readonly index: number } | null {
  let x = at
  if (x === undefined) {
    let widest = -1
    for (let index = 1; index < curve.length; index++) {
      const width = curve[index]!.x - curve[index - 1]!.x
      if (width > widest) {
        widest = width
        x = (curve[index]!.x + curve[index - 1]!.x) / 2
      }
    }
    if (x === undefined) x = curve[0] ? curve[0].x + 10 ** -rules.xDigits * 10 : rules.xMin ?? 0
  }
  x = roundTo(x, rules.xDigits)
  if (x < (rules.xMin ?? -Infinity) || x > (rules.xMax ?? Infinity)) return null
  const gap = 10 ** -rules.xDigits
  if (curve.some(point => Math.abs(point.x - x!) < gap / 2)) return null
  const index = curve.filter(point => point.x < x!).length
  const y = roundTo(clamp(interpolate(curve, x) ?? (rules.yMin + rules.yMax) / 2, lowestY(rules), rules.yMax), rules.yDigits)
  return { curve: [...curve.slice(0, index), { x, y }, ...curve.slice(index)], index }
}

export function removePoint(curve: Curve, index: number, rules: CurveRules): Curve {
  return curve.length <= rules.minPoints || !curve[index] ? curve : curve.filter((_, position) => position !== index)
}

/** Every rule of EOS the curve breaks; empty when the profile would be accepted. */
export function curveProblems(curve: Curve, rules: CurveRules): CurveProblem[] {
  const problems: CurveProblem[] = []
  if (curve.length < rules.minPoints) problems.push({ index: null, code: 'too_few' })
  curve.forEach((point, index) => {
    if (!Number.isFinite(point.x) || !Number.isFinite(point.y)) return void problems.push({ index, code: 'not_number' })
    if (point.x < (rules.xMin ?? -Infinity) || point.x > (rules.xMax ?? Infinity)) problems.push({ index, code: 'x_range' })
    if (point.y < rules.yMin || point.y > rules.yMax || (rules.yMinOpen && point.y <= rules.yMin)) problems.push({ index, code: 'y_range' })
    const before = curve[index - 1]
    if (before && Number.isFinite(before.x) && point.x <= before.x) problems.push({ index, code: 'x_order' })
  })
  return problems
}

/** A table of values by two axes: rows by `rows`, columns by `cols`; a cell is null where nothing is known. */
export interface Grid {
  readonly rows: readonly number[]
  readonly cols: readonly number[]
  readonly values: readonly (readonly (number | null)[])[]
}
export type Axis = 'row' | 'col'

export interface GridRules {
  readonly minAxis: number
  /** Values the cells may take; `valueMinOpen` excludes the lowest value itself. */
  readonly valueMin: number
  readonly valueMax: number
  readonly valueMinOpen?: boolean
  readonly allowEmpty: boolean
  readonly rowRange?: readonly [number, number]
  readonly colRange?: readonly [number, number]
  readonly rowDigits: number
  readonly colDigits: number
  readonly valueDigits: number
}

export type GridProblemCode = 'too_few' | 'not_number' | 'axis_order' | 'axis_range' | 'value_range' | 'empty' | 'no_value'
export interface GridProblem {
  readonly axis?: Axis
  readonly row?: number
  readonly col?: number
  readonly code: GridProblemCode
}

export function gridProblems(grid: Grid, rules: GridRules): GridProblem[] {
  const problems: GridProblem[] = []
  for (const axis of ['row', 'col'] as const) {
    const values = axis === 'row' ? grid.rows : grid.cols
    const range = axis === 'row' ? rules.rowRange : rules.colRange
    if (values.length < rules.minAxis) problems.push({ axis, code: 'too_few' })
    values.forEach((value, index) => {
      const place = axis === 'row' ? { axis, row: index } : { axis, col: index }
      if (!Number.isFinite(value)) return void problems.push({ ...place, code: 'not_number' })
      if (range && (value < range[0] || value > range[1])) problems.push({ ...place, code: 'axis_range' })
      const before = values[index - 1]
      if (before !== undefined && Number.isFinite(before) && value <= before) problems.push({ ...place, code: 'axis_order' })
    })
  }
  let filled = 0
  grid.rows.forEach((_, row) => grid.cols.forEach((__, col) => {
    const value = grid.values[row]?.[col] ?? null
    if (value === null) {
      if (!rules.allowEmpty) problems.push({ row, col, code: 'empty' })
      return
    }
    filled++
    if (!Number.isFinite(value) || value < rules.valueMin || value > rules.valueMax || (rules.valueMinOpen && value <= rules.valueMin)) {
      problems.push({ row, col, code: Number.isFinite(value) ? 'value_range' : 'not_number' })
    }
  }))
  if (rules.allowEmpty && filled === 0) problems.push({ code: 'no_value' })
  return problems
}

export const cell = (grid: Grid, row: number, col: number): number | null => grid.values[row]?.[col] ?? null

export function setCell(grid: Grid, row: number, col: number, value: number | null): Grid {
  return { ...grid, values: grid.values.map((line, index) => (index === row ? line.map((item, position) => (position === col ? value : item)) : line)) }
}

/** Write a breakpoint of an axis as typed; the table shows an order that is wrong. */
export function setBreakpoint(grid: Grid, axis: Axis, index: number, value: number): Grid {
  const values = (axis === 'row' ? grid.rows : grid.cols).map((item, position) => (position === index ? value : item))
  return axis === 'row' ? { ...grid, rows: values } : { ...grid, cols: values }
}

/** Where a new breakpoint goes without a position: the middle of the widest gap, else after the last one. */
export function newBreakpoint(values: readonly number[], digits: number): number {
  let widest = -1
  let place = (values[values.length - 1] ?? 0) + 1
  for (let index = 1; index < values.length; index++) {
    const width = values[index]! - values[index - 1]!
    if (width > widest) {
      widest = width
      place = (values[index]! + values[index - 1]!) / 2
    }
  }
  return roundTo(place, digits)
}

const average = (left: number | null, right: number | null): number | null => (left === null || right === null ? left ?? right : (left + right) / 2)

/**
 * Add a breakpoint with the average of its neighbours as values, so the table keeps its shape.
 * Null if the value is already an axis value.
 */
export function insertBreakpoint(grid: Grid, axis: Axis, value: number, digits: number, valueDigits: number): { readonly grid: Grid; readonly index: number } | null {
  const axisValues = axis === 'row' ? grid.rows : grid.cols
  const at = roundTo(value, digits)
  if (axisValues.some(item => Math.abs(item - at) < 10 ** -digits / 2)) return null
  const index = axisValues.filter(item => item < at).length
  const mix = (left: number | null | undefined, right: number | null | undefined) => {
    const result = average(left ?? null, right ?? null)
    return result === null ? null : roundTo(result, valueDigits)
  }
  const nextAxis = [...axisValues.slice(0, index), at, ...axisValues.slice(index)]
  if (axis === 'row') {
    const line = grid.cols.map((_, col) => mix(grid.values[index - 1]?.[col], grid.values[index]?.[col]))
    return { grid: { ...grid, rows: nextAxis, values: [...grid.values.slice(0, index), line, ...grid.values.slice(index)] }, index }
  }
  return {
    grid: { ...grid, cols: nextAxis, values: grid.values.map(line => [...line.slice(0, index), mix(line[index - 1], line[index]), ...line.slice(index)]) },
    index,
  }
}

export function removeBreakpoint(grid: Grid, axis: Axis, index: number, minimum: number): Grid {
  const axisValues = axis === 'row' ? grid.rows : grid.cols
  if (axisValues.length <= minimum || index < 0 || index >= axisValues.length) return grid
  if (axis === 'row') return { ...grid, rows: grid.rows.filter((_, position) => position !== index), values: grid.values.filter((_, position) => position !== index) }
  return { ...grid, cols: grid.cols.filter((_, position) => position !== index), values: grid.values.map(line => line.filter((_, position) => position !== index)) }
}

/** The lowest and highest filled value, for the colour scale. */
export function gridRange(grid: Grid): readonly [number, number] | null {
  let low = Infinity
  let high = -Infinity
  for (const line of grid.values) {
    for (const value of line) {
      if (value === null || !Number.isFinite(value)) continue
      low = Math.min(low, value)
      high = Math.max(high, value)
    }
  }
  return Number.isFinite(low) ? [low, high] : null
}

function across(axis: readonly number[], at: number): { readonly low: number; readonly high: number; readonly share: number } | null {
  const first = axis[0]
  const last = axis[axis.length - 1]
  if (first === undefined || last === undefined) return null
  if (at <= first) return { low: 0, high: 0, share: 0 }
  if (at >= last) return { low: axis.length - 1, high: axis.length - 1, share: 0 }
  for (let index = 1; index < axis.length; index++) {
    if (at <= axis[index]!) {
      const left = axis[index - 1]!
      return { low: index - 1, high: index, share: axis[index]! === left ? 0 : (at - left) / (axis[index]! - left) }
    }
  }
  return null
}

/** The value of a grid between its breakpoints (bilinear, held at the edges); null where cells are empty. */
export function gridValueAt(grid: Grid, row: number, col: number): number | null {
  const down = across(grid.rows, row)
  const side = across(grid.cols, col)
  if (!down || !side) return null
  const corners = [
    [cell(grid, down.low, side.low), cell(grid, down.low, side.high)],
    [cell(grid, down.high, side.low), cell(grid, down.high, side.high)],
  ] as const
  if (corners.some(line => line.some(value => value === null))) return null
  const top = corners[0][0]! + (corners[0][1]! - corners[0][0]!) * side.share
  const bottom = corners[1][0]! + (corners[1][1]! - corners[1][0]!) * side.share
  return top + (bottom - top) * down.share
}
