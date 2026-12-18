/** Backend-shaped answer of the `forecast_overview` action for 2026-12-17 14:30 in Berlin (a Thursday). */
import type { PanelSnapshot } from '@/types/host'
import type { ForecastAnswer, ForecastOverview, PlanValue, Point, PriceFacts, PriceLevel } from '@/types/forecasts'

const HOUR = 3_600_000
const DAY = 24 * HOUR

export const NOW = Date.parse('2026-12-17T13:30:00Z')
/** Local midnight of today in Berlin. */
export const TODAY = Date.parse('2026-12-16T23:00:00Z')

const hours = (from: number, count: number, value: (hour: number, index: number) => number): Point[] =>
  Array.from({ length: count }, (_, index): Point => [from + index * HOUR, value(index % 24, index)])

const daylight = (hour: number) => (hour >= 8 && hour < 16 ? 2000 : 0)
const evening = (hour: number) => 500 + (hour >= 17 && hour < 22 ? 600 : 0)

export function snapshot(values: Partial<PanelSnapshot> = {}): PanelSnapshot {
  return { zone: 'Europe/Berlin', ...values }
}

export function overview(values: Partial<ForecastOverview> = {}): ForecastOverview {
  const yesterday = TODAY - DAY
  const sofar = (points: Point[]) => points.filter(([time]) => time < NOW)
  const pv = hours(yesterday, 96, daylight)
  const load = hours(yesterday, 96, evening)
  const published = hours(TODAY, 48, hour => 20 + hour)
  const estimated = hours(TODAY + 2 * DAY, 24, hour => 18 + hour / 2)
  return {
    generated_at: NOW,
    timezone: 'Europe/Berlin',
    start: TODAY - 7 * DAY,
    end: TODAY + 3 * DAY,
    today: TODAY,
    pv: {
      forecast: pv,
      forecast_without_learning: pv.map(([time, value]): Point => [time, value * 0.9]),
      measured: sofar(pv).map(([time, value]): Point => [time, value * 0.95]),
      daily: [
        { day: TODAY, forecast_kwh: 16, without_learning_kwh: 14.5, complete: true },
        { day: TODAY + DAY, forecast_kwh: 12, without_learning_kwh: 11, complete: true },
        { day: TODAY + 2 * DAY, forecast_kwh: 9.5, complete: false },
      ],
      measured_today_kwh: 8.2,
      accuracy: { mean_abs_error: 210, bias: -35, samples: 40, mean_measured: 900 },
      learning: {
        state: 'active',
        message: 'Automatische Korrekturwahl aktiv.',
        training_days: 21,
        minimum_training_days: 14,
        metrics_window_days: 14,
        factors: [{ name: 'Süd', gain: 1.08, days: 21, curtailed: false }],
        leads: [{ lead_minutes: 60, without_learning_w: 320, with_learning_w: 210 }],
      },
    },
    load: {
      forecast: load,
      band: load.map(([time, value]) => [time, value - 150, value + 250] as const),
      measured: sofar(load),
      daily: [
        { day: TODAY, forecast_kwh: 14, complete: true },
        { day: TODAY + DAY, forecast_kwh: 13, complete: true },
        { day: TODAY + 2 * DAY, forecast_kwh: 12.5, complete: false },
      ],
      measured_today_kwh: 7.4,
      accuracy: { mean_abs_error: 160, bias: 20, samples: 14, mean_measured: 620 },
    },
    price: {
      unit: 'ct/kWh',
      price: published,
      now: 24.5,
      feed_in: hours(TODAY, 48, () => 7.5),
      band: estimated.map(([time, value]) => ({ time, p10: value - 4, p25: value - 2, p50: value, p75: value + 2, p90: value + 5, point: value })),
      estimated_from: TODAY + 2 * DAY,
      estimate_beyond_horizon: estimated,
      daily: [
        { day: TODAY, lowest: 20, lowest_at: TODAY, highest: 43, highest_at: TODAY + 23 * HOUR, mean: 31.5 },
        { day: TODAY + DAY, lowest: 20, lowest_at: TODAY + DAY, highest: 43, highest_at: TODAY + DAY + 23 * HOUR, mean: 31.5 },
        { day: TODAY + 2 * DAY, lowest: 18, lowest_at: TODAY + 2 * DAY, highest: 29.5, highest_at: TODAY + 2 * DAY + 23 * HOUR, mean: 23.7 },
      ],
    },
    battery: {
      batteries: [
        {
          battery_id: 'house',
          measured: sofar(hours(yesterday, 96, (_, index) => 40 + (index % 24))),
          planned: hours(NOW - HOUR, 24, (_, index) => 50 + index),
          modes: [[TODAY + 3 * HOUR, 'forced_charge'], [TODAY + 4 * HOUR, 'forced_charge'], [TODAY + 5 * HOUR, 'self_consumption'], [TODAY + 20 * HOUR, 'forced_charge']],
          current: 62,
          min_soc: 10,
          max_soc: 95,
          grid_charge_from: TODAY + 20 * HOUR,
          grid_charge_until: TODAY + 21 * HOUR,
        },
      ],
      plan: { generated_at: NOW - 300_000, slot_seconds: 3600, horizon_hours: 48, grid_import_kwh: 11.2, total_costs_amt: 2.1 },
    },
    weather: {
      temperature_forecast: hours(yesterday, 96, hour => 2 + hour / 4),
      temperature_measured: sofar(hours(yesterday, 96, hour => 1.5 + hour / 4)),
      clouds: hours(TODAY, 72, () => 60),
      irradiation: hours(TODAY, 72, hour => Math.max(0, daylight(hour) / 10)),
      accuracy: { mean_abs_error: 0.8, bias: 0.3, samples: 30, mean_measured: 3 },
    },
    heat: {
      zones: [
        {
          zone_id: 'living',
          source_id: 'ac',
          room_measured: sofar(hours(yesterday, 96, () => 20.5)),
          room_target: hours(NOW - HOUR, 24, () => 21),
          power_planned: hours(NOW - HOUR, 24, hour => (hour < 6 ? 800 : 300)),
          power_measured: sofar(hours(yesterday, 96, () => 450)),
          presence: hours(NOW - HOUR, 24, () => 80),
          defrost: [[TODAY + 15 * HOUR, 35, 500]],
        },
      ],
      absences: {
        active: { id: 'trip', label: 'Skiurlaub', start: NOW - DAY, end: TODAY + DAY + 18 * HOUR, zone_ids: [] },
        next: { id: 'visit', label: null, start: TODAY + 4 * DAY + 8 * HOUR, end: TODAY + 4 * DAY + 20 * HOUR, zone_ids: ['living'] },
      },
    },
    days: [
      {
        day: yesterday,
        pv: { forecast_kwh: 14, measured_kwh: 13, mean_abs_error_w: 200, bias_w: 40, samples: 8 },
        load: { forecast_kwh: 13.5, measured_kwh: 14, mean_abs_error_w: 150, bias_w: -20, samples: 24 },
        temperature: { mean_abs_error_k: 0.7, bias_k: 0.2, samples: 24 },
      },
    ],
    // Everything is set up and delivered: EOS has nothing to explain.
    notes: [],
    ...values,
  }
}

