/**
 * The cards of the overview tab: price, PV, consumption, battery, weather and heating, each with one plain
 * sentence, a chart with labelled axes, the highest and lowest value written at its mark, and the day totals.
 * EOS prepares the series; this only arranges and words them. A card exists only when EOS delivers its section.
 */
import type { BatteryEntry, BatterySection, DayEnergy, ForecastOverview, HeatZone, Point } from '@/types/forecasts'
import { isNumber } from '@/utils/format'
import {
  DAY,
  extreme,
  HOUR,
  hourlyMeans,
  joinSpans,
  levelOf,
  sampleAt,
  terciles,
  type Level,
  type Limits,
  type Span,
} from '@/utils/forecastGeometry'
import {
  chart,
  clip,
  COLOR,
  dayName,
  degrees,
  hourOf,
  modeSpansOf,
  present,
  series,
  slotOf,
  valueAt,
  windowOf,
  type ChartAxis,
  type ChartGuide,
  type ChartMark,
  type ChartSpan,
  type ChartSpec,
  type DayNote,
  type Labels,
  type TimeWindow,
} from '@/utils/forecastTabs'

export interface CardChip {
  readonly text: string
  /** The price level colours the chip. */
  readonly level: Level | null
}

export interface CardSpec {
  readonly id: string
  readonly title: string
  readonly chip: CardChip | null
  /** The key fact in one plain sentence. */
  readonly sentence: string | null
  readonly chart: ChartSpec
  /** The card takes the whole width, because it has many bars. */
  readonly wide: boolean
}

/** A round axis for a power: in kW from 1000 W on, so the lines read 1, 2, 3 kW. */
function powerAxis(...lists: readonly (readonly Point[] | null | undefined)[]): ChartAxis {
  let high = 0
  for (const points of lists) for (const [, value] of points ?? []) high = Math.max(high, Math.abs(value))
  return high >= 1000 ? { divisor: 1000, unit: 'kW' } : { divisor: 1, unit: 'W' }
}

/** The value rounded to `digits` decimals, without the "-0" that a small negative number would print. */
const clean = (value: number, digits: number): number => Math.round(value * 10 ** digits) / 10 ** digits || 0

/** A power as kW with up to two decimals below 10 kW (230 W is 0,23 kW), or as whole watts on a watt axis. */
const powerText = (l: Labels, axis: ChartAxis, value: number): string =>
  axis.divisor === 1000 ? `${l.decimal(clean(value / 1000, Math.abs(value) < 10000 ? 2 : 1), 2)} kW` : `${l.decimal(clean(value, 0), 0)} W`

/** Two values as a range; with a negative one the dash has spaces, so that it is not read as a minus sign. */
const range = (low: number, high: number, show: (value: number) => string): string =>
  low === high ? show(low) : low < 0 || high < 0 ? `${show(low)} – ${show(high)}` : `${show(low)}–${show(high)}`

/** "today", "tomorrow" or the weekday of the local day that `time` falls on. */
function dayOf(l: Labels, o: ForecastOverview, time: number): string {
  const key = l.format.dayKey(time)
  if (key === l.format.dayKey(o.today)) return l.t('forecasts.today')
  if (key === l.format.dayKey(o.today + DAY)) return l.t('forecasts.tomorrow')
  return l.format.date(time, { weekday: 'long' })
}

/** A mark at the highest or the lowest of the values from `from` on, written with its time. */
function mark(l: Labels, id: string, points: readonly Point[], kind: 'max' | 'min', from: number, text: (value: number) => string, color: string): ChartMark | null {
  const found = extreme(points, kind, from)
  if (!found) return null
  return { id, time: found[0], value: found[1], color, text: l.t('forecasts.mark_at', { value: text(found[1]), time: l.format.whenDated(found[0]) }) }
}

const chip = (text: string, level: Level | null = null): CardChip => ({ text, level })

/**
 * Day totals under the names of the days: the measured total for days gone, the forecast from today on. A day that
 * the forecast does not cover completely (the last one) has none, because its total would look like a full day's.
 */
