import { describe, expect, it } from 'vitest'
import {
  curveProblems, gridProblems, gridRange, gridValueAt, insertBreakpoint, insertPoint, interpolate, movePoint, removeBreakpoint, removePoint, setCell,
  type Curve, type CurveRules, type Grid, type GridRules,
} from '../profileCurves'

const RULES: CurveRules = { xMin: 0, yMin: 0, yMax: 1, yMinOpen: true, minPoints: 2, xDigits: 2, yDigits: 3 }
const CURVE: Curve = [{ x: 0.1, y: 0.98 }, { x: 0.5, y: 0.96 }, { x: 1, y: 0.94 }]

describe('curves', () => {
  it('interpolate between points and hold the end values', () => {
    expect(interpolate(CURVE, 0.3)).toBeCloseTo(0.97)
    expect(interpolate(CURVE, 0)).toBe(0.98)
    expect(interpolate(CURVE, 5)).toBe(0.94)
    expect(interpolate([], 1)).toBeNull()
  })

  it('keep a moved point between its neighbours and inside the rules', () => {
    expect(movePoint(CURVE, 1, 0.7, 0.9, RULES)[1]).toEqual({ x: 0.7, y: 0.9 })
    // Past a neighbour: one step before it; above 100 % and at 0: the nearest allowed efficiency.
    expect(movePoint(CURVE, 1, 3, 2, RULES)[1]).toEqual({ x: 0.99, y: 1 })
    expect(movePoint(CURVE, 1, -3, -2, RULES)[1]).toEqual({ x: 0.11, y: 0.001 })
    expect(movePoint(CURVE, 0, -1, 0.5, RULES)[0]?.x).toBe(0)
    // Not a number: nothing changes.
    expect(movePoint(CURVE, 1, Number.NaN, 0.5, RULES)).toBe(CURVE)
  })

  it('add a point on the curve in the widest gap, or where asked, and refuse a taken place', () => {
    const added = insertPoint(CURVE, RULES)
    expect(added?.index).toBe(2)
    expect(added?.curve[2]).toEqual({ x: 0.75, y: 0.95 })
    expect(insertPoint(CURVE, RULES, 0.3)?.curve.map(point => point.x)).toEqual([0.1, 0.3, 0.5, 1])
    expect(insertPoint(CURVE, RULES, 0.5)).toBeNull()
    expect(insertPoint(CURVE, RULES, -1)).toBeNull()
  })

  it('keep the minimum number of points', () => {
    expect(removePoint(CURVE, 1, RULES)).toHaveLength(2)
    expect(removePoint(removePoint(CURVE, 1, RULES), 0, RULES)).toHaveLength(2)
  })

  it('name every rule of EOS a curve breaks', () => {
    expect(curveProblems(CURVE, RULES)).toEqual([])
    expect(curveProblems([{ x: 0.1, y: 0.9 }], RULES)).toEqual([{ index: null, code: 'too_few' }])
    expect(curveProblems([{ x: 0.5, y: 0.9 }, { x: 0.5, y: 0.9 }], RULES)).toEqual([{ index: 1, code: 'x_order' }])
    expect(curveProblems([{ x: 0.1, y: 0 }, { x: 0.2, y: 1.2 }], RULES)).toEqual([{ index: 0, code: 'y_range' }, { index: 1, code: 'y_range' }])
    expect(curveProblems([{ x: -1, y: 0.9 }, { x: 0.2, y: 0.9 }], RULES)).toEqual([{ index: 0, code: 'x_range' }])
    expect(curveProblems([{ x: Number.NaN, y: 0.9 }, { x: 0.2, y: 0.9 }], RULES)).toEqual([{ index: 0, code: 'not_number' }])
  })
})

const GRID_RULES: GridRules = { minAxis: 2, valueMin: 0, valueMax: 1000, allowEmpty: false, colRange: [0, 100], rowDigits: 1, colDigits: 1, valueDigits: 3 }
const GRID: Grid = { rows: [0, 25, 45], cols: [0, 50, 100], values: [[0.2, 0.2, 0.1], [1, 1, 0.5], [0.5, 0.5, 0.3]] }

describe('grids', () => {
  it('change one cell without touching the others', () => {
    const next = setCell(GRID, 1, 2, 0.4)
    expect(next.values[1]).toEqual([1, 1, 0.4])
    expect(next.values[0]).toBe(GRID.values[0])
  })

  it('add a row or a column with the average of its neighbours, and remove them again', () => {
    const wider = insertBreakpoint(GRID, 'row', 10, 1, 3)
    expect(wider?.index).toBe(1)
    expect(wider?.grid.rows).toEqual([0, 10, 25, 45])
    expect(wider?.grid.values[1]).toEqual([0.6, 0.6, 0.3])
    const higher = insertBreakpoint(GRID, 'col', 75, 1, 3)
    expect(higher?.grid.cols).toEqual([0, 50, 75, 100])
    expect(higher?.grid.values[0]).toEqual([0.2, 0.2, 0.15, 0.1])
    expect(insertBreakpoint(GRID, 'row', 25, 1, 3)).toBeNull()
    expect(removeBreakpoint(GRID, 'row', 1, 2).values).toEqual([[0.2, 0.2, 0.1], [0.5, 0.5, 0.3]])
    expect(removeBreakpoint(removeBreakpoint(GRID, 'col', 0, 2), 'col', 0, 2).cols).toEqual([50, 100])
  })

  it('read a value between the breakpoints and name the range of values', () => {
    expect(gridValueAt(GRID, 12.5, 25)).toBeCloseTo(0.6)
    expect(gridValueAt(GRID, -10, 200)).toBe(0.1)
    expect(gridValueAt({ ...GRID, values: [[null, 1, 1], [1, 1, 1], [1, 1, 1]] }, 0, 0)).toBeNull()
    expect(gridRange(GRID)).toEqual([0.1, 1])
    expect(gridRange({ rows: [0], cols: [0], values: [[null]] })).toBeNull()
  })

  it('name every rule of EOS a grid breaks', () => {
    expect(gridProblems(GRID, GRID_RULES)).toEqual([])
    const codes = (grid: Grid, rules = GRID_RULES) => gridProblems(grid, rules).map(item => item.code)
    expect(codes({ ...GRID, rows: [0, 0, 45] })).toEqual(['axis_order'])
    expect(codes({ ...GRID, cols: [0, 50, 120] })).toEqual(['axis_range'])
    expect(codes(setCell(GRID, 0, 0, -1))).toEqual(['value_range'])
    expect(codes(setCell(GRID, 0, 0, null))).toEqual(['empty'])
    expect(codes({ rows: [0], cols: [0, 1], values: [[1, 1]] })).toEqual(['too_few'])
    // A map with empty cells is fine as long as one value exists and every value is above zero.
    const cop: GridRules = { ...GRID_RULES, minAxis: 1, valueMinOpen: true, allowEmpty: true, colRange: [-100, 100] }
    expect(codes({ rows: [0, 5], cols: [35], values: [[null], [3]] }, cop)).toEqual([])
    expect(codes({ rows: [0], cols: [35], values: [[null]] }, cop)).toEqual(['no_value'])
    expect(codes({ rows: [0], cols: [35], values: [[0]] }, cop)).toEqual(['value_range'])
  })
})
