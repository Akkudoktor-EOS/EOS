/**
 * Chart models of the simulation comparison: the real home beside the simulated home without
 * control, per calendar slot. Every value comes from the backend (savings.compare); this only
 * turns them into SVG geometry.
 */
import type { SavingsCompare, SavingsTotal } from '@/types/usage'
import { isNumber } from '@/utils/format'
import type { Slot, Viewport } from '@/utils/usageCharts'

export type CompareBin = SavingsTotal & { readonly time: string; readonly cumulative_saving_eur?: number }

export interface CompareSeries {
  readonly label: string
  readonly color: string
  readonly value: (bin: CompareBin) => number | null
  /** Lines only: drawn dashed. */
  readonly dashed?: boolean
}

export interface CompareChartModel {
  readonly width: number
  readonly height: number
  readonly label: string
  readonly left: number
  readonly right: number
  readonly top: number
  readonly bottom: number
  readonly axis: readonly { readonly y: number; readonly label: string; readonly strong: boolean }[]
  /** Second axis on the right, e.g. a SoC in percent beside energy bars. */
  readonly axisRight?: readonly { readonly y: number; readonly label: string }[]
  readonly bars: readonly { readonly x: number; readonly y: number; readonly width: number; readonly height: number; readonly color: string }[]
  readonly lines: readonly { readonly points: string; readonly color: string; readonly dashed: boolean }[]
  readonly labels: readonly { readonly x: number; readonly y: number; readonly text: string }[]
  /** One hover target per slot with data, carrying its readout. */
  readonly hits: readonly { readonly x: number; readonly width: number; readonly tooltip: string }[]
}

const HEIGHT = 220
const LEFT = 48
const RIGHT = 12
const TOP = 14
const BOTTOM = 34
const RIGHT_AXIS = 44

export const COMPARE_COLORS = {
  real: 'var(--accent)',
  sim: 'color-mix(in srgb,var(--dim) 70%,transparent)',
  import: 'var(--grid)',
  importSim: 'color-mix(in srgb,var(--grid) 40%,transparent)',
  export: 'var(--solar)',
  exportSim: 'color-mix(in srgb,var(--solar) 40%,transparent)',
  battery: 'var(--battery)',
  car: 'var(--car)',
  carSim: 'color-mix(in srgb,var(--car) 40%,transparent)',
  saving: 'var(--ok)',
} as const

const chartWidth = (viewport: Viewport) => Math.max(280, Math.min(1000, viewport.width - 100))

/** The comparison of one bin, or null when the backend sent none. */
export const compareOf = (bin: CompareBin): SavingsCompare | null => bin.compare ?? null