function energyNotes(l: Labels, o: ForecastOverview, rows: readonly DayEnergy[], past: (day: ForecastOverview['days'][number]) => number | null | undefined): DayNote[] {
  const notes = new Map<string, DayNote>()
  const note = (day: number, kwh: number): void => {
    notes.set(l.format.dayKey(day), { day: l.format.dayKey(day), text: l.format.kwh(kwh), short: l.decimal(clean(kwh, 1), 1) })
  }
  for (const day of o.days) {
    const measured = past(day)
    if (isNumber(measured)) note(day.day, measured)
  }
  for (const row of rows) if (row.complete !== false) note(row.day, row.forecast_kwh)
  return [...notes.values()]
}

function priceCard(l: Labels, o: ForecastOverview, w: TimeWindow): CardSpec | null {
  const price = o.price
  if (!price) return null
  const { t, decimal, format } = l
  const hours = hourlyMeans([...clip(price.price, w), ...clip(price.estimate_beyond_horizon, w)], o.today)
  if (!hours.length) return null
  const ct = (value: number) => `${decimal(clean(value, 1), 1)} ct`
  const limits = terciles(hours.map(([, value]) => value))
  const names: Record<Level, string> = { low: t('forecasts.level_low'), mid: t('forecasts.level_mid'), high: t('forecasts.level_high') }
  const levels = limits
    ? {
        ...limits,
        labels: {
          low: t('forecasts.level_low_until', { value: ct(limits.low) }),
          mid: names.mid,
          high: t('forecasts.level_high_from', { value: ct(limits.high) }),
        },
      }
    : null
  const word = (value: number) => (limits ? names[levelOf(value, limits)] : '')
  const guides: ChartGuide[] = limits
    ? [
        { id: 'level-low', label: names.low, value: limits.low, text: ct(limits.low), color: 'var(--level-low)' },
        { id: 'level-high', label: names.high, value: limits.high, text: ct(limits.high), color: 'var(--level-high)' },
      ]
    : []
  const upcoming = hours.filter(([time]) => time + HOUR > o.generated_at)
  const lowest = extreme(upcoming, 'min')
  const highest = extreme(upcoming, 'max')
  // A price that does not change has no lowest and no highest point.
  const varies = lowest !== null && highest !== null && highest[1] !== lowest[1]
  const marks = varies
    ? present([
        mark(l, 'price-lowest', upcoming, 'min', -Infinity, ct, 'var(--level-low)'),
        mark(l, 'price-highest', upcoming, 'max', -Infinity, ct, 'var(--level-high)'),
      ])
    : []
  const estimatedFrom = price.estimated_from
  const spec = chart('card-price', t('forecasts.card_price'), {
    series: [series('price', t('forecasts.series_price'), COLOR.price, 'bars', hours, w, value => `${format.price(value)}${limits ? ` · ${word(value)}` : ''}`)],
    guides,
    levels,
    marks,
    axis: { divisor: 1, unit: 'ct' },
    zero: true,
    marker: isNumber(estimatedFrom) && estimatedFrom >= w.start && estimatedFrom < w.end ? { time: estimatedFrom, label: t('forecasts.estimated_from') } : null,
  })
  if (!spec) return null
  const now = isNumber(price.now) ? price.now : (sampleAt(hours, o.generated_at, HOUR)?.[1] ?? null)
  const level = now !== null && limits ? levelOf(now, limits) : null
  return {
    id: 'price',
    title: t('forecasts.card_price'),
    chip: now === null ? null : chip(level ? t('forecasts.chip_price', { value: ct(now), level: names[level] }) : t('forecasts.chip_now', { value: ct(now) }), level),
    sentence: cheapestSentence(l, o, upcoming, limits, ct),
    chart: spec,
    wide: true,
  }
}

/**
 * The cheapest stretch ahead: the hours around the lowest price that belong to the lower third (without levels,
 * the hours at the lowest price), within the local day of that price. Null when the price does not change.
 */
