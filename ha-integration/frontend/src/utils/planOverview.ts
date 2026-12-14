/** EOS plan of all devices on the overview (−3 h … +24 h) and the list of what happens next. */
import type { Host } from '@/types/host'
import type { DeviceSnapshot, ModeInterval } from '@/types/device'
import type { OverviewSnapshot, PlanEvent } from '@/types/overview'
import { consumerEnabled, vehicleName } from '@/utils/devicePage'
import { isNumber, type Format } from '@/utils/format'
import type { StateLabels } from '@/utils/modes'

const HOUR = 3_600_000
const QUARTER = HOUR / 4
export const PLAN_WINDOW = { before: 3 * HOUR, after: 24 * HOUR }

/** Look of a band section: quiet for the normal state, hatched for holding, coloured for actions. */
export type Tone = 'normal' | 'hold' | 'pv' | 'grid' | 'out' | 'car' | 'run' | 'none'

export interface BandSegment {
  readonly id: string
  readonly info: string
  readonly label: string
  readonly tone: Tone
  /** Share of the shown period, to show the label only where it fits. */
  readonly share: number
  readonly style: Readonly<Record<string, string>>
}

export interface Band {
  readonly id: string
  readonly name: string
  /** Icon: battery, car or the kind of an appliance. */
  readonly icon: string
  readonly href: string
  readonly segments: readonly BandSegment[]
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
  function dayName(stamp: number, now: number): string {
    const key = format.dayKey(stamp)
    if (key === format.dayKey(now)) return t('band.today')
    if (key === format.dayKey(now + 24 * HOUR)) return t('band.tomorrow')
    return key === format.dayKey(now - 24 * HOUR) ? t('band.yesterday') : format.date(stamp, { weekday: 'long' })
  }

  return {
    /**
     * "What happens when?": one band per device on a common time axis. `width` is the shown width
     * of the bands in pixels. Null without any device to show.
     */
    bands(snapshot: OverviewSnapshot, now: number, width: number) {
      const start = now - PLAN_WINDOW.before
      const end = now + PLAN_WINDOW.after
      const cars = consumerEnabled(snapshot, 'car')
        ? snapshot.vehicles?.length
          ? snapshot.vehicles.map(car => ({ id: `car/${car.id ?? ''}`, name: car.name || vehicleName(snapshot), href: `#car/${encodeURIComponent(car.id ?? '')}`, rows: (car as DeviceSnapshot).mode_timeline?.car }))
          : [{ id: 'car', name: vehicleName(snapshot), href: '#car', rows: snapshot.mode_timeline?.car }]
        : []
      const planned = (rows: readonly ModeInterval[] | undefined) => (rows ?? []).some(row => row.kind === 'plan' && row.mode && row.mode !== 'DISCONNECTED')
      const battery = snapshot.mode_timeline?.battery
      const devices = [
        { id: 'battery', name: t('device.battery'), icon: 'battery', href: '#battery', rows: battery },
        ...cars.map(car => ({ ...car, icon: 'car' })),
        ...(snapshot.appliances ?? []).map(item => ({ id: `appliance/${item.id}`, name: item.name, icon: item.kind, href: '#appliances', rows: item.mode_timeline })),
      ]
      const valid = planned(battery) || cars.some(car => planned(car.rows))
      const bands: Band[] = devices
        .map(({ rows, ...device }) => ({ ...device, segments: segmentsOf(device.id, device.name, device.icon, rows ?? [], start, end) }))
        .filter(band => band.segments.length)
      if (!bands.length || !valid && !snapshot.appliances?.length) return null
      const used = bands.flatMap(band => band.segments)
      // All quiet states share one look and therefore one entry; missing data comes last.
      const legend = [...new Map(used.map(item => item.tone === 'normal' ? { tone: item.tone, label: t('band.normal') } : { tone: item.tone, label: item.label })
        .map(item => [`${item.tone}:${item.label}`, item])).values()].sort((a, b) => Number(a.tone === 'none') - Number(b.tone === 'none'))
      return { bands, legend, valid, axis: axisOf(start, end, now, width) }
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
