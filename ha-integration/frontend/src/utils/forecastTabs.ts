/**
 * The tabs of the Forecasts page: which sections EOS has data for and what each tab shows (key
 * figures, charts, tables). EOS prepares every value; this only arranges and formats them.
 */
import type { FormatDecimal, Translate } from '@/types/host'
import type {
  Absence,
  Accuracy,
  BatteryEntry,
  BatterySection,
  DayComparison,
  DayEnergy,
  DayEnergyComparison,
  ForecastNote,
  ForecastOverview,
  HeatAbsences,
  HeatSection,
  LoadSection,
  Point,
  PriceDay,
  PriceSection,
  PvLearning,
  PvSection,
  WeatherSection,
} from '@/types/forecasts'
import { isNumber, type Format } from '@/utils/format'
import { DAY, medianStep, modeSpans, sampleAt, type Band, type Level, type Limits, type Span } from '@/utils/forecastGeometry'

export const TAB_KEYS = ['overview', 'pv', 'load', 'price', 'battery', 'weather', 'heat'] as const
export type TabKey = (typeof TAB_KEYS)[number]

/** What the builders read from the panel. */
export interface Labels {
  readonly t: Translate
  readonly decimal: FormatDecimal
  readonly format: Format
  /** Text of a key, or undefined when the language pack has none (state codes of the backend). */
  readonly lookup: (key: string) => string | undefined
}

export type SeriesKind = 'line' | 'step' | 'area' | 'bars'

export interface ChartSeries {
  readonly id: string
  readonly label: string
  /** CSS colour, a variable of the panel. */
  readonly color: string
  readonly kind: SeriesKind
  readonly dashed: boolean
  readonly points: readonly Point[]
  /** The value with its unit, as the tooltip shows it. */
  readonly text: (value: number) => string
}

export interface ChartBand {
  readonly id: string
  readonly label: string
  readonly color: string
  readonly opacity: number
  readonly rows: readonly Band[]
}

export interface ChartSpan {
  readonly id: string
  readonly label: string
  readonly color: string
  readonly spans: readonly Span[]
}

export interface ChartGuide {
  readonly id: string
  readonly label: string
  readonly value: number
  /** Written at the value axis in the colour of the line, e.g. "24 ct"; the line is then drawn dashed in that colour. */
  readonly text?: string
  readonly color?: string
}

/** The value axis of a card: a few labelled grid lines with their unit. */
export interface ChartAxis {
  /** Fixed grid lines, e.g. 0, 50 and 100 for a charge level; otherwise two or three round lines around the values. */
  readonly ticks?: readonly number[]
  /** The values are divided by this before they are written. */
  readonly divisor: number
  readonly unit: string
}

/** A value written directly at its mark in the chart, e.g. "2,9 kW um 12:15". */
export interface ChartMark {
  readonly id: string
  readonly time: number
  readonly value: number
  readonly text: string
  readonly color: string
}

/** The limits of the lower and the upper third of the bars and how the levels are named. */
export interface ChartLevels extends Limits {
  readonly labels: Readonly<Record<Level, string>>
}

/** The total or the range of a local day, written under the name of the day. */
export interface DayNote {
  /** The local day as `format.dayKey` gives it. */
  readonly day: string
  readonly text: string
  /** The same without its unit, for a narrow day column. */
  readonly short: string
}

export interface ChartMarker {
  readonly time: number
  readonly label: string
}

export interface ChartSpec {
  readonly id: string
  readonly title: string
  readonly series: readonly ChartSeries[]
  readonly bands: readonly ChartBand[]
  readonly spans: readonly ChartSpan[]
  readonly guides: readonly ChartGuide[]
  /** The axis includes zero, e.g. for power and energy. */
  readonly zero: boolean
  readonly marker: ChartMarker | null
  /** Set for the cards of the overview: units at the value axis, hour marks and the marks below. */
  readonly axis: ChartAxis | null
  readonly marks: readonly ChartMark[]
  /** Bars are coloured by these levels (price: lower, middle and upper third); null colours them all alike. */
  readonly levels: ChartLevels | null
  readonly notes: readonly DayNote[]
  /** Says what the notes under the days are, where a narrow chart leaves out their unit. */
  readonly noteHint: string | null
}

export interface Kpi {
  readonly id: string
  readonly label: string
  readonly value: string
  readonly note: string | null
}

export interface TableSpec {
  readonly id: string
  readonly title: string
  readonly head: readonly string[]
  readonly rows: readonly (readonly string[])[]
  readonly note: string | null
}

export interface HeatCell {
  readonly time: number
  /** The price rounded to whole cents. */
  readonly text: string
  /** Time and price in full, for the tooltip and screen readers. */
  readonly label: string
  /** 0 for the cheapest, 1 for the dearest hour shown. */
  readonly level: number
  readonly cheapest: boolean
  readonly estimated: boolean
}

