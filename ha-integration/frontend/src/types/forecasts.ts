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
 * The battery charge at the end of the plan and what a charge is worth afterwards. `value_euro` belongs to the
 * breakpoints of `energy_wh` and includes the cost of the power in the outlook, so only the difference between two
 * charges is a worth: the savings of the one against the other.
 */
export interface TerminalValue {
  /** Charge the plan leaves in the battery at its end [Wh]. */
  readonly battery_energy_wh: number
  readonly curve: {
    /** Ascending breakpoints of the charge [Wh]. */
    readonly energy_wh: readonly number[]
    /** Value of the charge at each breakpoint [EUR]; one value per breakpoint. */
    readonly value_euro: readonly number[]
  }
}

/**
 * How the credit for the battery splits where the planning looked ahead: the (negative) cost of the power between
 * the plan end and `end_hour`, and the value of the charge at the end of that outlook. They add up to the credit.
 */
export interface PlanTail {
  readonly operating_euro: number
  readonly continuation_euro: number
  /** The end of the outlook in hours after the start of the plan. */
  readonly end_hour: number
}

/** The parts of the objective of the plan in EUR by name, e.g. `balance_eur`; a credit is a positive number too. */
export type ObjectiveParts = Readonly<Record<string, number>>

/** Null parts when EOS has none (no battery, an optimizer without the figures). */
export interface PlanValue {
  readonly terminal?: TerminalValue | null
  readonly tail?: PlanTail | null
  readonly objective?: ObjectiveParts | null
}

export interface ForecastAnswer {
  readonly status: string
  readonly overview: ForecastOverview | null
  readonly fetched_at: string | null
  /** Only with an overview, and null when EOS has no figures of the plan. */
  readonly plan_value?: PlanValue | null
}
