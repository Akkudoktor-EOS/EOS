/** Backend data of the overview: live flow, references for the power rings and EOS plan events. */
import type { DeviceSnapshot } from '@/types/device'
import type { WeatherNow } from '@/types/host'

export interface PlanEvent {
  readonly time: string
  readonly device?: 'battery' | 'car'
  /** battery_full / car_target, otherwise a mode change. */
  readonly kind?: string
  readonly mode?: string
  /** What the battery does according to the forecast (hold, charge_pv, …); the EOS mode alone can mislead. */
  readonly effect?: string
  readonly soc?: number
  readonly price_ct?: number | null
  readonly vehicle_name?: string
}

export interface OverviewSnapshot extends DeviceSnapshot {
  readonly power_reference?: Readonly<Record<string, number>>
  readonly power_supply?: { readonly state?: string; readonly grid_active?: boolean | null } | null
  /** Open notices per flow node ("grid", "car/<id>" …), decided by the backend. */
  readonly node_problems?: Readonly<Record<string, 'error' | 'warning'>>
  readonly heat_load_configured?: boolean
  readonly battery_low?: boolean
  /** EOS status of the backend; "plan_available" also holds for a valid plan without any instruction. */
  readonly eos_status?: string
  readonly plan_events?: readonly PlanEvent[]
  readonly pv_daily_forecast?: readonly { readonly kwh?: number | null }[]
  readonly weather?: WeatherNow
  /** Today's report of the ledger (accounting.py), including the savings. */
  readonly accounting?: unknown
  /** Start page layout with the values of today's tiles. */
  readonly overview?: OverviewLayoutData
}

/** Kinds of the start page (overview_layout.py): full-width blocks, live tiles and period tiles. */
export type BlockKind = 'flow' | 'plan'
export type LiveTileKind = 'pv_today' | 'grid' | 'battery' | 'price_now' | 'house_power' | 'heat_power'
  | 'cheapest_window' | 'pv_tomorrow' | 'next_event' | 'battery_outlook'
export type ConsumerTileKind = 'consumption' | 'cost' | 'savings'
export type PeriodTileKind = ConsumerTileKind | 'pv_energy' | 'grid_energy' | 'grid_price' | 'grid_cost' | 'battery_energy' | 'battery_cost'
  | 'autarky' | 'self_consumption' | 'feed_in' | 'net_cost' | 'savings_split' | 'cost_compare' | 'cost_forecast' | 'co2_savings'
export type ItemKind = BlockKind | LiveTileKind | 'vehicle' | PeriodTileKind
export type TilePeriod = 'day' | 'month' | 'year'

/** One entry of the start page in its order; period tiles carry a period and, for consumer tiles, a consumer. */
export interface OverviewItem {
  readonly id: ItemKind
  readonly period?: TilePeriod
  /** 'total', 'house', 'heat', 'car' or 'car/<id>'. */
  readonly consumer?: string
}

/** Value of one period tile as the backend computed it; the panel only formats it. */
export interface TileValue {
  readonly available: boolean
  readonly kwh?: number | null
  /** Feed-in of the period (grid energy tile). */
  readonly export_kwh?: number | null
  readonly eur?: number | null
  readonly percent?: number | null
  readonly price_ct?: number | null
  readonly estimated?: boolean
  readonly partial?: boolean
  /** Home ratios, feed-in, net cost and savings split. */
  readonly base_eur?: number | null
  readonly car_eur?: number | null
  readonly other_eur?: number | null
  /** Whole previous period (comparison) and cost so far (projection). */
  readonly previous_eur?: number | null
  readonly previous_partial?: boolean
  readonly so_far_eur?: number | null
  /** Cheapest window of the next day and the current price. */
  readonly start?: string
  readonly end?: string
  readonly now_price_ct?: number | null
  readonly today_kwh?: number | null
  /** Battery outlook: next full or empty battery, or steady. */
  readonly state?: 'full' | 'empty' | 'steady'
  readonly time?: string
  readonly soc?: number | null
  /** Avoided CO2: kg, share valued with a measured intensity, mean and fixed factor in g/kWh. */
  readonly kg?: number | null
  readonly measured_share?: number | null
  readonly average_g?: number | null
  readonly factor_g?: number | null
  /** Vehicle tile. */
  readonly name?: string | null
  readonly range_km?: number | null
  readonly range_estimated?: boolean
  readonly connected?: boolean | null
  readonly charging_w?: number | null
  readonly target_soc?: number | null
  readonly reached_at?: string | null
  readonly plan_state?: string | null
}

export interface ConsumerOption {
  readonly key: string
  /** Vehicle name; fixed consumers are named by the panel. */
  readonly name?: string
}

/** Layout, default, selectable consumers and tile values (snapshot: today's tiles; action "overview": all). */
export interface OverviewLayoutData {
  readonly layout?: readonly OverviewItem[]
  readonly default?: readonly OverviewItem[]
  readonly consumers?: readonly ConsumerOption[]
  readonly values?: Readonly<Record<string, TileValue>>
}