export interface HeatRow {
  readonly key: string
  readonly label: string
  /** One cell per local hour 0–23; null where the price is unknown. */
  readonly cells: readonly (HeatCell | null)[]
}

export interface PriceHeat {
  readonly rows: readonly HeatRow[]
  readonly low: string
  readonly high: string
}

export interface TabModel {
  readonly key: TabKey
  readonly kpis: readonly Kpi[]
  readonly charts: readonly ChartSpec[]
  readonly tables: readonly TableSpec[]
  readonly heat: PriceHeat | null
  /** One line each for what is missing or off in this section, in the language of the panel. */
  readonly hints: readonly string[]
}

/** What a tab builder returns; `buildTab` adds the hints. */
type TabBody = Omit<TabModel, 'hints'>

export interface TabEntry {
  readonly key: TabKey
  /** EOS delivers nothing for it: the button is greyed out and the tab says why. */
  readonly empty: boolean
}

export interface TimeWindow {
  readonly start: number
  readonly end: number
}

export const COLOR = {
  solar: 'var(--solar)',
  house: 'var(--house)',
  price: 'var(--car)',
  battery: 'var(--battery)',
  heat: 'var(--heat)',
  grid: 'var(--grid)',
  ink: 'var(--ink)',
  dim: 'var(--dim)',
  accent: 'var(--accent)',
} as const

export const present = <T>(items: readonly (T | null)[]): T[] => items.filter((item): item is T => item !== null)
export const clip = (points: readonly Point[] | null | undefined, window: TimeWindow): Point[] =>
  (points ?? []).filter(([time]) => time >= window.start && time < window.end)
const kpi = (id: string, label: string, value: string, note: string | null = null): Kpi => ({ id, label, value, note })
/** The value valid at `time`: that of the last sample at or before it. */
export const valueAt = (points: readonly Point[] | null | undefined, time: number): number | null => sampleAt(points ?? [], time, Infinity)?.[1] ?? null

export function signed(decimal: FormatDecimal, value: number, digits = 0): string {
  const rounded = Number(value.toFixed(digits))
  return `${rounded > 0 ? '+' : rounded < 0 ? '−' : ''}${decimal(Math.abs(rounded), digits)}`
}

/** Today and tomorrow by name, other days by weekday. */
export function dayName(l: Labels, stamp: number, today: number): string {
  const offset = Math.round((stamp - today) / DAY)
  return offset === 0 ? l.t('forecasts.today') : offset === 1 ? l.t('forecasts.tomorrow') : l.format.date(stamp, { weekday: 'long' })
}

export const shortDay = (l: Labels, stamp: number) => l.format.date(stamp, { weekday: 'short', day: 'numeric', month: 'numeric' })
export const clock = (l: Labels, stamp: number) => l.format.date(stamp, { hour: '2-digit', minute: '2-digit' })

export function chart(
  id: string,
  title: string,
  parts: {
    readonly series: readonly (ChartSeries | null)[]
    readonly bands?: readonly ChartBand[]
    readonly spans?: readonly ChartSpan[]
    readonly guides?: readonly ChartGuide[]
    readonly zero?: boolean
    readonly marker?: ChartMarker | null
    readonly axis?: ChartAxis | null
    readonly marks?: readonly ChartMark[]
    readonly levels?: ChartLevels | null
    readonly notes?: readonly DayNote[]
    readonly noteHint?: string | null
  },
): ChartSpec | null {
  const series = present(parts.series)
  if (!series.length) return null
  return {
    id,
    title,
    series,
    bands: parts.bands ?? [],
    spans: parts.spans ?? [],
    guides: parts.guides ?? [],
    zero: parts.zero ?? false,
    marker: parts.marker ?? null,
    axis: parts.axis ?? null,
    marks: parts.marks ?? [],
    levels: parts.levels ?? null,
    notes: parts.notes ?? [],
    noteHint: parts.noteHint ?? null,
  }
}

export function series(
  id: string,
  label: string,
  color: string,
  kind: SeriesKind,
  points: readonly Point[] | null | undefined,
  window: TimeWindow,
  text: (value: number) => string,
  dashed = false,
): ChartSeries | null {
  const clipped = clip(points, window)
  return clipped.length ? { id, label, color, kind, dashed, points: clipped, text } : null
}

function accuracyKpi(l: Labels, id: string, accuracy: Accuracy | null | undefined, unit: string, digits: number): Kpi | null {
  if (!accuracy) return null
  return kpi(
    id,
    l.t('forecasts.accuracy'),
    l.t('forecasts.accuracy_value', { error: `${l.decimal(accuracy.mean_abs_error, digits)} ${unit}` }),
    l.t('forecasts.accuracy_note', { bias: `${signed(l.decimal, accuracy.bias, digits)} ${unit}`, hours: accuracy.samples }),
  )
}

