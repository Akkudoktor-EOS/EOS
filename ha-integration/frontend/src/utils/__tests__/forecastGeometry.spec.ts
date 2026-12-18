import { describe, expect, it } from 'vitest'
import type { Point } from '@/types/forecasts'
import { areaPath, axisOf, bandPath, bars, dayStarts, HOUR, linePath, medianStep, modeSpans, sampleAt, splitRuns, stepPath } from '@/utils/forecastGeometry'

// One unit of x per hour and one unit of y per value keep the expected paths readable.
const x = (time: number) => time / HOUR
const y = (value: number) => value

describe('axisOf', () => {
  it('rounds the limits to the step and returns the ticks between them', () => {
    expect(axisOf(0, 2000)).toEqual({ min: 0, max: 2000, ticks: [0, 500, 1000, 1500, 2000] })
    expect(axisOf(10, 95)).toEqual({ min: 0, max: 100, ticks: [0, 50, 100] })
  })

  it('copes with a flat or an empty range', () => {
    expect(axisOf(5, 5).ticks.length).toBeGreaterThanOrEqual(2)
    expect(axisOf(Infinity, -Infinity)).toEqual({ min: 0, max: 1, ticks: [0, 1] })
  })
})

describe('paths', () => {
  const points: Point[] = [[0, 1], [HOUR, 2], [10 * HOUR, 3]]

  it('splits runs where samples are far apart and draws one line per run', () => {
    expect(splitRuns(points)).toEqual([[[0, 1], [HOUR, 2]], [[10 * HOUR, 3]]])
    expect(linePath(points, x, y)).toBe('M0.0 1.0L1.0 2.0M10.0 3.0')
  })

  it('holds each step value until the next sample and joins neighbours', () => {
    expect(stepPath([[0, 5], [HOUR, 7]], x, y, HOUR)).toBe('M0.0 5.0H1.0V7.0H2.0')
  })

  it('closes areas down to the base line and bands back along the lower limit', () => {
    expect(areaPath([[0, 2], [HOUR, 3]], x, y, 0)).toBe('M0.0 2.0L1.0 3.0L1.0 0.0L0.0 0.0Z')
    expect(bandPath([[0, 1, 4], [HOUR, 2, 5]], x, y)).toBe('M0.0 4.0L1.0 5.0L1.0 2.0L0.0 1.0Z')
  })

  it('draws a bar per sample from the base line to its value', () => {
    // The bar is one unit wide minus a unit of gap, but never thinner than one unit.
    expect(bars([[0, 3]], x, y, 0, HOUR)).toEqual([{ x: 0, y: 0, width: 1, height: 3 }])
  })
})

describe('time helpers', () => {
  const points: Point[] = [[0, 1], [HOUR, 2], [2 * HOUR, 3]]

  it('finds the sample whose interval holds a time', () => {
    expect(sampleAt(points, 1.5 * HOUR, HOUR)).toEqual([HOUR, 2])
    expect(sampleAt(points, 3 * HOUR, HOUR)).toBeNull()
    expect(sampleAt(points, -1, HOUR)).toBeNull()
  })

  it('takes the usual distance of samples as their step', () => {
    expect(medianStep(points)).toBe(HOUR)
    expect(medianStep([[0, 1]], 5)).toBe(5)
  })

  it('finds the first hour of every day', () => {
    const key = (stamp: number) => String(Math.floor(stamp / (24 * HOUR)))
    expect(dayStarts(0, 49 * HOUR, key)).toEqual([0, 24 * HOUR, 48 * HOUR])
  })

  it('merges neighbouring plan slots of a mode into one span', () => {
    const modes = [[0, 'a'], [HOUR, 'charge'], [2 * HOUR, 'charge'], [3 * HOUR, 'b'], [4 * HOUR, 'charge']] as const
    expect(modeSpans(modes, 'charge', HOUR)).toEqual([{ from: HOUR, to: 3 * HOUR }, { from: 4 * HOUR, to: 5 * HOUR }])
  })
})
