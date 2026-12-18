/**
 * EOS plan of all devices on the overview (the last 3 h and the next 12 h, 24 h or 3 days), the grid
 * price on the same time axis, and the list of what happens next.
 */
import type { Host } from '@/types/host'
import type { DeviceSnapshot, ModeInterval } from '@/types/device'
import type { ForecastOverview, HeatZone, Point } from '@/types/forecasts'
import type { OverviewSnapshot, PlanEvent } from '@/types/overview'
import { consumerEnabled, vehicleName } from '@/utils/devicePage'
import { medianStep } from '@/utils/forecastGeometry'
import { isNumber, type Format } from '@/utils/format'
import type { StateLabels } from '@/utils/modes'

const HOUR = 3_600_000
const QUARTER = HOUR / 4
/** History shown before "now" in every range. */
export const PLAN_BEFORE = 3 * HOUR
/** Ranges in hours; a longer one is offered only while the plan reaches into it. */
export const PLAN_RANGES = [12, 24, 72] as const
export type PlanRange = (typeof PLAN_RANGES)[number]
/** What the plan shows unless the viewer chooses another range. */
export const PLAN_DEFAULT: PlanRange = 24
/** The backend draws the battery and car plan for 24 h; what lies beyond is a rough outlook. */
const OUTLOOK_FROM = 24 * HOUR

/** Look of a band section: quiet for the normal state, hatched for holding, coloured for actions. */
export type Tone = 'normal' | 'hold' | 'pv' | 'grid' | 'out' | 'car' | 'run' | 'heat' | 'actual' | 'none'

export interface BandSegment {
  readonly id: string
  readonly info: string
  readonly label: string
  readonly tone: Tone
  /** Share of the shown period, to show the label only where it fits. */
  readonly share: number
  readonly style: Readonly<Record<string, string>>
  /** Power bands: planned power as a block or measured power as a thin bar. */
  readonly part?: 'plan' | 'actual'
  /** Power bands: the block is still to come or running now. */
  readonly future?: boolean
}

export interface Band {
  readonly id: string
  readonly name: string
  /** Icon: battery, car, heat or the kind of an appliance. */
  readonly icon: string
  readonly href: string
  /** `mode`: sections named by what the device does; `power`: blocks as high as the planned power. */
  readonly kind: 'mode' | 'power'
  readonly segments: readonly BandSegment[]
  /** Measured power of the past (power bands only), as thin bars. */
  readonly actual: readonly BandSegment[]
}

export interface PriceCell {
  readonly id: string
  readonly info: string
  readonly estimated: boolean
  readonly style: Readonly<Record<string, string>>
}