/** Energy of the first three days from today on. */
function dayKpis(l: Labels, o: ForecastOverview, key: string, rows: readonly DayEnergy[], withLearning: boolean): Kpi[] {
  return rows.slice(0, 3).map(row => {
    const notes = present([
      row.complete ? null : l.t('forecasts.incomplete'),
      withLearning && isNumber(row.without_learning_kwh) ? l.t('forecasts.without_learning', { value: l.format.kwh(row.without_learning_kwh) }) : null,
    ])
    return kpi(`${key}-${row.day}`, l.t(key, { day: dayName(l, row.day, o.today) }), l.format.kwh(row.forecast_kwh), notes.join(' · ') || null)
  })
}

function dayTable(l: Labels, id: string, title: string, rows: readonly DayEnergy[], withLearning: boolean): TableSpec | null {
  if (!rows.length) return null
  const learning = withLearning && rows.some(row => isNumber(row.without_learning_kwh))
  return {
    id,
    title,
    head: [l.t('forecasts.col_day'), l.t('forecasts.col_forecast'), ...(learning ? [l.t('forecasts.col_without_learning')] : [])],
    rows: rows.map(row => [shortDay(l, row.day), l.format.kwh(row.forecast_kwh), ...(learning ? [l.format.kwh(row.without_learning_kwh)] : [])]),
    note: rows.some(row => !row.complete) ? l.t('forecasts.incomplete_note') : null,
  }
}

function comparisonTable(
  l: Labels,
  o: ForecastOverview,
  id: string,
  title: string,
  pick: (day: DayComparison) => DayEnergyComparison | null | undefined,
): TableSpec | null {
  const rows = o.days.flatMap(day => {
    const part = pick(day)
    return part
      ? [[shortDay(l, day.day), l.format.kwh(part.forecast_kwh), l.format.kwh(part.measured_kwh), `${signed(l.decimal, part.bias_w)} W`, `${l.decimal(part.mean_abs_error_w, 0)} W`]]
      : []
  })
  if (!rows.length) return null
  return {
    id,
    title,
    head: [l.t('forecasts.col_day'), l.t('forecasts.col_forecast'), l.t('forecasts.col_measured'), l.t('forecasts.col_bias'), l.t('forecasts.col_error')],
    rows: rows.reverse(),
    note: l.t('forecasts.comparison_note'),
  }
}

export const watt = (l: Labels) => (value: number) => `${l.decimal(value, 0)} W`
export const percent = (l: Labels) => (value: number) => `${l.decimal(value, 0)} %`
export const degrees = (l: Labels) => (value: number) => `${l.decimal(value, 1)} °C`

function learningState(l: Labels, learning: PvLearning): string {
  return l.lookup(`forecasts.learning_${learning.state}`) ?? learning.message ?? learning.state
}

function pvTab(l: Labels, o: ForecastOverview, pv: PvSection, w: TimeWindow): TabBody {
  const { t, decimal, format } = l
  const learning = pv.learning ?? null
  const trained = learning && isNumber(learning.training_days) && isNumber(learning.minimum_training_days)
  const kpis = present([
    ...dayKpis(l, o, 'forecasts.pv_forecast', pv.daily, true),
    isNumber(pv.measured_today_kwh) ? kpi('pv-measured', t('forecasts.pv_measured_today'), format.kwh(pv.measured_today_kwh)) : null,
    accuracyKpi(l, 'pv-accuracy', pv.accuracy, 'W', 0),
    learning
      ? kpi(
          'pv-learning',
          t('forecasts.learning'),
          learningState(l, learning),
          trained ? t('forecasts.learning_days', { days: decimal(learning.training_days ?? 0, 0), minimum: learning.minimum_training_days ?? 0 }) : null,
        )
      : null,
  ])
  const text = watt(l)
  const factors: TableSpec | null = learning?.factors.length
    ? {
        id: 'pv-factors',
        title: t('forecasts.factors_title'),
        head: [t('forecasts.col_string'), t('forecasts.col_factor'), t('forecasts.col_training_days'), ''],
        rows: learning.factors.map(f => [f.name, decimal(f.gain, 2), isNumber(f.days) ? decimal(f.days, 0) : '—', f.curtailed ? t('forecasts.curtailed') : '']),
        note: t('forecasts.factors_note'),
      }
    : null
  const leads: TableSpec | null = learning?.leads.length
    ? {
        id: 'pv-leads',
        title: t('forecasts.leads_title'),
        head: [t('forecasts.col_lead'), t('forecasts.col_without_learning'), t('forecasts.col_with_learning')],
        rows: learning.leads.map(row => [
          t('forecasts.lead_hours', { hours: decimal(row.lead_minutes / 60, row.lead_minutes % 60 === 0 ? 0 : 1) }),
          isNumber(row.without_learning_w) ? `${decimal(row.without_learning_w, 0)} W` : '—',
          isNumber(row.with_learning_w) ? `${decimal(row.with_learning_w, 0)} W` : '—',
        ]),
        note: learning.metrics_window_days ? t('forecasts.leads_note', { days: learning.metrics_window_days }) : null,
      }
    : null
  return {
    key: 'pv',
    kpis,
    charts: present([
      chart('pv-power', t('forecasts.chart_pv'), {
        series: [
          series('pv-forecast', t('forecasts.series_forecast'), COLOR.solar, 'area', pv.forecast, w, text),
          series('pv-raw', t('forecasts.series_without_learning'), COLOR.dim, 'line', pv.forecast_without_learning, w, text, true),
          series('pv-measured', t('forecasts.series_measured'), COLOR.ink, 'line', pv.measured, w, text),
        ],
        zero: true,
      }),
    ]),
    tables: present([
      dayTable(l, 'pv-days', t('forecasts.table_days'), pv.daily, true),
      comparisonTable(l, o, 'pv-past', t('forecasts.table_past'), day => day.pv),
      factors,
      leads,
    ]),
    heat: null,
  }
}