function cheapestSentence(l: Labels, o: ForecastOverview, upcoming: readonly Point[], limits: Limits | null, ct: (value: number) => string): string | null {
  const lowest = extreme(upcoming, 'min')
  const highest = extreme(upcoming, 'max')
  if (!lowest || !highest) return null
  if (highest[1] === lowest[1]) return l.t('forecasts.sentence_price_flat', { value: ct(lowest[1]) })
  const index = upcoming.findIndex(([time]) => time === lowest[0])
  const limit = limits ? limits.low : lowest[1]
  const day = l.format.dayKey(lowest[0])
  const cheap = (position: number) => {
    const point = upcoming[position]
    return point !== undefined && point[1] <= limit && l.format.dayKey(point[0]) === day
  }
  const contiguous = (from: number, to: number) => (upcoming[to]?.[0] ?? 0) - (upcoming[from]?.[0] ?? 0) === (to - from) * HOUR
  let first = index
  let last = index
  while (first > 0 && cheap(first - 1) && contiguous(first - 1, first)) first -= 1
  while (cheap(last + 1) && contiguous(last, last + 1)) last += 1
  const run = upcoming.slice(first, last + 1)
  const from = run[0]![0]
  const until = from + run.length * HOUR
  const values = run.map(([, value]) => clean(value, 0))
  return l.t('forecasts.sentence_price_cheapest', {
    day: dayOf(l, o, from),
    from: hourOf(l, from),
    to: hourOf(l, until) || 24,
    range: `${range(Math.min(...values), Math.max(...values), value => l.decimal(value, 0))} ct`,
  })
}

function energyCard(l: Labels, o: ForecastOverview, w: TimeWindow, kind: 'pv' | 'load'): CardSpec | null {
  const section = kind === 'pv' ? o.pv : o.load
  if (!section) return null
  const { t, format } = l
  const axis = powerAxis(section.forecast, section.measured)
  const text = (value: number) => powerText(l, axis, value)
  const forecast = clip(section.forecast, w)
  const area = kind === 'pv' ? 'area' : 'line'
  const spec = chart(`card-${kind}`, t(`forecasts.card_${kind}`), {
    series: [
      series(`${kind}-forecast`, t('forecasts.series_forecast'), kind === 'pv' ? COLOR.solar : COLOR.house, area, section.forecast, w, text),
      series(`${kind}-measured`, t('forecasts.series_measured'), COLOR.ink, 'line', section.measured, w, text),
    ],
    marks: present([mark(l, `${kind}-peak`, forecast, 'max', o.generated_at - HOUR, text, kind === 'pv' ? COLOR.solar : COLOR.house)]),
    notes: energyNotes(l, o, section.daily, day => (kind === 'pv' ? day.pv?.measured_kwh : day.load?.measured_kwh)),
    noteHint: t('forecasts.notes_kwh'),
    axis,
    zero: true,
  })
  if (!spec) return null
  // Only days the forecast covers completely are compared; the last one usually ends mid-day.
  const rows = section.daily.filter(row => row.day >= o.today && row.complete !== false)
  const best = rows.length > 1 ? rows.reduce((top, row) => (row.forecast_kwh > top.forecast_kwh ? row : top)) : null
  const now = valueAt(section.forecast, o.generated_at)
  return {
    id: kind,
    title: t(`forecasts.card_${kind}`),
    chip: now === null ? null : chip(t('forecasts.chip_now', { value: text(now) })),
    sentence: best
      ? t(`forecasts.sentence_${kind}_best`, { day: dayName(l, best.day, o.today), kwh: format.kwh(best.forecast_kwh) })
      : rows[0]
        ? t(`forecasts.sentence_${kind}_one`, { day: dayName(l, rows[0].day, o.today), kwh: format.kwh(rows[0].forecast_kwh) })
        : null,
    chart: spec,
    wide: false,
  }
}