/**
 * What EOS answers for the smallest useful setup: only a PV forecast, no meters, no battery, no
 * heat pump and no other source. The notes are those the endpoint gives for that setup.
 */
export function minimalOverview(values: Partial<ForecastOverview> = {}): ForecastOverview {
  return {
    generated_at: NOW,
    timezone: 'Europe/Berlin',
    start: TODAY - 7 * DAY,
    end: TODAY + 3 * DAY,
    today: TODAY,
    pv: {
      forecast: hours(TODAY, 72, daylight),
      daily: [
        { day: TODAY, forecast_kwh: 16, complete: true },
        { day: TODAY + DAY, forecast_kwh: 12, complete: true },
        { day: TODAY + 2 * DAY, forecast_kwh: 9.5, complete: true },
      ],
    },
    load: null,
    price: null,
    battery: null,
    weather: null,
    heat: null,
    days: [],
    notes: [
      { section: 'load', code: 'not_configured' },
      { section: 'price', code: 'not_configured' },
      { section: 'battery', code: 'not_configured' },
      { section: 'weather', code: 'not_configured' },
      { section: 'heat', code: 'not_configured' },
      { section: 'pv', code: 'measurement_not_configured' },
      { section: 'days', code: 'measurement_not_configured' },
    ],
    ...values,
  }
}

