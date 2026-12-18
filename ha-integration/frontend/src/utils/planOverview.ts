/**
 * EOS plan of the overview: what the battery, the car and the heat pump do and when, the grid price
 * on the same time axis, and the list of what happens next.
 */
import type { Host } from '@/types/host'
import type { ModeInterval } from '@/types/device'
import type { ForecastOverview, HeatZone, Point } from '@/types/forecasts'
import type { OverviewSnapshot, PlanEvent } from '@/types/overview'
import { consumerEnabled, vehicleName } from '@/utils/devicePage'
import { medianStep } from '@/utils/forecastGeometry'
import { isNumber, type Format } from '@/utils/format'
import { MODES, type StateLabels } from '@/utils/modes'

const HOUR = 3_600_000
/** History shown before "now" in every range. */
export const PLAN_BEFORE = 3 * HOUR
/** Ranges in hours: 12 h always exists, a longer one only while the plan reaches into it. */
export const PLAN_RANGES = [12, 24, 72] as const
export type PlanRange = (typeof PLAN_RANGES)[number]
/** The backend draws the battery and car plan for 24 h; what lies beyond is a rough outlook. */
const OUTLOOK_FROM = 24 * HOUR

export interface TrackSegment {
  readonly id: string
  readonly info: string
  readonly label: string
  readonly color: string
  readonly future: boolean
  readonly style: Readonly<Record<string, string>>
}

export interface PlanLane {
  readonly id: string
  readonly title: string
  /** `mode`: intervals named by what the device does; `power`: blocks as high as the planned power. */
  readonly kind: 'mode' | 'power'
  readonly segments: readonly TrackSegment[]
  /** Measured power of the past part (power lanes only), as thin bars. */
  readonly actual: readonly TrackSegment[]
  /** Colour legend of the lane: label and colour token. */
  readonly legend: readonly (readonly [string, string])[]
}

export interface PriceCell {
  readonly id: string
  readonly info: string
  readonly estimated: boolean
  readonly style: Readonly<Record<string, string>>
}

export interface PriceStrip {
  readonly cells: readonly PriceCell[]
  readonly low: string
  readonly high: string
}

export interface PlanTick {
  readonly left: string
  readonly label: string
}

export interface PlanBoard {
  readonly price: PriceStrip | null
  readonly lanes: readonly PlanLane[]
  /** Colour legend of all lanes: label and colour token. */
  readonly legend: readonly (readonly [string, string])[]
  readonly now: string
  /** Where the lighter outlook part begins, when the range reaches that far. */
  readonly outlook: string | null
  readonly axis: readonly PlanTick[]
  /** Text of every tappable part by its id. */
  readonly info: ReadonlyMap<string, string>
}

interface PlanWindow {
  readonly start: number
  readonly end: number
  readonly now: number
}

interface Slot {
  readonly start: number
  readonly end: number
  readonly price: number
  readonly estimated: boolean
}

const span = (win: PlanWindow) => win.end - win.start
const share = (win: PlanWindow, stamp: number) => (stamp - win.start) / span(win)
const percent = (win: PlanWindow, stamp: number) => `${(share(win, stamp) * 100).toFixed(2)}%`
const colorOf = (mode: string | null) => (mode && MODES[mode] ? MODES[mode]![1] : 'edge')
const parse = (stamp: unknown): number | null => {
  const value = typeof stamp === 'string' ? Date.parse(stamp) : NaN
  return Number.isFinite(value) ? value : null
}

/** The EOS mode name of a mode the forecast overview gives in lower case, e.g. `forced_charge`. */
const eosMode = (mode: string): string | null => (MODES[mode.toUpperCase()] ? mode.toUpperCase() : null)

/** The intervals of a series of `[start, value]` points: each lasts until the next point or one step. */
function intervals<T>(points: readonly (readonly [number, T])[]): { start: number; end: number; value: T }[] {
  const step = medianStep(points.map(([time]): Point => [time, 0]))
  return points.map(([start, value], index) => ({ start, end: points[index + 1]?.[0] ?? start + step, value }))
}