/** Plan slots in which the charge level rises without the plan charging from the grid: the PV charges. */
function pvChargeSpans(entry: BatteryEntry, slot: number): Span[] {
  const planned = entry.planned ?? []
  const modes = entry.modes ?? []
  const modeAt = (time: number): string | null => {
    let found: string | null = null
    for (const [start, mode] of modes) {
      if (start > time) break
      found = mode
    }
    return found
  }
  const spans: Span[] = []
  planned.forEach(([time, soc], index) => {
    const next = planned[index + 1]
    if (!next || next[0] - time > 2 * slot || next[1] - soc < 0.05) return
    const mode = modeAt(time)
    // Slots that charge from the grid or discharge are named by their own segments.
    if (mode !== 'forced_charge' && mode !== 'forced_discharge' && !mode?.startsWith('grid_support')) spans.push({ from: time, to: next[0] })
  })
  return joinSpans(spans)
}

function batteryCard(l: Labels, o: ForecastOverview, w: TimeWindow, section: BatterySection, entry: BatteryEntry): CardSpec | null {
  const { t, decimal, format } = l
  const several = section.batteries.length > 1
  const title = several ? t('forecasts.card_battery_named', { name: entry.battery_id }) : t('forecasts.card_battery')
  const text = (value: number) => `${decimal(value, 0)} %`
  const pv = pvChargeSpans(entry, slotOf(section, entry))
  const spans: ChartSpan[] = [...modeSpansOf(l, section, entry), ...(pv.length ? [{ id: 'mode-pv', label: t('forecasts.mode_pv_charge'), color: COLOR.solar, spans: pv }] : [])]
  const planned = clip(entry.planned, w)
  const high = extreme(planned, 'max', o.generated_at - HOUR)
  const low = extreme(planned, 'min', o.generated_at - HOUR)
  const spec = chart(`card-battery-${entry.battery_id}`, title, {
    series: [
      series('soc-measured', t('forecasts.series_measured'), COLOR.ink, 'line', entry.measured, w, text),
      series('soc-planned', t('forecasts.series_planned'), COLOR.battery, 'line', entry.planned, w, text),
    ],
    spans,
    guides: isNumber(entry.min_soc) ? [{ id: 'soc-min', label: t('forecasts.guide_min'), value: entry.min_soc }] : [],
    // Only a clear rise or fall is worth a label.
    // The level now is in the chip, so a low that is only the start of the plan is not labelled again.
    marks: present([
      high && low && high[1] - low[1] >= 5 ? mark(l, 'soc-high', planned, 'max', o.generated_at - HOUR, text, COLOR.battery) : null,
      high && low && high[1] - low[1] >= 5 && low[0] > o.generated_at + HOUR ? mark(l, 'soc-low', planned, 'min', o.generated_at - HOUR, text, COLOR.battery) : null,
    ]),
    axis: { ticks: [0, 50, 100], divisor: 1, unit: '%' },
    zero: true,
  })
  if (!spec) return null
  // The next block in which the plan charges from the grid (the window EOS names would join several blocks).
  const block = spans.find(item => item.id === 'mode-charge')?.spans.find(item => item.to > o.generated_at)
  return {
    id: `battery-${entry.battery_id}`,
    title,
    chip: isNumber(entry.current) ? chip(t('forecasts.chip_now', { value: format.percentText(entry.current) })) : null,
    sentence: !entry.planned
      ? null
      : block
        ? t('forecasts.sentence_battery_grid', { from: format.whenDated(Math.max(block.from, o.generated_at)), until: format.whenDated(block.to) })
        : t('forecasts.sentence_battery_none'),
    chart: spec,
    wide: false,
  }
}

