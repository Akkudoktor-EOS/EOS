import { describe, expect, it } from 'vitest'
import type { Point } from '@/types/forecasts'
import { areaPath, axisOf, bandPath, bars, dayStarts, extreme, HOUR, hourlyMeans, hourTicks, joinSpans, levelOf, linePath, medianStep, modeSpans, sampleAt, splitRuns, stepPath, terciles } from '@/utils/forecastGeometry'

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

  it('leaves a share of the slot between bars when asked to', () => {
    expect(bars([[0, 3]], x, y, 0, HOUR, 0.25)).toEqual([{ x: 0, y: 0, width: 0.75, height: 3 }])
  })
})

describe('levels', () => {
  it('splits the values into thirds with the limits between them', () => {
    const limits = terciles([1, 2, 3, 4, 5, 6, 7])
    expect(limits?.low).toBeCloseTo(3, 9)
    expect(limits?.high).toBeCloseTo(5, 9)
    expect([1, 3, 4, 5, 7].map(value => levelOf(value, limits!))).toEqual(['low', 'low', 'mid', 'high', 'high'])
  })

  it('interpolates between neighbours and ignores values that are not numbers', () => {
    const limits = terciles([Number.NaN, 0, 10, 20, 30])
    expect(limits?.low).toBeCloseTo(10, 9)
    expect(limits?.high).toBeCloseTo(20, 9)
    expect(terciles([0, 2, 4, 6])?.low).toBeCloseTo(2, 9)
  })

  it('has no limits for fewer than three values or values that do not differ', () => {
    expect(terciles([1, 2])).toBeNull()
    expect(terciles([5, 5, 5, 5])).toBeNull()
    expect(terciles([])).toBeNull()
  })
})

describe('hourlyMeans and extreme', () => {
  it('averages the samples of each hour and sorts the hours', () => {
    const points: Point[] = [[2 * HOUR + 1800_000, 6], [2 * HOUR, 4], [0, 1], [900_000, 3]]
    expect(hourlyMeans(points)).toEqual([[0, 2], [2 * HOUR, 5]])
  })

  it('counts the hours from the origin, so that a zone with a half hour offset keeps its own hours', () => {
    const origin = 30 * 60_000
    const points: Point[] = [[origin + 10 * 60_000, 1], [origin + 50 * 60_000, 3], [origin + HOUR + 5 * 60_000, 8]]
    expect(hourlyMeans(points, origin)).toEqual([[origin, 2], [origin + HOUR, 8]])
  })

  it('finds the highest or the lowest value in a range and the earliest of equal ones', () => {
    const points: Point[] = [[0, 2], [HOUR, 9], [2 * HOUR, 9], [3 * HOUR, 1]]
    expect(extreme(points, 'max')).toEqual([HOUR, 9])
    expect(extreme(points, 'min')).toEqual([3 * HOUR, 1])
    expect(extreme(points, 'max', 3 * HOUR)).toEqual([3 * HOUR, 1])
    expect(extreme(points, 'min', 0, HOUR)).toEqual([0, 2])
    expect(extreme([], 'max')).toBeNull()
    expect(extreme(points, 'max', 10 * HOUR)).toBeNull()
  })
})

describe('hourTicks and joinSpans', () => {
  const hourOf = (stamp: number) => (stamp / HOUR) % 24

  it('sets a mark every 3, 6 or 12 hours by the length of the window (up to 2, 5 and 8 days) and none at midnight', () => {
    const day = 24 * HOUR
    expect(hourTicks(0, 2 * day, hourOf).map(tick => tick.hour)).toEqual([3, 6, 9, 12, 15, 18, 21, 3, 6, 9, 12, 15, 18, 21])
    expect(hourTicks(0, 4 * day, hourOf).map(tick => tick.hour)).toEqual([6, 12, 18, 6, 12, 18, 6, 12, 18, 6, 12, 18])
    expect(hourTicks(0, 6 * day, hourOf).map(tick => tick.hour)).toEqual([12, 12, 12, 12, 12, 12])
    expect(hourTicks(0, 8 * day, hourOf)).toHaveLength(8)
    expect(hourTicks(0, 9 * day, hourOf)).toEqual([])
  })

  it('joins ranges that touch or overlap and keeps the gaps', () => {
    expect(joinSpans([{ from: 5, to: 6 }, { from: 0, to: 2 }, { from: 2, to: 3 }, { from: 1, to: 2 }])).toEqual([{ from: 0, to: 3 }, { from: 5, to: 6 }])
    expect(joinSpans([])).toEqual([])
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