export function createCompareCharts(decimal: (value: number, digits?: number) => string) {
  const frame = (viewport: Viewport, label: string) => {
    const width = chartWidth(viewport)
    return { width, height: HEIGHT, label, left: LEFT, right: RIGHT, top: TOP, bottom: BOTTOM }
  }
  const labelsOf = (slots: readonly Slot[], step: number, viewport: Viewport) => {
    const every = Math.max(1, Math.ceil(slots.length / (viewport.width < 600 ? 5 : 10)))
    return slots.flatMap((slot, index) => (index % every === 0 ? [{ x: LEFT + (index + 0.5) * step, y: HEIGHT - 10, text: slot.label }] : []))
  }
  const scale = (maximum: number, minimum: number) => {
    const span = maximum - minimum || 1
    const plot = HEIGHT - TOP - BOTTOM
    return (value: number) => TOP + ((maximum - value) / span) * plot
  }
  const ticks = (maximum: number, minimum: number, y: (value: number) => number, digits: number) => {
    const values = minimum < 0 ? [maximum, maximum / 2, 0, minimum / 2, minimum] : [maximum, maximum * 0.75, maximum / 2, maximum / 4, 0]
    return values
      .filter((value, index) => value === 0 || values.findIndex(other => Math.abs(y(other) - y(value)) < 14) === index)
      .map(value => ({ y: y(value), label: decimal(value, digits), strong: value === 0 && minimum < 0 }))
  }

  /**
   * Side-by-side bars per slot, one per series; negative values point downwards.
   * ``digits`` sets the axis precision.
   */
  function bars(label: string, bins: readonly CompareBin[], slots: readonly Slot[], series: readonly CompareSeries[],
    tooltip: (bin: CompareBin, slot: Slot) => string, viewport: Viewport, digits = 1): CompareChartModel | null {
    const rows = slots.map(slot => bins.find(bin => bin.time === slot.key))
    if (!rows.some(Boolean)) return null
    const values = rows.flatMap(row => (row ? series.map(item => item.value(row) ?? 0) : []))
    const maximum = Math.max(0.01, ...values)
    const minimum = Math.min(0, ...values)
    const y = scale(maximum, minimum)
    const base = frame(viewport, label)
    const step = (base.width - LEFT - RIGHT) / Math.max(1, slots.length)
    const width = Math.max(1, (step * 0.8) / series.length)
    return {
      ...base,
      axis: ticks(maximum, minimum, y, digits),
      bars: rows.flatMap((row, index) => (row
        ? series.map((item, part) => {
          const value = item.value(row) ?? 0
          const x = LEFT + index * step + step * 0.1 + part * width
          return { x, y: Math.min(y(0), y(value)), width: Math.max(1, width - 1), height: Math.abs(y(value) - y(0)), color: item.color }
        })
        : [])),
      lines: [],
      labels: labelsOf(slots, step, viewport),
      hits: rows.flatMap((row, index) => (row ? [{ x: LEFT + index * step, width: step, tooltip: tooltip(row, slots[index] as Slot) }] : [])),
    }
  }

  /**
   * Lines through the slot centres; a slot without a value breaks the line. ``range`` fixes the
   * axis, e.g. 0–100 % for a SoC.
   */
  function lines(label: string, bins: readonly CompareBin[], slots: readonly Slot[], series: readonly CompareSeries[],
    tooltip: (bin: CompareBin, slot: Slot) => string, viewport: Viewport, range?: readonly [number, number], digits = 1): CompareChartModel | null {
    const rows = slots.map(slot => bins.find(bin => bin.time === slot.key))
    const values = rows.flatMap(row => (row ? series.map(item => item.value(row)).filter(isNumber) : []))
    if (!values.length) return null
    const [minimum, maximum] = range ?? [Math.min(0, ...values), Math.max(0.01, ...values)]
    const y = scale(maximum, minimum)
    const base = frame(viewport, label)
    const step = (base.width - LEFT - RIGHT) / Math.max(1, slots.length)
    return {
      ...base,
      axis: ticks(maximum, minimum, y, digits),
      bars: [],
      lines: series.flatMap(item => {
        const parts: string[][] = [[]]
        rows.forEach((row, index) => {
          const value = row ? item.value(row) : null
          if (isNumber(value)) (parts.at(-1) as string[]).push(`${(LEFT + (index + 0.5) * step).toFixed(1)},${y(value).toFixed(1)}`)
          else if ((parts.at(-1) as string[]).length) parts.push([])
        })
        return parts.filter(points => points.length).map(points => ({
          // A single point becomes a short stroke so it stays visible.
          points: points.length === 1 ? `${points[0]} ${points[0]}` : points.join(' '),
          color: item.color,
          dashed: item.dashed === true,
        }))
      }),
      labels: labelsOf(slots, step, viewport),
      hits: rows.flatMap((row, index) => (row ? [{ x: LEFT + index * step, width: step, tooltip: tooltip(row, slots[index] as Slot) }] : [])),
    }
  }

  /**
   * Bars on the left axis with lines on a second axis on the right (``range``, e.g. 0–100 %),
   * such as the charged energy and the SoC of a vehicle.
   */
  function combo(label: string, bins: readonly CompareBin[], slots: readonly Slot[], barSeries: readonly CompareSeries[],
    lineSeries: readonly CompareSeries[], tooltip: (bin: CompareBin, slot: Slot) => string, viewport: Viewport,
    range: readonly [number, number] = [0, 100], digits = 1): CompareChartModel | null {
    const base = bars(label, bins, slots, barSeries, tooltip, viewport, digits)
    const right = lines(label, bins, slots, lineSeries, tooltip, viewport, range, 0)
    if (!base) return right
    if (!right) return base
    const y = scale(range[1], range[0])
    const width = base.width
    // Leave room for the right axis labels.
    const squeeze = (x: number) => LEFT + (x - LEFT) * (width - LEFT - RIGHT_AXIS) / (width - LEFT - RIGHT)
    return {
      ...base,
      right: RIGHT_AXIS,
      axisRight: [range[1], (range[0] + range[1]) / 2, range[0]].map(value => ({ y: y(value), label: `${decimal(value, 0)} %` })),
      bars: base.bars.map(bar => ({ ...bar, x: squeeze(bar.x), width: bar.width * (width - LEFT - RIGHT_AXIS) / (width - LEFT - RIGHT) })),
      lines: right.lines.map(line => ({ ...line, points: line.points.split(' ').map(point => {
        const [x, value] = point.split(',')
        return `${squeeze(Number(x)).toFixed(1)},${value}`
      }).join(' ') })),
      labels: base.labels.map(item => ({ ...item, x: squeeze(item.x) })),
      hits: base.hits.map(hit => ({ ...hit, x: squeeze(hit.x), width: hit.width * (width - LEFT - RIGHT_AXIS) / (width - LEFT - RIGHT) })),
    }
  }

  return { bars, lines, combo }
}