export function createPlanOverview(host: Host, format: Format, states: StateLabels) {
  const { t } = host
  const clock = (stamp: number) => format.clock(new Date(stamp).toISOString())
  const dayClock = (stamp: number) => format.date(stamp, { weekday: 'short', hour: '2-digit', minute: '2-digit' })

  function eventText(event: PlanEvent, snapshot: OverviewSnapshot): string {
    const vehicle = event.vehicle_name ?? (snapshot.vehicle_name || t('node.car', { vehicle: vehicleName(snapshot) }))
    const soc = isNumber(event.soc) ? host.decimal(event.soc, 0) : '—'
    if (event.kind === 'battery_full') return t('plan_event.battery_full', { soc })
    if (event.kind === 'car_target') return t('plan_event.car_target', { vehicle, soc })
    if (event.device === 'battery') {
      // The backend derives what the battery does from the forecast; the EOS mode name alone can mislead at night.
      if (event.effect) return t(`plan_event.effect_${event.effect}`)
      const key = `plan_event.battery_${event.mode ?? ''}`
      return host.lookup(key) !== undefined ? t(key) : t('plan_event.battery', { mode: states.mode(event.mode) })
    }
    return t('plan_event.car', { vehicle, mode: states.mode(event.mode) })
  }

  /** Planned intervals of a device that carry a mode. */
  const planned = (rows: readonly ModeInterval[] | undefined) => (rows ?? []).filter(row => row.kind === 'plan' && row.mode)

  /** Battery plan of the forecast overview as intervals; they continue the backend's plan beyond 24 h. */
  function outlookModes(overview: ForecastOverview | null, from: number): ModeInterval[] {
    const modes = overview?.battery?.batteries.find(entry => (entry.modes?.length ?? 0) > 0)?.modes ?? []
    const rows: ModeInterval[] = []
    for (const row of intervals(modes)) {
      if (row.end <= from) continue
      const mode = eosMode(row.value)
      const last = rows.at(-1)
      // Hourly slots of the same mode are one stretch, so the rough outlook stays calm.
      if (last && last.mode === mode && last.end === row.start) rows[rows.length - 1] = { ...last, end: row.end }
      else rows.push({ start: Math.max(row.start, from), end: row.end, mode, kind: 'plan' })
    }
    return rows
  }

  /** Heat zones with a plan, one per heat source (several zones of one source share its lane). */
  function heatZones(overview: ForecastOverview | null): HeatZone[] {
    const bySource = new Map<string, HeatZone>()
    for (const zone of overview?.heat?.zones ?? []) {
      const key = zone.source_id ?? zone.zone_id
      if ((zone.power_planned?.length ?? 0) > 0 && !bySource.has(key)) bySource.set(key, zone)
    }
    return [...bySource.values()]
  }

  /** How far the plan reaches: the end of its last planned interval, at least `now`. */
  function reach(snapshot: OverviewSnapshot, now: number, overview: ForecastOverview | null): number {
    const timeline = snapshot.mode_timeline
    let end = now
    for (const row of [...planned(timeline?.battery), ...planned(timeline?.car)]) end = Math.max(end, row.end)
    for (const row of outlookModes(overview, now)) if (row.mode) end = Math.max(end, row.end)
    for (const zone of heatZones(overview)) {
      const blocks = intervals(zone.power_planned ?? [])
      end = Math.max(end, blocks.at(-1)?.end ?? end)
    }
    return end
  }

  /** The ranges the plan reaches into: 12 h always, 24 h and 3 days only when there is more to see. */
  function ranges(snapshot: OverviewSnapshot, now: number, overview: ForecastOverview | null): PlanRange[] {
    const end = reach(snapshot, now, overview)
    return PLAN_RANGES.filter((_, index) => index === 0 || end > now + PLAN_RANGES[index - 1]! * HOUR)
  }

  /** Grid price per slot: the plan's own slots first, the forecast overview for what lies beyond. */
  function priceSlots(snapshot: OverviewSnapshot, overview: ForecastOverview | null): Slot[] {
    const slots: Slot[] = []
    const rows = snapshot.forecast ?? []
    rows.forEach((row, index) => {
      const start = parse(row.time)
      const price = typeof row['price'] === 'number' && Number.isFinite(row['price']) ? row['price'] : null
      if (start === null || price === null) return
      const end = parse(row.end) ?? parse(rows[index + 1]?.time) ?? start + HOUR
      if (end > start) slots.push({ start, end, price, estimated: false })
    })
    const covered = slots.reduce((end, slot) => Math.max(end, slot.end), -Infinity)
    const beyond = (points: readonly Point[] | null | undefined) => {
      for (const row of intervals(points ?? [])) {
        if (row.start >= covered && isNumber(row.value)) slots.push({ start: row.start, end: row.end, price: row.value, estimated: true })
      }
    }
    const estimatedFrom = overview?.price?.estimated_from
    for (const row of intervals(overview?.price?.price ?? [])) {
      if (row.start >= covered && isNumber(row.value)) slots.push({ start: row.start, end: row.end, price: row.value, estimated: isNumber(estimatedFrom) && row.start >= estimatedFrom })
    }
    beyond(overview?.price?.estimate_beyond_horizon)
    return slots.sort((a, b) => a.start - b.start)
  }

  /** The mean price over an interval, weighted by how long each slot overlaps it. */
  function priceOver(slots: readonly Slot[], start: number, end: number): number | null {
    let sum = 0
    let duration = 0
    for (const slot of slots) {
      const overlap = Math.min(end, slot.end) - Math.max(start, slot.start)
      if (overlap > 0) {
        sum += slot.price * overlap
        duration += overlap
      }
    }
    return duration > 0 ? sum / duration : null
  }

  function priceStrip(slots: readonly Slot[], win: PlanWindow): PriceStrip | null {
    const shown = slots.filter(slot => slot.end > win.start && slot.start < win.end)
    if (!shown.length) return null
    const low = Math.min(...shown.map(slot => slot.price))
    const high = Math.max(...shown.map(slot => slot.price))
    const cells = shown.map((slot): PriceCell => {
      const start = Math.max(slot.start, win.start)
      const end = Math.min(slot.end, win.end)
      return {
        id: `price:${slot.start}`,
        info: t('plan.price_info', { start: format.whenDated(slot.start), end: clock(slot.end), price: format.price(slot.price) }) + (slot.estimated ? ` · ${t('plan.price_estimated')}` : ''),
        estimated: slot.estimated,
        style: { '--start': String(share(win, start)), '--duration': String((end - start) / span(win)), '--level': String(high > low ? (slot.price - low) / (high - low) : 0.5) },
      }
    })
    return { cells, low: format.price(low), high: format.price(high) }
  }

  /** A lane of intervals named by what the device does; null without a plan in the window. */
  function modeLane(id: string, title: string, rows: readonly ModeInterval[], win: PlanWindow): PlanLane | null {
    const shown = rows
      .map((row: ModeInterval) => ({ ...row, start: Math.max(win.start, row.start), end: Math.min(win.end, row.end) }))
      .filter(row => row.end > row.start)
    if (!shown.some(row => row.kind === 'plan' && row.mode)) return null
    const segments = shown.map((row): TrackSegment => {
      const { label, detail } = states.interval(row)
      const color = colorOf(row.mode)
      return {
        id: `${id}:${row.kind}:${row.start}`,
        info: t('timeline.interval', { kind: t(`timeline.${row.kind}`), start: format.whenDated(row.start), end: format.whenDated(row.end), mode: detail }),
        // Only a segment of a tenth of the window (1.5 h in the 12 h range) has room for its name.
        label: (row.end - row.start) / span(win) >= 0.1 - 1e-9 ? label : '',
        color,
        future: row.kind === 'plan',
        style: { '--start': String(share(win, row.start)), '--duration': String((row.end - row.start) / span(win)), '--mode': `var(--${color})` },
      }
    })
    const legend = [...new Map(shown.map((row): [string, string] => [row.mode ? states.mode(row.mode) : t('timeline.no_data'), colorOf(row.mode)])).entries()]
    return { id, title, kind: 'mode', segments, actual: [], legend }
  }

  /** A heat pump lane: planned power as blocks, measured power of the past as thin bars. */
  function heatLane(zone: HeatZone, win: PlanWindow, slots: readonly Slot[], several: boolean): PlanLane | null {
    const name = zone.source_id ?? zone.zone_id
    const id = `heat:${name}`
    const title = several ? t('plan.lane_heat_named', { name }) : t('plan.lane_heat')
    const maximum = Math.max(1, ...(zone.power_planned ?? []).map(([, watts]) => watts), ...(zone.power_measured ?? []).map(([, watts]) => watts))
    const text = (kind: string, start: number, end: number, watts: number, price: number | null) =>
      [
        title,
        kind,
        `${format.whenDated(start)} – ${clock(end)}`,
        `${host.decimal(watts, 0)} W`,
        `${host.decimal((watts * (end - start)) / HOUR / 1000, 2)} kWh`,
        price === null ? '' : format.price(price),
      ].filter(Boolean).join(' · ')
    const part = (kind: 'plan' | 'actual', start: number, end: number, watts: number): TrackSegment => {
      const from = Math.max(start, win.start)
      const to = Math.min(end, win.end)
      return {
        id: `${id}:${kind}:${start}`,
        info: text(t(kind === 'plan' ? 'plan.heat_plan' : 'plan.heat_actual'), start, end, watts, priceOver(slots, start, end)),
        label: '',
        color: kind === 'plan' ? 'heat' : 'ink',
        future: kind === 'plan' && start >= win.now,
        style: { '--start': String(share(win, from)), '--duration': String((to - from) / span(win)), '--level': String(Math.min(1, watts / maximum)), '--mode': `var(--${kind === 'plan' ? 'heat' : 'ink'})` },
      }
    }
    const within = <T extends { start: number; end: number }>(rows: readonly T[]) => rows.filter(row => row.end > win.start && row.start < win.end)
    const blocks = within(intervals(zone.power_planned ?? []))
    // A plan without power in the window is still a plan: the lane shows that the heat pump stays off.
    if (!blocks.length) return null
    const segments = blocks.filter(row => row.value > 0).map(row => part('plan', row.start, row.end, row.value))
    // Measured power only counts where it has happened.
    const actual = within(intervals(zone.power_measured ?? []))
      .filter(row => row.start < win.now && row.value > 0)
      .map(row => part('actual', row.start, Math.min(row.end, win.now), row.value))
    return { id, title, kind: 'power', segments, actual, legend: [[t('plan.heat_plan'), 'heat'], [t('plan.heat_actual'), 'ink']] }
  }

  function axis(win: PlanWindow, hours: PlanRange): PlanTick[] {
    const label = hours > 24 ? dayClock : clock
    const step = (hours > 24 ? 24 : 6) * HOUR
    // The start has no label of its own when "now" is so close to it that the two would overlap.
    const ticks: PlanTick[] = share(win, win.now) >= 0.08 ? [{ left: '0', label: label(win.start) }] : []
    ticks.push({ left: percent(win, win.now), label: t('chart.now') })
    for (let stamp = win.now + step; stamp < win.end - 0.08 * span(win); stamp += step) ticks.push({ left: percent(win, stamp), label: label(stamp) })
    ticks.push({ left: '100%', label: label(win.end) })
    return ticks
  }

  return {
    ranges,
    /** The plan of the chosen range, or null when no device has a plan. Only what exists is drawn. */
    board(snapshot: OverviewSnapshot, now: number, hours: PlanRange, overview: ForecastOverview | null): PlanBoard | null {
      const planEnd = reach(snapshot, now, overview)
      const shorter = hours === 24 ? 12 : 24
      // 12 h is always the full range; a longer one ends where the plan ends.
      const end = hours === 12 ? now + 12 * HOUR : Math.min(now + hours * HOUR, Math.max(planEnd, now + shorter * HOUR))
      const win: PlanWindow = { start: now - PLAN_BEFORE, end, now }
      const timeline = snapshot.mode_timeline
      const batteryRows = timeline?.battery ?? []
      const lanes: PlanLane[] = []
      const battery = modeLane('battery', t('device.battery'), [...batteryRows, ...outlookModes(overview, Math.max(now + OUTLOOK_FROM, batteryRows.reduce((last, row) => Math.max(last, row.end), 0)))], win)
      if (battery) lanes.push(battery)
      const carRows = consumerEnabled(snapshot, 'car') ? (timeline?.car ?? []) : []
      const car = modeLane('car', vehicleName(snapshot), carRows, win)
      if (car) lanes.push(car)
      const slots = priceSlots(snapshot, overview)
      const zones = heatZones(overview)
      for (const zone of zones) {
        const lane = heatLane(zone, win, slots, zones.length > 1)
        if (lane) lanes.push(lane)
      }
      if (!lanes.length) return null
      const legend = [...new Map(lanes.flatMap(lane => lane.legend)).entries()]
      const price = priceStrip(slots, win)
      const info = new Map<string, string>()
      for (const lane of lanes) for (const part of [...lane.segments, ...lane.actual]) info.set(part.id, part.info)
      for (const cell of price?.cells ?? []) info.set(cell.id, cell.info)
      return {
        price,
        lanes,
        legend,
        now: percent(win, now),
        outlook: end > now + OUTLOOK_FROM ? percent(win, now + OUTLOOK_FROM) : null,
        axis: axis(win, hours),
        info,
      }
    },
    /** Upcoming changes as everyday sentences with time, EOS mode and price. */
    events(snapshot: OverviewSnapshot) {
      return (snapshot.plan_events ?? []).map((event, index) => ({
        key: `${event.time}:${index}`,
        text: eventText(event, snapshot),
        detail: [event.effect ? t('plan_event.eos_mode', { mode: states.mode(event.mode) }) : '', isNumber(event.price_ct) ? t('plan_event.price', { price: format.price(event.price_ct) }) : ''].filter(Boolean).join(' · '),
        time: format.whenDated(event.time),
      }))
    },
  }
}

export type PlanOverview = ReturnType<typeof createPlanOverview>