/**
 * What the backend delivers for the price of `overview()` (two published days at 20 + hour ct, one estimated day at
 * 18 + hour / 2 ct): a stand-in for this fixture, not the calculation, which is tested in
 * tests/energy/views/test_forecast_facts.py. The hours are hourly already; the limits are those of their thirds, and the
 * cheapest stretch is Saturday 00:00 to 14:00 at 18 to 24.5 ct, the lowest hour ahead Saturday 00:00 (18 ct) and the highest
 * today 23:00 (43 ct).
 */
export function priceFacts(values: Partial<PriceFacts> = {}): PriceFacts {
  const price = overview().price!
  const points = [...price.price, ...(price.estimate_beyond_horizon ?? [])]
  const limits = { low: 24.833333333333332, high: 31.33333333333333 }
  const level = (value: number): PriceLevel => (value <= limits.low ? 'low' : value >= limits.high ? 'high' : 'mid')
  const days = ['2026-12-17', '2026-12-18', '2026-12-19']
  return {
    limits,
    hours: points.map(([time, value]) => [time, value, level(value)]),
    now: { value: 24.5, level: 'low' },
    cheapest: { from: TODAY + 2 * DAY, until: TODAY + 2 * DAY + 14 * HOUR, low: 18, high: 24.5 },
    flat: null,
    lowest: [TODAY + 2 * DAY, 18],
    highest: [TODAY + 23 * HOUR, 43],
    heat: {
      low: 18,
      high: 43,
      rows: days.map((day, index) => {
        const cells = points.slice(index * 24, index * 24 + 24)
        const cheapest = Math.min(...cells.map(([, value]) => value))
        return {
          day,
          time: cells[0]![0],
          cells: cells.map(([time, value]) => ({ time, value, level: (value - 18) / 25, cheapest: value === cheapest, estimated: time >= TODAY + 2 * DAY, repeated: false })),
        }
      }),
    },
    ...values,
  }
}

/** The price facts of the fixture for every window of past days the page offers. */
export const priceFactsByWindow = (facts: PriceFacts | null = priceFacts()) => ({ '1': facts, '3': facts, '7': facts })

export function answer(values: Partial<ForecastAnswer> = {}): ForecastAnswer {
  return { status: 'available', overview: overview(), fetched_at: new Date(NOW - 60_000).toISOString(), price_facts: priceFactsByWindow(), ...values }
}

/**
 * What the backend works out for the battery left at the end of the plan: invented, shaped like a real answer. 12.5 kWh
 * are left. Against the empty battery the charge saves 5.26 EUR (about 42 ct/kWh) and every further kWh is worth less.
 * The cost of the plan is 8.30 EUR for the electricity until the plan end, 6.00 EUR for the electricity of the outlook
 * and a credit of 2.80 EUR for the charge at the end of the outlook: 8.30 + 6.00 - 2.80 = 11.50 EUR.
 */
export function planValue(values: Partial<PlanValue> = {}): PlanValue {
  return {
    saving: {
      kwh: 12.5,
      worth_euro: 5.26,
      average_ct_per_kwh: 42.08,
      falls: true,
      curve: [[0, 0], [2.5, 1.4], [5, 2.7], [7.5, 3.85], [10, 4.72], [12.5, 5.26], [15, 5.39]],
    },
    cost: {
      lines: [{ id: 'balance', amount_euro: 8.3 }, { id: 'tail_operating', amount_euro: 6, hours: 72 }, { id: 'tail_continuation', amount_euro: -2.8 }],
      total_euro: 11.5,
    },
    ...values,
  }
}