function loadTab(l: Labels, o: ForecastOverview, load: LoadSection, w: TimeWindow): TabBody {
  const { t, format } = l
  const text = watt(l)
  const band: ChartBand | null = load.band?.length
    ? { id: 'load-band', label: t('forecasts.series_band'), color: COLOR.house, opacity: 0.18, rows: load.band.filter(([time]) => time >= w.start && time < w.end) }
    : null
  return {
    key: 'load',
    kpis: present([
      ...dayKpis(l, o, 'forecasts.load_forecast', load.daily, false),
      isNumber(load.measured_today_kwh) ? kpi('load-measured', t('forecasts.load_measured_today'), format.kwh(load.measured_today_kwh)) : null,
      accuracyKpi(l, 'load-accuracy', load.accuracy, 'W', 0),
    ]),
    charts: present([
      chart('load-power', t('forecasts.chart_load'), {
        series: [
          series('load-forecast', t('forecasts.series_forecast'), COLOR.house, 'line', load.forecast, w, text),
          series('load-measured', t('forecasts.series_measured'), COLOR.ink, 'line', load.measured, w, text),
        ],
        bands: band && band.rows.length ? [band] : [],
        zero: true,
      }),
    ]),
    tables: present([dayTable(l, 'load-days', t('forecasts.table_days'), load.daily, false), comparisonTable(l, o, 'load-past', t('forecasts.table_past'), day => day.load)]),
    heat: null,
  }
}

/** Local hour of the day (0–23); a locale may add a suffix such as "Uhr" to the number. */
export const hourOf = (l: Labels, stamp: number): number => Number(/\d+/.exec(l.format.date(stamp, { hour: 'numeric', hourCycle: 'h23' }))?.[0] ?? 0)

/** The price of every local hour as a grid of days and hours; hours after the published prices are estimates. */
export function priceHeat(l: Labels, price: PriceSection, w: TimeWindow): PriceHeat | null {
  const estimatedFrom = price.estimated_from ?? Infinity
  const sums = new Map<string, { sum: number; count: number; time: number; day: string; hour: number }>()
  for (const [time, value] of [...clip(price.price, w), ...clip(price.estimate_beyond_horizon, w)]) {
    const day = l.format.dayKey(time)
    const hour = hourOf(l, time)
    const key = `${day}|${hour}`
    const cell = sums.get(key)
    if (cell) {
      cell.sum += value
      cell.count += 1
    } else sums.set(key, { sum: value, count: 1, time, day, hour })
  }
  if (!sums.size) return null
  const values = [...sums.values()].map(cell => cell.sum / cell.count)
  const low = Math.min(...values)
  const high = Math.max(...values)
  const days = [...new Set([...sums.values()].map(cell => cell.day))]
  const rows = days.map(day => {
    const parts = [...sums.values()].filter(cell => cell.day === day)
    const cheapest = Math.min(...parts.map(cell => cell.sum / cell.count))
    const cells: (HeatCell | null)[] = Array.from({ length: 24 }, () => null)
    for (const cell of parts) {
      const value = cell.sum / cell.count
      cells[cell.hour] = {
        time: cell.time,
        text: l.decimal(value, 0),
        label: `${l.format.date(cell.time, { weekday: 'short', hour: '2-digit', minute: '2-digit' })}: ${l.format.price(value)}`,
        level: high > low ? (value - low) / (high - low) : 0.5,
        cheapest: value === cheapest,
        estimated: cell.time >= estimatedFrom,
      }
    }
    const first = Math.min(...parts.map(cell => cell.time))
    return { key: day, label: shortDay(l, first), cells }
  })
  return { rows, low: l.format.price(low), high: l.format.price(high) }
}

