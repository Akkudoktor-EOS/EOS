/**
 * Backend answer of the `forecast_overview` action: the overview EOS prepared (GET /v1/prediction/overview)
 * and the status of reading it. Every section is null when EOS has no data for it.
 */

/** `[unix ms, value]`; the time is the start of the interval the value is valid for. */
export type Point = readonly [number, number]

export const OVERVIEW_STATUSES = ['available', 'unsupported', 'unavailable'] as const
export type OverviewStatus = (typeof OVERVIEW_STATUSES)[number]
export type ViewStatus = OverviewStatus | 'loading'

export interface Accuracy {
  readonly mean_abs_error: number
  /** Forecast minus measurement; positive means too high. */
  readonly bias: number
  readonly samples: number
  readonly mean_measured: number
}

export interface DayEnergy {
  readonly day: number
  readonly forecast_kwh: number
  readonly without_learning_kwh?: number | null
  /** False when the forecast does not cover every hour of the day. */
  readonly complete: boolean
}

export interface PvFactor {
  readonly name: string
  readonly gain: number
  readonly days?: number | null
  readonly curtailed: boolean
}

export interface PvLead {
  readonly lead_minutes: number
  readonly without_learning_w?: number | null
  readonly with_learning_w?: number | null
}

export interface PvLearning {
  readonly state: string
  readonly message?: string | null
  readonly training_days?: number | null
  readonly minimum_training_days?: number | null
  readonly metrics_window_days?: number | null
  readonly factors: readonly PvFactor[]
  readonly leads: readonly PvLead[]
}

export interface PvSection {
  readonly forecast: readonly Point[]
  readonly forecast_without_learning?: readonly Point[] | null
  readonly measured?: readonly Point[] | null
  readonly daily: readonly DayEnergy[]
  readonly measured_today_kwh?: number | null
  readonly accuracy?: Accuracy | null
  readonly accuracy_without_learning?: Accuracy | null
  readonly learning?: PvLearning | null
}

export interface LoadSection {
  readonly forecast: readonly Point[]
  /** `[unix ms, low, high]` in watts. */
  readonly band?: readonly (readonly [number, number, number])[] | null
  readonly measured?: readonly Point[] | null
  readonly daily: readonly DayEnergy[]
  readonly measured_today_kwh?: number | null
  readonly accuracy?: Accuracy | null
}

export interface PriceDay {
  readonly day: number
  readonly lowest: number
  readonly lowest_at: number
  readonly highest: number
  readonly highest_at: number
  readonly mean: number
}

export interface PriceBand {
  readonly time: number
  readonly p10: number
  readonly p25: number
  readonly p50: number
  readonly p75: number
  readonly p90: number
  readonly point: number
}

export interface PriceSection {
  readonly unit: string
  readonly price: readonly Point[]
  readonly now?: number | null
  readonly feed_in?: readonly Point[] | null
  readonly grid_fee?: readonly Point[] | null
  readonly band?: readonly PriceBand[] | null
  readonly estimated_from?: number | null
  readonly estimate_beyond_horizon?: readonly Point[] | null
  readonly daily: readonly PriceDay[]
}

export interface BatteryEntry {
  readonly battery_id: string
  readonly measured?: readonly Point[] | null
  readonly planned?: readonly Point[] | null
  /** `[unix ms, mode]` per plan slot, e.g. `forced_charge`. */
  readonly modes?: readonly (readonly [number, string])[] | null
  readonly current?: number | null
  readonly min_soc?: number | null
  readonly max_soc?: number | null
  readonly grid_charge_from?: number | null
  readonly grid_charge_until?: number | null
}

export interface PlanFigures {
  readonly generated_at: number
  readonly slot_seconds: number
  readonly horizon_hours: number
  readonly grid_import_kwh?: number | null
  readonly total_costs_amt: number
}

export interface BatterySection {
  readonly batteries: readonly BatteryEntry[]
  readonly plan?: PlanFigures | null
}

export interface WeatherSection {
  readonly temperature_forecast?: readonly Point[] | null
  readonly temperature_measured?: readonly Point[] | null
  readonly clouds?: readonly Point[] | null
  readonly irradiation?: readonly Point[] | null
  readonly accuracy?: Accuracy | null
}

export interface HeatZone {
  readonly zone_id: string
  readonly source_id?: string | null
  readonly room_measured?: readonly Point[] | null
  readonly room_target: readonly Point[]
  readonly power_planned?: readonly Point[] | null
  readonly power_measured?: readonly Point[] | null
  readonly presence?: readonly Point[] | null
  /** `[unix ms, probability in %, extra electric power in W]`. */
  readonly defrost?: readonly (readonly [number, number, number])[] | null
}

/** A stored absence of the presence store; the heating plans with the house empty. */
export interface Absence {
  readonly id: string
  readonly label?: string | null
  readonly start: number
  /** Null until revoked. */
  readonly end?: number | null
  /** Empty for the whole house. */
  readonly zone_ids: readonly string[]
}

export interface HeatAbsences {
  /** The absence that is running now. */
  readonly active?: Absence | null
  /** The next one that starts later. */
  readonly next?: Absence | null
}

export interface HeatSection {
  /** Empty when the last planning run planned no heat; the notes say why. */
  readonly zones: readonly HeatZone[]
  /** Null when this EOS has no presence store. */
  readonly absences?: HeatAbsences | null
}

/** Why a section is missing or incomplete: the section, a code and, for heat plans, EOS's own text. */
export interface ForecastNote {
  readonly section: string
  readonly code: string
  readonly message?: string | null
}