export interface PriceStrip {
  readonly cells: readonly PriceCell[]
  /** The cheapest and the most expensive price of the shown slots. */
  readonly low: string
  readonly high: string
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

const parse = (stamp: unknown): number | null => {
  const value = typeof stamp === 'string' ? Date.parse(stamp) : NaN
  return Number.isFinite(value) ? value : null
}

/**
 * The intervals of a series of `[start, value]` points: each lasts until the next point, but at most one usual
 * step, so a gap in the series (a sensor that was away) is not filled with the value before it.
 */
function intervals<T>(points: readonly (readonly [number, T])[]): { start: number; end: number; value: T }[] {
  const sorted = points.filter(([time]) => Number.isFinite(time)).sort((a, b) => a[0] - b[0])
  const step = medianStep(sorted.map(([time]): Point => [time, 0]))
  return sorted.map(([start, value], index) => ({ start, end: Math.min(sorted[index + 1]?.[0] ?? Infinity, start + step), value }))
}

const EFFECT_TONES: Readonly<Record<string, Tone>> = { charge_pv: 'pv', charge_grid: 'grid', discharge: 'normal', hold: 'hold' }
const BATTERY_TONES: Readonly<Record<string, Tone>> = {
  SELF_CONSUMPTION: 'normal', PEAK_SHAVING: 'normal', IDLE: 'hold', NON_EXPORT: 'pv',
  FORCED_CHARGE: 'grid', GRID_SUPPORT_IMPORT: 'grid', FORCED_DISCHARGE: 'out', GRID_SUPPORT_EXPORT: 'out',
}
const CAR_CHARGING = new Set(['FORCED_CHARGE', 'GRID_SUPPORT_IMPORT', 'CHARGING'])
/** Hour steps of the time axis; the smallest one whose labels do not touch is used. */
const STEPS = [1, 2, 3, 4, 6, 12]
const TICK_PX = 48

export function createPlanOverview(host: Host, format: Format, states: StateLabels) {
  const { t } = host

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

  /** Name and look of a section; the backend decides what the device does. */
  function section(icon: string, row: ModeInterval): { readonly label: string; readonly detail: string; readonly tone: Tone } {
    if (!row.mode) return { label: t('timeline.no_data'), detail: t('timeline.no_data'), tone: 'none' }
    if (icon === 'battery') {
      const tone = BATTERY_TONES[row.mode] ?? 'normal'
      const { label, mode, detail } = states.interval(row)
      // Feeding in is more than covering the house, which the forecast effect alone cannot tell.
      if (!row.effect || tone === 'out') return { label: mode, detail: mode, tone }
      return { label, detail, tone: EFFECT_TONES[row.effect] ?? tone }
    }
    if (icon === 'car') {
      if (CAR_CHARGING.has(row.mode)) return { label: t('band.car_charging'), detail: t('band.car_charging'), tone: 'car' }
      if (row.mode === 'IDLE') return { label: t('band.car_waiting'), detail: t('band.car_waiting'), tone: 'normal' }
      const label = states.mode(row.mode)
      return { label, detail: label, tone: row.mode === 'DISCONNECTED' ? 'normal' : 'pv' }
    }
    const label = t(row.mode === 'RUN' ? 'band.running' : 'band.off')
    return { label, detail: label, tone: row.mode === 'RUN' ? 'run' : 'normal' }
  }

  function segmentsOf(device: string, name: string, icon: string, rows: readonly ModeInterval[], start: number, end: number): BandSegment[] {
    const parts: { from: number; to: number; kind: string; label: string; detail: string; tone: Tone }[] = []
    for (const row of rows) {
      const from = Math.max(start, row.start)
      const to = Math.min(end, row.end)
      if (to <= from) continue
      const part = section(icon, row)
      const last = parts.at(-1)
      // One section per state: neither the hourly split of the forecast nor "now" cuts it.
      if (last && last.to === from && last.label === part.label && last.tone === part.tone) {
        last.to = to
        last.kind = row.kind
        // The same effect can follow from different EOS modes; the details name them all.
        if (!last.detail.includes(part.detail)) last.detail += ` / ${part.detail}`
      } else parts.push({ from, to, kind: row.kind, ...part })
    }
    const span = end - start
    return parts.map(part => ({
      id: `${device}:${part.from}`,
      info: `${name} · ${t('timeline.interval', { kind: t(`timeline.${part.kind}`), start: format.whenDated(part.from), end: format.whenDated(part.to), mode: part.detail })}`,
      label: part.label,
      tone: part.tone,
      share: (part.to - part.from) / span,
      style: { '--start': String((part.from - start) / span), '--duration': String((part.to - part.from) / span) },
    }))
  }

  /** Full hours, the days they belong to and "now"; daylight saving changes keep the local hours. */
  function axisOf(start: number, end: number, now: number, width: number) {
    const span = end - start
    const at = (stamp: number) => `${((stamp - start) * 100 / span).toFixed(2)}%`
    const px = (stamp: number) => (stamp - start) * width / span
    const step = STEPS.find(hours => hours * HOUR * width / span >= TICK_PX) ?? 24
    const ticks: { left: string; label: string }[] = []
    const days: { left: string; label: string; first: boolean }[] = [{ left: '0%', label: dayName(start, now), first: true }]
    // Local full hours; some zones are offset by a quarter or half hour from UTC.
    const first = Math.ceil(start / QUARTER) * QUARTER
    const offset = [0, 1, 2, 3].find(index => format.minute(first + index * QUARTER) === 0) ?? 0
    for (let stamp = first + offset * QUARTER; stamp <= end; stamp += HOUR) {
      const hour = format.hour(stamp)
      if (hour === 0 && stamp > start) days.push({ left: at(stamp), label: dayName(stamp, now), first: false })
      // Midnight carries the day line and its name instead of an hour.
      if (hour === 0 || hour % step !== 0 || Math.abs(px(stamp) - px(now)) < TICK_PX || px(stamp) > width - TICK_PX / 2 || px(stamp) < TICK_PX / 2) continue
      ticks.push({ left: at(stamp), label: t('band.hour', { hour }) })
    }
    // A short rest of a day has no room for its name.
    const named = days.map((day, index) => {
      const next = days[index + 1]
      const room = (next ? parseFloat(next.left) : 100) - parseFloat(day.left)
      return { ...day, label: room * width / 100 >= TICK_PX * 1.5 ? day.label : '' }
    })
    return { ticks, days: named, now: at(now) }
  }
  /** The EOS mode name of a mode the forecast overview gives in lower case, e.g. `forced_charge`. */
  const eosMode = (mode: unknown): string | null => (typeof mode === 'string' && BATTERY_TONES[mode.toUpperCase()] ? mode.toUpperCase() : null)
  const clock = (stamp: number) => format.clock(new Date(stamp).toISOString())

  /** Planned intervals of a device that carry a mode. */
  const plannedRows = (rows: readonly ModeInterval[] | undefined) => (rows ?? []).filter(row => row.kind === 'plan' && row.mode)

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

  /** Where the battery plan of the forecast overview takes over: after the backend's plan, never before 24 h. */
  const outlookStart = (snapshot: OverviewSnapshot, now: number): number =>
    Math.max(now + OUTLOOK_FROM, ...(snapshot.mode_timeline?.battery ?? []).map(row => row.end))

  /** Heat zones with a plan, one per heat source (several zones of one source share its band). */
  function heatZones(snapshot: OverviewSnapshot, overview: ForecastOverview | null): HeatZone[] {
    if (!consumerEnabled(snapshot, 'heat')) return []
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
    // Without a storage there is no battery plan, however the forecast overview fills its modes.
    const storage = consumerEnabled(snapshot, 'battery')
    for (const row of [...(storage ? plannedRows(timeline?.battery) : []), ...plannedRows(timeline?.car)]) end = Math.max(end, row.end)
    if (storage) for (const row of outlookModes(overview, outlookStart(snapshot, now))) if (row.mode) end = Math.max(end, row.end)
    for (const zone of heatZones(snapshot, overview)) end = Math.max(end, intervals(zone.power_planned ?? []).at(-1)?.end ?? end)
    return end
  }

  /**
   * The ranges the plan reaches into. Without a plan beyond 12 hours there is nothing to choose and the plan
   * shows its usual 24 hours; a plan beyond 24 hours adds the 3 days.
   */
  function ranges(snapshot: OverviewSnapshot, now: number, overview: ForecastOverview | null): PlanRange[] {
    const end = reach(snapshot, now, overview)
    if (end <= now + 12 * HOUR) return []
    return end > now + OUTLOOK_FROM ? [...PLAN_RANGES] : PLAN_RANGES.filter(hours => hours <= 24)
  }

  /**
   * Grid price per slot: the plan's own slots first. The forecast overview fills in what they do not cover: the
   * hours already gone (the plan's slots start at "now") and everything beyond the plan.
   */
  function priceSlots(snapshot: OverviewSnapshot, overview: ForecastOverview | null): Slot[] {
    const estimatedFrom = overview?.price?.estimated_from
    const estimatedAt = (start: number) => isNumber(estimatedFrom) && start >= estimatedFrom
    const slots: Slot[] = []
    const rows = snapshot.forecast ?? []
    rows.forEach((row, index) => {
      const start = parse(row.time)
      const price = typeof row['price'] === 'number' && Number.isFinite(row['price']) ? row['price'] : null
      if (start === null || price === null) return
      const end = parse(row.end) ?? parse(rows[index + 1]?.time) ?? start + HOUR
      if (end > start) slots.push({ start, end, price, estimated: estimatedAt(start) })
    })
    const own = [...slots]
    const add = (points: readonly Point[] | null | undefined, estimated: (start: number) => boolean) => {
      for (const row of intervals(points ?? [])) {
        if (!isNumber(row.value)) continue
        const overlapping = own.filter(slot => row.start < slot.end && row.end > slot.start)
        // A slot of the overview that the plan covers only in part keeps the part before it.
        const end = overlapping.length ? Math.min(row.end, ...overlapping.map(slot => slot.start)) : row.end
        if (end > row.start) slots.push({ start: row.start, end, price: row.value, estimated: estimated(row.start) })
      }
    }
    add(overview?.price?.price, estimatedAt)
    add(overview?.price?.estimate_beyond_horizon, () => true)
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
    const span = win.end - win.start
    const cells = shown.map((slot): PriceCell => {
      const from = Math.max(slot.start, win.start)
      const to = Math.min(slot.end, win.end)
      return {
        id: `price:${slot.start}`,
        info: t('plan.price_info', { start: format.whenDated(slot.start), end: clock(slot.end), price: format.price(slot.price) }) + (slot.estimated ? ` · ${t('plan.price_estimated')}` : ''),
        estimated: slot.estimated,
        style: { '--start': String((from - win.start) / span), '--duration': String((to - from) / span), '--level': String(high > low ? (slot.price - low) / (high - low) : 0.5) },
      }
    })
    return { cells, low: format.price(low), high: format.price(high) }
  }

  /** A heat pump band: planned power as blocks, measured power of the past as thin bars. */
  function heatBand(zone: HeatZone, win: PlanWindow, slots: readonly Slot[], several: boolean): Band | null {
    const source = zone.source_id ?? zone.zone_id
    const id = `heat/${source}`
    const name = several ? t('plan.lane_heat_named', { name: source }) : t('plan.lane_heat')
    const span = win.end - win.start
    const maximum = Math.max(1, ...[...(zone.power_planned ?? []), ...(zone.power_measured ?? [])].map(([, watts]) => watts).filter(isNumber))
    const part = (kind: 'plan' | 'actual', start: number, end: number, watts: number): BandSegment => {
      const from = Math.max(start, win.start)
      const to = Math.min(end, win.end)
      const price = priceOver(slots, start, end)
      const info = [
        name,
        t(kind === 'plan' ? 'plan.heat_plan' : 'plan.heat_actual'),
        `${format.whenDated(start)} – ${clock(end)}`,
        `${host.decimal(watts, 0)} W`,
        `${host.decimal((watts * (end - start)) / HOUR / 1000, 2)} kWh`,
        price === null ? '' : format.price(price),
      ].filter(Boolean).join(' · ')
      return {
        id: `${id}:${kind}:${start}`,
        info,
        label: t(kind === 'plan' ? 'plan.heat_legend_plan' : 'plan.heat_legend_actual'),
        tone: kind === 'plan' ? 'heat' : 'actual',
        share: (to - from) / span,
        part: kind,
        // A block that is running now still belongs to the plan.
        future: kind === 'plan' && end > win.now,
        style: { '--start': String((from - win.start) / span), '--duration': String((to - from) / span), '--level': String(Math.min(1, watts / maximum)) },
      }
    }
    const within = <T extends { start: number; end: number }>(rows: readonly T[]) => rows.filter(row => row.end > win.start && row.start < win.end)
    const blocks = within(intervals(zone.power_planned ?? []))
    // A plan without power in the window is still a plan: the band shows that the heat pump stays off.
    if (!blocks.length) return null
    const segments = blocks.filter(row => isNumber(row.value) && row.value > 0).map(row => part('plan', row.start, row.end, row.value))
    // Measured power only counts where it has happened.
    const actual = within(intervals(zone.power_measured ?? []))
      .filter(row => row.start < win.now && isNumber(row.value) && row.value > 0)
      .map(row => part('actual', row.start, Math.min(row.end, win.now), row.value))
    return { id, name, icon: 'heat', href: '#heat', kind: 'power', segments, actual }
  }

  function dayName(stamp: number, now: number): string {
    const key = format.dayKey(stamp)
    if (key === format.dayKey(now)) return t('band.today')
    if (key === format.dayKey(now + 24 * HOUR)) return t('band.tomorrow')
    return key === format.dayKey(now - 24 * HOUR) ? t('band.yesterday') : format.date(stamp, { weekday: 'long' })
  }

  return {
    ranges,
    /**
     * "What happens when?": one band per device on a common time axis, the grid price above them.
     * `width` is the shown width of the bands in pixels, `hours` the range (see `ranges`). `overview` is the
     * forecast overview of EOS, which may arrive late: without it the bands show what the snapshot holds.
     * Null without any device to show.
     */
    bands(snapshot: OverviewSnapshot, now: number, width: number, hours: PlanRange = PLAN_DEFAULT, overview: ForecastOverview | null = null) {
      const start = now - PLAN_BEFORE
      // 12 h and 24 h are fixed; the 3 days end where the plan ends, but not before 24 h.
      const end = hours === 72 ? Math.min(now + hours * HOUR, Math.max(reach(snapshot, now, overview), now + OUTLOOK_FROM)) : now + hours * HOUR
      const win: PlanWindow = { start, end, now }
      const cars = consumerEnabled(snapshot, 'car')
        ? snapshot.vehicles?.length
          ? snapshot.vehicles.map(car => ({ id: `car/${car.id ?? ''}`, name: car.name || vehicleName(snapshot), href: `#car/${encodeURIComponent(car.id ?? '')}`, rows: (car as DeviceSnapshot).mode_timeline?.car }))
          : [{ id: 'car', name: vehicleName(snapshot), href: '#car', rows: snapshot.mode_timeline?.car }]
        : []
      const planned = (rows: readonly ModeInterval[] | undefined) => (rows ?? []).some(row => row.kind === 'plan' && row.mode && row.mode !== 'DISCONNECTED')
      const storage = consumerEnabled(snapshot, 'battery')
      const battery = storage ? snapshot.mode_timeline?.battery : undefined
      // The battery plan goes on with the forecast overview where the backend's plan ends.
      const batteryRows = [...(battery ?? []), ...(battery ? outlookModes(overview, outlookStart(snapshot, now)) : [])]
      const own = [
        ...(storage ? [{ id: 'battery', name: t('device.battery'), icon: 'battery', href: '#battery', rows: batteryRows }] : []),
        ...cars.map(car => ({ ...car, icon: 'car' })),
      ]
      const appliances = (snapshot.appliances ?? []).map(item => ({ id: `appliance/${item.id}`, name: item.name, icon: item.kind, href: '#appliances', rows: item.mode_timeline }))
      const modeBand = ({ rows, ...device }: { id: string; name: string; icon: string; href: string; rows: readonly ModeInterval[] | undefined }): Band =>
        ({ ...device, kind: 'mode', segments: segmentsOf(device.id, device.name, device.icon, rows ?? [], start, end), actual: [] })
      const slots = priceSlots(snapshot, overview)
      const zones = heatZones(snapshot, overview)
      const heat = zones.map(zone => heatBand(zone, win, slots, zones.length > 1)).filter((band): band is Band => band !== null)
      const valid = planned(battery) || cars.some(car => planned(car.rows)) || heat.length > 0
      const bands: Band[] = [
        ...own.map(modeBand).filter(band => band.segments.length),
        ...heat,
        ...appliances.map(modeBand).filter(band => band.segments.length),
      ]
      if (!bands.length || !valid && !snapshot.appliances?.length) return null
      const used = bands.flatMap(band => [...band.segments, ...band.actual])
      // All quiet states share one look and therefore one entry; missing data comes last.
      const legend = [...new Map(used.map(item => item.tone === 'normal' ? { tone: item.tone, label: t('band.normal') } : { tone: item.tone, label: item.label })
        .map(item => [`${item.tone}:${item.label}`, item])).values()].sort((a, b) => Number(a.tone === 'none') - Number(b.tone === 'none'))
      const price = priceStrip(slots, win)
      // Text of every tappable part by its id.
      const info = new Map<string, string>()
      for (const part of used) info.set(part.id, part.info)
      for (const cell of price?.cells ?? []) info.set(cell.id, cell.info)
      return {
        bands,
        price,
        legend,
        valid,
        info,
        axis: axisOf(start, end, now, width),
        /** Where the paler outlook part begins, when the range reaches that far. */
        outlook: end > now + OUTLOOK_FROM ? `${((now + OUTLOOK_FROM - start) * 100 / (end - start)).toFixed(2)}%` : null,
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
