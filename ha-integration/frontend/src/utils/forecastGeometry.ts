/**
 * Geometry of the forecast charts: axis ticks, paths and the value at a time. Pure functions;
 * the chart component only draws what they return.
 */
import type { Point } from '@/types/forecasts'

export const HOUR = 3_600_000
export const DAY = 24 * HOUR
/** Samples further apart than this are not joined by a line. */
export const GAP = 3 * HOUR

export type Scale = (value: number) => number
export type Band = readonly [number, number, number]

export interface Axis {
  readonly min: number
  readonly max: number
  readonly ticks: readonly number[]
}

const fixed = (value: number) => value.toFixed(1)

/** A 1, 2 or 5 times a power of ten for about `count` intervals over the range. */
function niceStep(range: number, count: number): number {
  const raw = range / count
  const power = 10 ** Math.floor(Math.log10(raw))
  const fraction = raw / power
  return (fraction <= 1 ? 1 : fraction <= 2 ? 2 : fraction <= 5 ? 5 : 10) * power
}

/** The axis around the values: round limits and about `count` ticks. */
export function axisOf(low: number, high: number, count = 4): Axis {
  if (!Number.isFinite(low) || !Number.isFinite(high)) return { min: 0, max: 1, ticks: [0, 1] }
  const span = high > low ? high - low : Math.max(Math.abs(high), 1)
  const step = niceStep(span, count)
  const min = Math.floor(low / step) * step
  const max = Math.max(Math.ceil(high / step) * step, min + step)
  const ticks: number[] = []
  for (let index = 0; min + index * step <= max + step / 2; index++) ticks.push(Number((min + index * step).toPrecision(12)))
  return { min: Number(min.toPrecision(12)), max: Number(max.toPrecision(12)), ticks }
}

/** Runs of consecutive rows, split where two neighbours are further apart than `gap`. */
export function splitRuns<T extends readonly [number, ...number[]]>(rows: readonly T[], gap: number = GAP): T[][] {
  const runs: T[][] = []
  for (const row of rows) {
    const run = runs[runs.length - 1]
    const last = run?.[run.length - 1]
    if (run && last && row[0] - last[0] <= gap) run.push(row)
    else runs.push([row])
  }
  return runs
}

/** One polyline per run of samples. */
export function linePath(points: readonly Point[], x: Scale, y: Scale, gap: number = GAP): string {
  return splitRuns(points, gap)
    .map(run => run.map(([time, value], index) => `${index === 0 ? 'M' : 'L'}${fixed(x(time))} ${fixed(y(value))}`).join(''))
    .join('')
}

/** Each value holds until the next sample (or `step` after the last one of a run). */
export function stepPath(points: readonly Point[], x: Scale, y: Scale, step: number, gap: number = GAP): string {
  let path = ''
  let cursor: number | null = null
  points.forEach(([time, value], index) => {
    const next = points[index + 1]?.[0]
    const end = next !== undefined && next - time <= gap ? next : time + step
    path += cursor === time ? `V${fixed(y(value))}H${fixed(x(end))}` : `M${fixed(x(time))} ${fixed(y(value))}H${fixed(x(end))}`
    cursor = end
  })
  return path
}

/** The area between the line and the base line `base` (a y coordinate), one shape per run. */
export function areaPath(points: readonly Point[], x: Scale, y: Scale, base: number, gap: number = GAP): string {
  return splitRuns(points, gap)
    .flatMap(run => {
      const first = run[0]
      const last = run[run.length - 1]
      if (!first || !last) return []
      const line = run.map(([time, value], index) => `${index === 0 ? 'M' : 'L'}${fixed(x(time))} ${fixed(y(value))}`).join('')
      return [`${line}L${fixed(x(last[0]))} ${fixed(base)}L${fixed(x(first[0]))} ${fixed(base)}Z`]
    })
    .join('')
}

/** The area between the lower and the upper limit of `[time, low, high]` rows, one shape per run. */
export function bandPath(rows: readonly Band[], x: Scale, y: Scale, gap: number = GAP): string {
  return splitRuns(rows, gap)
    .map(run => {
      const upper = run.map(([time, , high], index) => `${index === 0 ? 'M' : 'L'}${fixed(x(time))} ${fixed(y(high))}`).join('')
      const lower = [...run].reverse().map(([time, low]) => `L${fixed(x(time))} ${fixed(y(low))}`).join('')
      return `${upper}${lower}Z`
    })
    .join('')
}

export interface Bar {
  readonly x: number
  readonly y: number
  readonly width: number
  readonly height: number
}

/**
 * One bar per sample from the base line up (or down) to its value, `step` wide. The bars are one unit narrower
 * than their slot, or with `gap` (a share of the slot) leave that much room, so many thin bars stay apart.
 */
export function bars(points: readonly Point[], x: Scale, y: Scale, base: number, step: number, gap?: number): Bar[] {
  return points.map(([time, value]) => {
    const top = y(value)
    const slot = x(time + step) - x(time)
    return { x: x(time), y: Math.min(top, base), width: gap === undefined ? Math.max(slot - 1, 1) : Math.max(slot * (1 - gap), 0.05), height: Math.abs(base - top) }
  })
}