/** The lowest and the highest temperature ahead, and the daily range under each day. */
function weatherCard(l: Labels, o: ForecastOverview, w: TimeWindow): CardSpec | null {
  const weather = o.weather
  if (!weather) return null
  const { t, decimal, format } = l
  const text = degrees(l)
  const forecast = clip(weather.temperature_forecast, w)
  const perDay = new Map<string, { low: number; high: number }>()
  for (const [time, value] of forecast) {
    const key = format.dayKey(time)
    const known = perDay.get(key)
    perDay.set(key, known ? { low: Math.min(known.low, value), high: Math.max(known.high, value) } : { low: value, high: value })
  }
  const spec = chart('card-weather', t('forecasts.card_weather'), {
    series: [
      series('temp-forecast', t('forecasts.series_forecast'), COLOR.heat, 'line', weather.temperature_forecast, w, text),
      series('temp-measured', t('forecasts.series_measured'), COLOR.ink, 'line', weather.temperature_measured, w, text),
    ],
    marks: present([
      mark(l, 'temp-high', forecast, 'max', o.generated_at, text, COLOR.heat),
      mark(l, 'temp-low', forecast, 'min', o.generated_at, text, COLOR.heat),
    ]),
    notes: [...perDay.entries()].map(([day, span]) => {
      const low = decimal(clean(span.low, 0), 0)
      const high = decimal(clean(span.high, 0), 0)
      return { day, text: `${low} / ${high} °C`, short: `${low}/${high}` }
    }),
    noteHint: t('forecasts.notes_temp'),
    axis: { divisor: 1, unit: '°C' },
  })
  if (!spec) return null
  const coldest = extreme(forecast, 'min', o.generated_at)
  const warmest = extreme(forecast, 'max', o.generated_at)
  const now = valueAt(weather.temperature_forecast, o.generated_at)
  return {
    id: 'weather',
    title: t('forecasts.card_weather'),
    chip: now === null ? null : chip(t('forecasts.chip_now', { value: text(now) })),
    sentence: coldest && warmest ? t('forecasts.sentence_weather', { cold: format.whenDated(coldest[0]), min: text(coldest[1]), warm: format.whenDated(warmest[0]), max: text(warmest[1]) }) : null,
    chart: spec,
    wide: false,
  }
}

/** Whether the highest value from `from` on is above zero: a plan of only zeros has no peak worth a label. */
const peakAbove = (points: readonly Point[], from: number): boolean => (extreme(points, 'max', from)?.[1] ?? 0) > 0

function heatCard(l: Labels, o: ForecastOverview, w: TimeWindow, zone: HeatZone, several: boolean): CardSpec | null {
  const { t } = l
  const name = zone.source_id ?? zone.zone_id
  const title = several ? t('forecasts.card_heat_named', { name }) : t('forecasts.card_heat')
  const axis = powerAxis(zone.power_planned, zone.power_measured)
  const text = (value: number) => powerText(l, axis, value)
  const planned = clip(zone.power_planned, w)
  const spec = chart(`card-heat-${zone.zone_id}`, title, {
    series: [
      series('power-planned', t('forecasts.series_planned'), COLOR.heat, 'step', zone.power_planned, w, text),
      series('power-measured', t('forecasts.series_measured'), COLOR.ink, 'line', zone.power_measured, w, text),
    ],
    marks: present([peakAbove(planned, o.generated_at - HOUR) ? mark(l, 'heat-peak', planned, 'max', o.generated_at - HOUR, text, COLOR.heat) : null]),
    axis,
    zero: true,
  })
  if (!spec) return null
  const peak = extreme(planned, 'max', o.generated_at - HOUR)
  const now = valueAt(zone.power_planned, o.generated_at)
  return {
    id: `heat-${zone.zone_id}`,
    title,
    chip: now === null ? null : chip(t('forecasts.chip_now', { value: text(now) })),
    sentence: peak && peak[1] > 0 ? t('forecasts.sentence_heat', { power: text(peak[1]), when: l.format.whenDated(peak[0]) }) : null,
    chart: spec,
    wide: false,
  }
}

/** The cards of the overview in reading order; a section EOS does not deliver has none. */
export function cardsOf(l: Labels, o: ForecastOverview, back: number): CardSpec[] {
  const w = windowOf(o, back)
  const zones = o.heat?.zones ?? []
  return present([
    priceCard(l, o, w),
    energyCard(l, o, w, 'pv'),
    energyCard(l, o, w, 'load'),
    ...(o.battery?.batteries ?? []).map(entry => (o.battery ? batteryCard(l, o, w, o.battery, entry) : null)),
    weatherCard(l, o, w),
    ...zones.map(zone => heatCard(l, o, w, zone, zones.length > 1)),
  ])
}
