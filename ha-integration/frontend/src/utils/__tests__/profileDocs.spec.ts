import { describe, expect, it } from 'vitest'
import { BATTERY_STANDARD, HEAT_PUMP_PROFILE, INVERTER_STANDARD, packaged, rows, VEHICLE_STANDARD } from '@/test/fixtures/profiles'
import {
  activeOverride, copGrid, curveDefs, documentIssues, editLimitGrid, efficiencyCapacity, gridDefs, hasStandby, limitScales, readCurve, readGrid,
  scalesCurves, singleKey, standbyPower, withStandbyPower, writeCop, writeCurve, xScales,
} from '../profileDocs'

const chargeCurve = curveDefs('battery')[0]!
const limits = gridDefs('battery')

describe('profile documents', () => {
  it('read a curve and write it back without touching any other field', () => {
    const curve = readCurve(BATTERY_STANDARD, chargeCurve)!
    expect(curve).toEqual([{ x: 0.1, y: 0.98 }, { x: 0.5, y: 0.96 }, { x: 1, y: 0.94 }])
    const next = writeCurve(BATTERY_STANDARD, chargeCurve, curve.map(point => ({ ...point, y: 0.9 })))
    expect(next['charge_efficiency']).toEqual({ ...(BATTERY_STANDARD['charge_efficiency'] as object), efficiency: [0.9, 0.9, 0.9] })
    expect({ ...next, charge_efficiency: null }).toEqual({ ...BATTERY_STANDARD, charge_efficiency: null })
    // The original document is not changed.
    expect((BATTERY_STANDARD['charge_efficiency'] as { efficiency: number[] }).efficiency).toEqual([0.98, 0.96, 0.94])
  })

  it('treat the derating of an inverter as optional and the efficiency curves as required', () => {
    const { power_derating: _removed, ...without } = INVERTER_STANDARD
    expect(documentIssues('inverter', INVERTER_STANDARD).count).toBe(0)
    expect(documentIssues('inverter', without).count).toBe(0)
    const { dc_to_ac_efficiency: _gone, ...broken } = INVERTER_STANDARD
    expect(documentIssues('inverter', broken).curves.dc_to_ac_efficiency).toEqual([{ index: null, code: 'too_few' }])
  })

  it('change both limit maps when a row is added, and one map when a cell is changed', () => {
    const [charge] = limits
    const added = editLimitGrid(BATTERY_STANDARD, charge!, { kind: 'add', axis: 'row', value: 10 })
    expect((added['axes'] as { temperature_degC: number[] }).temperature_degC).toEqual([0, 10, 25, 45])
    expect(readGrid(added, limits[0]!)?.values).toHaveLength(4)
    expect(readGrid(added, limits[1]!)?.values).toHaveLength(4)
    expect(readGrid(added, limits[1]!)?.values[1]).toEqual([0.4, 0.4, 0.4])
    const edited = editLimitGrid(BATTERY_STANDARD, charge!, { kind: 'cell', row: 0, col: 0, value: 0.7 })
    expect(readGrid(edited, limits[0]!)?.values[0]?.[0]).toBe(0.7)
    expect(readGrid(edited, limits[1]!)).toEqual(readGrid(BATTERY_STANDARD, limits[1]!))
    const removed = editLimitGrid(added, charge!, { kind: 'remove', axis: 'row', index: 1 })
    expect(removed).toEqual(BATTERY_STANDARD)
  })

  it('refuse limits that are negative or axes that do not increase', () => {
    const [charge] = limits
    const negative = editLimitGrid(BATTERY_STANDARD, charge!, { kind: 'cell', row: 0, col: 0, value: -1 })
    expect(documentIssues('battery', negative).grids.charge_limit_crate).toEqual([{ row: 0, col: 0, code: 'value_range' }])
    const crossed = editLimitGrid(BATTERY_STANDARD, charge!, { kind: 'breakpoint', axis: 'col', index: 1, value: 120 })
    expect(documentIssues('battery', crossed).grids.charge_limit_crate?.map(item => item.code)).toEqual(['axis_range', 'axis_order'])
  })

  it('show the COP points of a heat pump as a table and write the filled cells back', () => {
    const grid = copGrid(HEAT_PUMP_PROFILE)
    expect(grid).toEqual({ rows: [-7, 7], cols: [35, 45], values: [[2.6, 2.2], [4.1, 3.3]] })
    const next = writeCop(HEAT_PUMP_PROFILE, { ...grid, values: [[2.6, null], [4.1, 3.3]] })
    expect(next['cop_points']).toHaveLength(3)
    expect(next['thermal_max_points']).toBe(HEAT_PUMP_PROFILE['thermal_max_points'])
    expect(documentIssues('heat_pump', next).count).toBe(0)
    // Empty axes stay in the table the person edits, so an all-empty map is "no value", not "too few".
    const empty = { ...grid, values: [[null, null], [null, null]] }
    expect(documentIssues('heat_pump', writeCop(HEAT_PUMP_PROFILE, empty), empty).grids.cop?.map(item => item.code)).toEqual(['no_value'])
  })

  it('offer watt only where the capacity or the nominal power is known', () => {
    const known = rows.battery('bat', 'generic-lfp')
    expect(xScales('c_rate', known).map(scale => scale.unit)).toEqual(['watt', 'c_rate'])
    expect(xScales('c_rate', known)[0]?.factor).toBe(10000)
    expect(xScales('c_rate', { ...known, effective: { nominal_capacity_wh: null } }).map(scale => scale.unit)).toEqual(['c_rate'])
    expect(xScales('load', rows.inverter('inv', 'generic-hybrid')).map(scale => scale.unit)).toEqual(['watt', 'percent'])
    expect(limitScales({ units: { limit: 'W' } }, known).map(scale => scale.unit)).toEqual(['watt'])
  })

  it('take the fixed reference capacity of a profile for the watt values of the efficiencies, not for the limits', () => {
    const car = rows.battery('car', 'generic-ev', {}, 'electric_vehicle')
    expect(efficiencyCapacity(VEHICLE_STANDARD, car)).toBe(50000)
    expect(efficiencyCapacity(BATTERY_STANDARD, car)).toBe(10000)
    expect(efficiencyCapacity(undefined, { ...car, effective: { nominal_capacity_wh: null } })).toBeNull()
    expect(xScales('c_rate', car, VEHICLE_STANDARD)[0]).toMatchObject({ unit: 'watt', factor: 50000 })
    expect(xScales('c_rate', car, BATTERY_STANDARD)[0]).toMatchObject({ unit: 'watt', factor: 10000 })
    // Without the capacity of the device a fixed reference capacity still gives watt.
    expect(xScales('c_rate', { ...car, effective: {} }, VEHICLE_STANDARD).map(scale => scale.unit)).toEqual(['watt', 'c_rate'])
    expect(limitScales(VEHICLE_STANDARD, car)[0]).toMatchObject({ unit: 'watt', factor: 10000 })
    // A zero or invalid value does not count as a reference.
    expect(efficiencyCapacity({ ...VEHICLE_STANDARD, efficiency_reference_capacity_wh: 0 }, car)).toBe(10000)
  })

  it('accept the vehicle standard as it is: unidirectional limits of zero, a discharge curve from zero C and a two by two map', () => {
    expect(documentIssues('electric_vehicle', VEHICLE_STANDARD).count).toBe(0)
    const edited = writeCurve(VEHICLE_STANDARD, chargeCurve, readCurve(VEHICLE_STANDARD, chargeCurve)!.map(point => ({ ...point, y: 0.9 })))
    expect(edited['efficiency_reference_capacity_wh']).toBe(50000)
    expect(edited['discharge_limit_crate']).toEqual(VEHICLE_STANDARD['discharge_limit_crate'])
  })

  it('name the constant that replaces a curve, the curve of an inverter first', () => {
    const def = curveDefs('inverter')[0]!
    const row = rows.inverter('inv', 'generic-hybrid', { dc_to_ac_efficiency: 0.95, dc_to_ac_efficiency_curve: [[0.5, 0.9]] })
    expect(activeOverride(row, def)?.key).toBe('dc_to_ac_efficiency_curve')
    expect(activeOverride(rows.inverter('inv', 'generic-hybrid'), def)).toBeNull()
  })

  it('tell which curves a known efficiency belongs to: the efficiencies, not the derating, the constant and not the own curve', () => {
    expect(curveDefs('battery').map(singleKey)).toEqual(['charge_efficiency', 'discharge_efficiency'])
    expect(curveDefs('electric_vehicle').map(singleKey)).toEqual(['charge_efficiency', 'discharge_efficiency'])
    expect(curveDefs('inverter').map(singleKey)).toEqual(['dc_to_ac_efficiency', 'ac_to_dc_efficiency', null])
  })

  it('read the scale flag and the standby power of the packaged profiles of EOS main, and treat a document without them as an older EOS', () => {
    for (const name of ['generic-lfp', 'generic-ev']) expect(scalesCurves(packaged('battery', name))).toBe(true)
    expect(scalesCurves(packaged('battery', 'legacy-flat'))).toBe(false)
    expect(scalesCurves(BATTERY_STANDARD)).toBe(false)
    expect(scalesCurves(null)).toBe(false)
    const hybrid = packaged('inverter', 'generic-hybrid')
    expect(scalesCurves(hybrid)).toBe(true)
    expect(standbyPower(hybrid)).toBe(13)
    expect(standbyPower(packaged('inverter', 'legacy-flat'))).toBe(0)
    const { standby_power_w: _standby, ...older } = INVERTER_STANDARD
    expect([hasStandby(hybrid), hasStandby(older), standbyPower(older)]).toEqual([true, false, null])
  })

  it('refuse a negative standby power and keep the rest of the document when it changes', () => {
    const hybrid = packaged('inverter', 'generic-hybrid')
    expect(documentIssues('inverter', hybrid).standby).toBe(false)
    expect(documentIssues('inverter', withStandbyPower(hybrid, 0))).toMatchObject({ standby: false, count: 0 })
    expect(documentIssues('inverter', withStandbyPower(hybrid, -1))).toMatchObject({ standby: true, count: 1 })
    expect(documentIssues('inverter', { ...hybrid, standby_power_w: null })).toMatchObject({ standby: true })
    expect({ ...withStandbyPower(hybrid, 5), standby_power_w: 13 }).toEqual(hybrid)
    // A document without the field (an older EOS) has no such problem, and a battery never has one.
    const { standby_power_w: _gone, ...older } = hybrid
    expect(documentIssues('inverter', older).standby).toBe(false)
    expect(documentIssues('battery', BATTERY_STANDARD).standby).toBe(false)
  })
})