/** The usual distance of two neighbouring samples. */
export function medianStep(points: readonly Point[], fallback: number = HOUR): number {
  const steps: number[] = []
  for (let index = 1; index < points.length; index++) {
    const before = points[index - 1]?.[0]
    const time = points[index]?.[0]
    if (before !== undefined && time !== undefined && time > before) steps.push(time - before)
  }
  steps.sort((a, b) => a - b)
  return steps[Math.floor(steps.length / 2)] ?? fallback
}

/** The sample whose interval `[time, time + step)` holds `time`, or null. */
export function sampleAt(points: readonly Point[], time: number, step: number): Point | null {
  let low = 0
  let high = points.length - 1
  let found = -1
  while (low <= high) {
    const middle = (low + high) >> 1
    if ((points[middle]?.[0] ?? Infinity) <= time) {
      found = middle
      low = middle + 1
    } else high = middle - 1
  }
  const point = found >= 0 ? points[found] : undefined
  return point && time - point[0] < step ? point : null
}

/** Start times of the local days in `[start, end)`; a change of the day shows at an hour boundary. */
export function dayStarts(start: number, end: number, dayKey: (stamp: number) => string): number[] {
  const starts: number[] = []
  let previous = ''
  for (let stamp = start; stamp < end; stamp += HOUR) {
    const key = dayKey(stamp)
    if (key !== previous) starts.push(stamp)
    previous = key
  }
  return starts
}

export interface Span {
  readonly from: number
  readonly to: number
}

/** Merged time ranges of the plan slots that have this mode; a slot lasts until the next one. */
export function modeSpans(modes: readonly (readonly [number, string])[], mode: string, slot: number): Span[] {
  const spans: { from: number; to: number }[] = []
  modes.forEach(([time, value], index) => {
    if (value !== mode) return
    const next = modes[index + 1]?.[0]
    const to = next !== undefined && next - time <= 2 * slot ? next : time + slot
    const last = spans[spans.length - 1]
    if (last && last.to === time) last.to = to
    else spans.push({ from: time, to })
  })
  return spans
}

export type Level = 'low' | 'mid' | 'high'

export interface Limits {
  readonly low: number
  readonly high: number
}

/**
 * The two limits that split the values into thirds: values up to `low` are the lower third, values from `high` on
 * the upper third. Null when there are too few values or they do not differ.
 */
export function terciles(values: readonly number[]): Limits | null {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b)
  const first = sorted[0]
  const last = sorted[sorted.length - 1]
  if (sorted.length < 3 || first === undefined || last === undefined || last - first < 1e-9) return null
  const at = (share: number) => {
    const position = (sorted.length - 1) * share
    const index = Math.floor(position)
    const below = sorted[index] ?? first
    return below + ((sorted[index + 1] ?? below) - below) * (position - index)
  }
  return { low: at(1 / 3), high: at(2 / 3) }
}

export const levelOf = (value: number, limits: Limits): Level => (value <= limits.low ? 'low' : value >= limits.high ? 'high' : 'mid')

/**
 * The samples of each full hour as one sample with their mean; the time is the start of the hour. The hours are
 * counted from `origin` (a local midnight), so a zone with a 30 or 45 minute offset keeps its own hours.
 */
export function hourlyMeans(points: readonly Point[], origin = 0): Point[] {
  const hours = new Map<number, { sum: number; count: number }>()
  for (const [time, value] of points) {
    const hour = origin + Math.floor((time - origin) / HOUR) * HOUR
    const known = hours.get(hour)
    if (known) {
      known.sum += value
      known.count += 1
    } else hours.set(hour, { sum: value, count: 1 })
  }
  return [...hours.entries()].sort(([a], [b]) => a - b).map(([hour, { sum, count }]): Point => [hour, sum / count])
}

/** The highest or the lowest sample in `[from, to)`, the earliest one when several are equal; null without samples. */
export function extreme(points: readonly Point[], kind: 'max' | 'min', from = -Infinity, to = Infinity): Point | null {
  let found: Point | null = null
  for (const point of points) {
    if (point[0] < from || point[0] >= to) continue
    if (!found || (kind === 'max' ? point[1] > found[1] : point[1] < found[1])) found = point
  }
  return found
}

/**
 * Hour marks inside `[start, end)`, none on midnight (the day names stand there): every 3 hours up to 2 days,
 * every 6 up to 5 days, every 12 up to 8 days, and none for a longer window.
 */
export function hourTicks(start: number, end: number, hourOf: (stamp: number) => number): { time: number; hour: number }[] {
  const days = (end - start) / DAY
  const every = days <= 2 ? 3 : days <= 5 ? 6 : days <= 8 ? 12 : 0
  if (!every) return []
  const ticks: { time: number; hour: number }[] = []
  for (let stamp = start; stamp < end; stamp += HOUR) {
    const hour = hourOf(stamp)
    if (hour !== 0 && hour % every === 0) ticks.push({ time: stamp, hour })
  }
  return ticks
}

/** Time ranges joined where one ends at the start of the next. */
export function joinSpans(spans: readonly Span[]): Span[] {
  const joined: Span[] = []
  for (const span of [...spans].sort((a, b) => a.from - b.from)) {
    const last = joined[joined.length - 1]
    if (last && span.from <= last.to) joined[joined.length - 1] = { from: last.from, to: Math.max(last.to, span.to) }
    else joined.push({ ...span })
  }
  return joined
}