function priceTab(l: Labels, o: ForecastOverview, price: PriceSection, w: TimeWindow): TabBody {
  const { t, format } = l
  const today = price.daily.find(day => Math.round((day.day - o.today) / DAY) === 0)
  const feedIn = valueAt(price.feed_in, o.generated_at)
  const text = (value: number) => format.price(value)
  const band = price.band?.filter(row => row.time >= w.start && row.time < w.end) ?? []
  const bands: ChartBand[] = band.length
    ? [
        { id: 'price-band-wide', label: t('forecasts.series_band_wide'), color: COLOR.price, opacity: 0.14, rows: band.map(row => [row.time, row.p10, row.p90]) },
        { id: 'price-band-mid', label: t('forecasts.series_band_mid'), color: COLOR.price, opacity: 0.26, rows: band.map(row => [row.time, row.p25, row.p75]) },
      ]
    : []
  const estimatedFrom = price.estimated_from
  const heat = priceHeat(l, price, w)
  return {
    key: 'price',
    kpis: present([
      isNumber(price.now) ? kpi('price-now', t('forecasts.price_now'), format.price(price.now)) : null,
      today ? kpi('price-lowest', t('forecasts.price_lowest_today'), format.price(today.lowest), t('forecasts.at_time', { time: clock(l, today.lowest_at) })) : null,
      today ? kpi('price-highest', t('forecasts.price_highest_today'), format.price(today.highest), t('forecasts.at_time', { time: clock(l, today.highest_at) })) : null,
      feedIn !== null ? kpi('price-feed-in', t('forecasts.price_feed_in'), format.price(feedIn)) : null,
    ]),
    charts: present([
      chart('price', t('forecasts.chart_price'), {
        series: [
          series('price', t('forecasts.series_price'), COLOR.price, 'step', price.price, w, text),
          series('price-estimate', t('forecasts.series_estimate'), COLOR.price, 'step', price.estimate_beyond_horizon, w, text, true),
          series('price-feed-in', t('forecasts.series_feed_in'), COLOR.battery, 'step', price.feed_in, w, text),
        ],
        bands,
        zero: true,
        marker: isNumber(estimatedFrom) && estimatedFrom >= w.start && estimatedFrom < w.end ? { time: estimatedFrom, label: t('forecasts.estimated_from') } : null,
      }),
    ]),
    tables: price.daily.length
      ? [
          {
            id: 'price-days',
            title: t('forecasts.table_price_days'),
            head: [t('forecasts.col_day'), t('forecasts.col_lowest'), t('forecasts.col_lowest_at'), t('forecasts.col_highest'), t('forecasts.col_highest_at'), t('forecasts.col_mean')],
            rows: price.daily.map(day => [shortDay(l, day.day), format.price(day.lowest), clock(l, day.lowest_at), format.price(day.highest), clock(l, day.highest_at), format.price(day.mean)]),
            note: isNumber(estimatedFrom) ? t('forecasts.estimated_note', { time: format.whenDated(estimatedFrom) }) : null,
          },
        ]
      : [],
    heat,
  }
}

/** Length of a plan slot of a battery in ms. */
export const slotOf = (section: BatterySection, entry: BatteryEntry): number =>
  section.plan ? section.plan.slot_seconds * 1000 : medianStep((entry.modes ?? []).map(([time]): Point => [time, 0]))

/** The plan modes of a battery as coloured time ranges: grid charging and forced discharging. */
export function modeSpansOf(l: Labels, section: BatterySection, entry: BatteryEntry): ChartSpan[] {
  const { t } = l
  const slot = slotOf(section, entry)
  const modes = entry.modes ?? []
  return [
    { id: 'mode-charge', label: t('forecasts.mode_forced_charge'), color: COLOR.battery, spans: modeSpans(modes, 'forced_charge', slot) },
    { id: 'mode-discharge', label: t('forecasts.mode_forced_discharge'), color: COLOR.heat, spans: modeSpans(modes, 'forced_discharge', slot) },
  ].filter(item => item.spans.length > 0)
}

function batteryChart(l: Labels, section: BatterySection, entry: BatteryEntry, w: TimeWindow): ChartSpec | null {
  const { t } = l
  const text = percent(l)
  const spans = modeSpansOf(l, section, entry)
  return chart(`battery-${entry.battery_id}`, t('forecasts.chart_battery', { name: entry.battery_id }), {
    series: [
      series('soc-measured', t('forecasts.series_measured'), COLOR.ink, 'line', entry.measured, w, text),
      series('soc-planned', t('forecasts.series_planned'), COLOR.battery, 'line', entry.planned, w, text),
    ],
    spans,
    guides: isNumber(entry.min_soc) ? [{ id: 'soc-min', label: t('forecasts.guide_min'), value: entry.min_soc }] : [],
    zero: true,
  })
}