export interface DayEnergyComparison {
  readonly forecast_kwh: number
  readonly measured_kwh: number
  readonly mean_abs_error_w: number
  readonly bias_w: number
  readonly samples: number
}

export interface DayComparison {
  readonly day: number
  readonly pv?: DayEnergyComparison | null
  readonly pv_without_learning?: DayEnergyComparison | null
  readonly load?: DayEnergyComparison | null
  readonly temperature?: { readonly mean_abs_error_k: number; readonly bias_k: number; readonly samples: number } | null
}

export interface ForecastOverview {
  readonly generated_at: number
  /** Time zone of the location; days start at its midnight. */
  readonly timezone: string
  readonly start: number
  readonly end: number
  readonly today: number
  readonly pv?: PvSection | null
  readonly load?: LoadSection | null
  readonly price?: PriceSection | null
  readonly battery?: BatterySection | null
  readonly weather?: WeatherSection | null
  readonly heat?: HeatSection | null
  readonly days: readonly DayComparison[]
  /** Absent in EOS versions without notes. */
  readonly notes?: readonly ForecastNote[]
}

/**
 * What the charge the plan leaves in the battery at its end saves against an empty battery. The backend works it
 * out from the value curve of EOS (which includes the cost of the power in the outlook, so only the difference
 * between two charges means something); the panel only words and draws it. Null where the charge saves nothing.
 */
export interface SavingFacts {
  /** Charge the plan leaves in the battery at its end [kWh]. */
  readonly kwh: number
  /** What that charge saves against an empty battery [EUR]. */
  readonly worth_euro: number
  /** The savings per kWh of the charge [ct/kWh]. */
  readonly average_ct_per_kwh: number
  /** Whether every further kWh is worth clearly less than the one before. */
  readonly falls: boolean
  /** The savings over the charge, `[kWh, EUR]` per breakpoint of the curve, from the empty battery on. */
  readonly curve: readonly (readonly [number, number])[]
}

/**
 * One line of the cost split, with the sign it has in the sum: a cost is positive, a credit negative. The id names
 * the text of the line (`plan.cost_<id>`). The line for the power of the outlook after the plan end carries how many
 * hours after the plan start the outlook ends.
 */
export interface CostLine {
  readonly id: string
  readonly amount_euro: number
  readonly hours?: number
}

/** The lines of the cost split and the sum the plan minimizes; the lines add up to it. Null without a sum. */
export interface CostFacts {
  readonly lines: readonly CostLine[]
  readonly total_euro: number | null
}

/** Null parts when EOS has none (no battery, an optimizer without the figures). */
export interface PlanValue {
  readonly saving?: SavingFacts | null
  readonly cost?: CostFacts | null
}

/** The level of a price among the hours shown: the lower, the middle or the upper third. */
export type PriceLevel = 'low' | 'mid' | 'high'

export interface PriceHeatCell {
  /** Start of the first hour of the cell. */
  readonly time: number
  /** The price of the hour [ct/kWh], the mean of its samples. */
  readonly value: number
  /** 0 for the cheapest hour shown, 1 for the dearest. */
  readonly level: number
  /** The cheapest hour of its day. */
  readonly cheapest: boolean
  /** The price is an estimate, not published. */
  readonly estimated: boolean
  /** The hour happens twice that day (the clocks went back); the value is the mean of both. */
  readonly repeated: boolean
}

export interface PriceHeatRow {
  /** The local day as `YYYY-MM-DD`. */
  readonly day: string
  /** Start of the first hour of the day that has a price. */
  readonly time: number
  /** One cell per local hour 0-23; null where the price is unknown. */
  readonly cells: readonly (PriceHeatCell | null)[]
}

export interface PriceHeatFacts {
  readonly low: number
  readonly high: number
  readonly rows: readonly PriceHeatRow[]
}

/** The cheapest stretch of hours ahead, within one local day: from the start of its first hour to the end of its last. */
export interface CheapestStretch {
  readonly from: number
  readonly until: number
  /** The lowest and the highest price in it [ct/kWh]. */
  readonly low: number
  readonly high: number
}

/**
 * What the backend decided about the price for the hours the page shows: the limits of the lower and the upper
 * third, the hourly prices with their level, the price now with its level, the cheapest stretch or (for a price that
 * does not change) that price, and the price as days by hours. It exists for each window of past days the page offers.
 */
export interface PriceFacts {
  /** Null when the hours do not differ or are too few to have thirds. */
  readonly limits: { readonly low: number; readonly high: number } | null
  /** `[start of the hour, mean price, level]`; the level is null without limits. */
  readonly hours: readonly (readonly [number, number, PriceLevel | null])[]
  /** The price now (the one EOS names, else that of the hour of the overview) with its level; the level is null without limits. */
  readonly now: { readonly value: number; readonly level: PriceLevel | null } | null
  readonly cheapest: CheapestStretch | null
  /** The price where it does not change over the hours ahead; then there is no stretch. */
  readonly flat: number | null
  /** `[start of the hour, price]` of the lowest and the highest hour ahead (the earliest when several are equal); null for a price that does not change. */
  readonly lowest: readonly [number, number] | null
  readonly highest: readonly [number, number] | null
  readonly heat: PriceHeatFacts | null
}

/** The price facts by the number of past days the window reaches back; null for a window without price hours. */
export type PriceFactsByWindow = Readonly<Record<string, PriceFacts | null>>

export interface ForecastAnswer {
  readonly status: string
  readonly overview: ForecastOverview | null
  readonly fetched_at: string | null
  /** Only with an overview, and null when EOS has no figures of the plan. */
  readonly plan_value?: PlanValue | null
  /** Only with an overview; null without a price. */
  readonly price_facts?: PriceFactsByWindow | null
}