function batteryTab(l: Labels, section: BatterySection, w: TimeWindow): TabBody {
  const { t, decimal, format } = l
  const several = section.batteries.length > 1
  const kpis: Kpi[] = []
  for (const entry of section.batteries) {
    const name = several ? ` ${entry.battery_id}` : ''
    if (isNumber(entry.current)) kpis.push(kpi(`soc-${entry.battery_id}`, t('forecasts.soc_now') + name, format.percentText(entry.current)))
    if (isNumber(entry.min_soc) || isNumber(entry.max_soc)) {
      kpis.push(kpi(`limits-${entry.battery_id}`, t('forecasts.soc_limits') + name, t('forecasts.soc_limits_value', { min: decimal(entry.min_soc ?? 0, 0), max: decimal(entry.max_soc ?? 100, 0) })))
    }
    if (entry.planned) {
      const from = entry.grid_charge_from
      const until = entry.grid_charge_until
      kpis.push(
        kpi(
          `grid-charge-${entry.battery_id}`,
          t('forecasts.grid_charge') + name,
          isNumber(from) && isNumber(until) ? t('forecasts.grid_charge_window', { from: format.whenDated(from), until: format.whenDated(until) }) : t('forecasts.grid_charge_none'),
        ),
      )
    }
  }
  const plan = section.plan
  if (plan) {
    kpis.push(
      kpi(
        'plan',
        t('forecasts.plan_title'),
        isNumber(plan.grid_import_kwh) ? t('forecasts.plan_grid', { kwh: format.kwh(plan.grid_import_kwh) }) : t('forecasts.plan_horizon', { hours: decimal(plan.horizon_hours, 0) }),
        t('forecasts.plan_note', { time: format.dateTime(plan.generated_at), hours: decimal(plan.horizon_hours, 0) }),
      ),
    )
  }
  return { key: 'battery', kpis, charts: present(section.batteries.map(entry => batteryChart(l, section, entry, w))), tables: [], heat: null }
}

function weatherTab(l: Labels, o: ForecastOverview, weather: WeatherSection, w: TimeWindow): TabBody {
  const { t, decimal } = l
  const now = valueAt(weather.temperature_forecast, o.generated_at)
  const rows = o.days.flatMap(day =>
    day.temperature
      ? [[shortDay(l, day.day), `${signed(decimal, day.temperature.bias_k, 1)} K`, `${decimal(day.temperature.mean_abs_error_k, 1)} K`, String(day.temperature.samples)]]
      : [],
  )
  return {
    key: 'weather',
    kpis: present([
      now !== null ? kpi('temp-now', t('forecasts.temp_now'), `${decimal(now, 1)} °C`) : null,
      accuracyKpi(l, 'temp-accuracy', weather.accuracy, 'K', 1),
    ]),
    charts: present([
      chart('weather-temp', t('forecasts.chart_temp'), {
        series: [
          series('temp-forecast', t('forecasts.series_forecast'), COLOR.heat, 'line', weather.temperature_forecast, w, degrees(l)),
          series('temp-measured', t('forecasts.series_measured'), COLOR.ink, 'line', weather.temperature_measured, w, degrees(l)),
        ],
      }),
      chart('weather-clouds', t('forecasts.chart_clouds'), {
        series: [series('clouds', t('forecasts.series_clouds'), COLOR.grid, 'area', weather.clouds, w, percent(l))],
        zero: true,
      }),
      chart('weather-ghi', t('forecasts.chart_irradiation'), {
        series: [series('ghi', t('forecasts.series_irradiation'), COLOR.solar, 'area', weather.irradiation, w, value => `${decimal(value, 0)} W/m²`)],
        zero: true,
      }),
    ]),
    tables: rows.length
      ? [
          {
            id: 'temp-past',
            title: t('forecasts.table_temp_past'),
            head: [t('forecasts.col_day'), t('forecasts.col_bias'), t('forecasts.col_error'), t('forecasts.col_hours')],
            rows: rows.reverse(),
            note: null,
          },
        ]
      : [],
    heat: null,
  }
}

/** The running and the next stored absence: the heating plans for an empty house meanwhile. */
function absenceKpis(l: Labels, absences: HeatAbsences | null | undefined): Kpi[] {
  if (!absences) return []
  const { t, format } = l
  const { active, next } = absences
  const who = (absence: Absence): string | null => absence.label || absence.zone_ids.join(', ') || null
  const kpis: Kpi[] = []
  if (active) {
    const value = active.end != null ? t('forecasts.absent_until', { when: format.whenDated(active.end) }) : t('forecasts.absent_open')
    kpis.push(kpi('absence-now', t('forecasts.absence'), value, who(active)))
  } else {
    kpis.push(kpi('absence-now', t('forecasts.absence'), next ? t('forecasts.absence_not_now') : t('forecasts.absence_none')))
  }
  if (next) {
    const end = next.end != null ? format.whenDated(next.end) : t('forecasts.absence_open_end')
    kpis.push(kpi('absence-next', t('forecasts.absence_next'), `${format.whenDated(next.start)} – ${end}`, who(next)))
  }
  return kpis
}

function heatTab(l: Labels, o: ForecastOverview, heat: HeatSection, w: TimeWindow): TabBody {
  const { t, decimal } = l
  const kpis: Kpi[] = absenceKpis(l, heat.absences)
  const charts: (ChartSpec | null)[] = []
  const several = heat.zones.length > 1
  for (const zone of heat.zones) {
    const name = several ? ` ${zone.zone_id}` : ''
    const room = valueAt(zone.room_measured, o.generated_at)
    const target = zone.room_target.find(([time]) => time >= o.generated_at) ?? zone.room_target[0]
    const planned = (zone.power_planned ?? []).find(([time]) => time >= o.generated_at) ?? zone.power_planned?.[0]
    if (room !== null) kpis.push(kpi(`room-${zone.zone_id}`, t('forecasts.room_now') + name, `${decimal(room, 1)} °C`))
    if (target) kpis.push(kpi(`target-${zone.zone_id}`, t('forecasts.room_target') + name, `${decimal(target[1], 1)} °C`, t('forecasts.at_time', { time: clock(l, target[0]) })))
    if (planned) kpis.push(kpi(`power-${zone.zone_id}`, t('forecasts.power_planned') + name, `${decimal(planned[1], 0)} W`, t('forecasts.at_time', { time: clock(l, planned[0]) })))
    charts.push(
      chart(`room-${zone.zone_id}`, t('forecasts.chart_room', { name: zone.zone_id }), {
        series: [
          series('room-target', t('forecasts.series_room_target'), COLOR.heat, 'step', zone.room_target, w, degrees(l)),
          series('room-measured', t('forecasts.series_measured'), COLOR.ink, 'line', zone.room_measured, w, degrees(l)),
        ],
      }),
      chart(`power-${zone.zone_id}`, t('forecasts.chart_heat_power', { name: zone.source_id ?? zone.zone_id }), {
        series: [
          series('power-planned', t('forecasts.series_planned'), COLOR.heat, 'step', zone.power_planned, w, watt(l)),
          series('power-measured', t('forecasts.series_measured'), COLOR.ink, 'line', zone.power_measured, w, watt(l)),
        ],
        zero: true,
      }),
      chart(`presence-${zone.zone_id}`, t('forecasts.chart_presence', { name: zone.zone_id }), {
        series: [
          series('presence', t('forecasts.series_presence'), COLOR.accent, 'step', zone.presence, w, percent(l)),
          series('defrost', t('forecasts.series_defrost'), COLOR.price, 'bars', (zone.defrost ?? []).map(([time, probability]): Point => [time, probability]), w, percent(l)),
        ],
        zero: true,
      }),
    )
  }
  return { key: 'heat', kpis, charts: present(charts), tables: [], heat: null }
}

function overviewTab(l: Labels, o: ForecastOverview, w: TimeWindow): TabBody {
  const { t, format, decimal } = l
  const first = (rows: readonly DayEnergy[] | undefined) => rows?.find(row => Math.round((row.day - o.today) / DAY) === 0)
  const pvDay = first(o.pv?.daily)
  const loadDay = first(o.load?.daily)
  const priceDay = o.price?.daily.find(day => Math.round((day.day - o.today) / DAY) === 0)
  const battery = o.battery?.batteries[0]
  const temperature = valueAt(o.weather?.temperature_forecast, o.generated_at)
  const kpis = present([
    pvDay ? kpi('ov-pv', t('forecasts.pv_forecast', { day: dayName(l, pvDay.day, o.today) }), format.kwh(pvDay.forecast_kwh)) : null,
    loadDay ? kpi('ov-load', t('forecasts.load_forecast', { day: dayName(l, loadDay.day, o.today) }), format.kwh(loadDay.forecast_kwh)) : null,
    isNumber(o.price?.now) ? kpi('ov-price', t('forecasts.price_now'), format.price(o.price?.now), priceDay ? t('forecasts.price_range', { low: decimal(priceDay.lowest, 1), high: decimal(priceDay.highest, 1) }) : null) : null,
    battery && isNumber(battery.current) ? kpi('ov-soc', t('forecasts.soc_now'), format.percentText(battery.current)) : null,
    temperature !== null ? kpi('ov-temp', t('forecasts.temp_now'), `${decimal(temperature, 1)} °C`) : null,
  ])
  const days = new Map<number, { pv?: DayEnergy; load?: DayEnergy; price?: PriceDay }>()
  const entry = (day: number) => {
    const key = Math.round((day - o.today) / DAY)
    const known = days.get(key)
    if (known) return known
    const created: { pv?: DayEnergy; load?: DayEnergy; price?: PriceDay } = {}
    days.set(key, created)
    return created
  }
  for (const row of o.pv?.daily ?? []) entry(row.day).pv = row
  for (const row of o.load?.daily ?? []) entry(row.day).load = row
  for (const row of o.price?.daily ?? []) entry(row.day).price = row
  const dayRows = [...days.entries()].sort(([a], [b]) => a - b)
  const columns = [o.pv ? 'pv' : null, o.load ? 'load' : null, o.price ? 'price' : null] as const
  const table: TableSpec | null = dayRows.length
    ? {
        id: 'ov-days',
        title: t('forecasts.table_overview'),
        head: [t('forecasts.col_day'), ...(columns[0] ? [t('forecasts.tab_pv')] : []), ...(columns[1] ? [t('forecasts.tab_load')] : []), ...(columns[2] ? [t('forecasts.tab_price')] : [])],
        rows: dayRows.map(([offset, row]) => [
          shortDay(l, o.today + offset * DAY),
          ...(columns[0] ? [row.pv ? format.kwh(row.pv.forecast_kwh) : '—'] : []),
          ...(columns[1] ? [row.load ? format.kwh(row.load.forecast_kwh) : '—'] : []),
          ...(columns[2] ? [row.price ? `${decimal(row.price.lowest, 1)} – ${decimal(row.price.highest, 1)} ${t('unit.price')}` : '—'] : []),
        ]),
        note: null,
      }
    : null
  return {
    key: 'overview',
    kpis,
    // The cards of the overview (utils/forecastCards.ts) take the place of the charts.
    charts: [],
    tables: present([table]),
    heat: null,
  }
}

/**
 * The tabs of the page: the overview always, a section when EOS delivered it, and a section it
 * did not deliver only when EOS says why, so that the button can be greyed out with that reason.
 */
export function tabsOf(o: ForecastOverview): TabEntry[] {
  const noted = new Set((o.notes ?? []).map(note => note.section))
  return TAB_KEYS.flatMap((key): TabEntry[] => {
    if (key === 'overview' || o[key] != null) return [{ key, empty: false }]
    return noted.has(key) ? [{ key, empty: true }] : []
  })
}

/** The window of the charts: `back` days before today until the end of the overview. */
export function windowOf(o: ForecastOverview, back: number): TimeWindow {
  return { start: Math.max(o.start, o.today - back * DAY), end: o.end }
}

const MEASUREMENT_CODES: ReadonlySet<string> = new Set(['measurement_not_configured', 'no_measurements'])

/** The line for a note; the text EOS adds to a heat plan note follows the panel's own words. */
function noteText(l: Labels, note: ForecastNote): string {
  const known = l.lookup(`forecasts.note_${note.section}_${note.code}`)
  if (known === undefined) return note.message || note.code
  return note.message ? `${known} ${l.t('forecasts.note_detail', { message: note.message })}` : known
}

/** What EOS says about a section; the past days note belongs to the sections compared with meters. */
function hintsOf(key: TabKey, l: Labels, o: ForecastOverview): string[] {
  const notes = o.notes ?? []
  const own = notes.filter(note => note.section === key)
  const meters = (key === 'pv' || key === 'load') && o[key] != null && !own.some(note => MEASUREMENT_CODES.has(note.code))
  return [...own, ...(meters ? notes.filter(note => note.section === 'days') : [])].map(note => noteText(l, note))
}

/** What a tab shows; a tab without a section shows only the reason EOS gives. */
export function buildTab(key: TabKey, l: Labels, o: ForecastOverview, back: number): TabModel {
  const w = windowOf(o, back)
  const empty: TabBody = { key, kpis: [], charts: [], tables: [], heat: null }
  const body = ((): TabBody => {
    switch (key) {
      case 'overview':
        return overviewTab(l, o, w)
      case 'pv':
        return o.pv ? pvTab(l, o, o.pv, w) : empty
      case 'load':
        return o.load ? loadTab(l, o, o.load, w) : empty
      case 'price':
        return o.price ? priceTab(l, o, o.price, w) : empty
      case 'battery':
        return o.battery ? batteryTab(l, o.battery, w) : empty
      case 'weather':
        return o.weather ? weatherTab(l, o, o.weather, w) : empty
      case 'heat':
        return o.heat ? heatTab(l, o, o.heat, w) : empty
    }
  })()
  return { ...body, hints: hintsOf(key, l, o) }
}
