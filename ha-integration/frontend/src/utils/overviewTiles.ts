/**
 * Tiles and blocks of the configurable start page. The backend validates the layout and computes
 * every derived value (overview_layout.py); this module only words and formats them.
 */
import type { Host } from '@/types/host'
import type { ConsumerOption, ItemKind, OverviewItem, OverviewSnapshot, TilePeriod, TileValue } from '@/types/overview'
import { storageAbsent, type Card } from '@/utils/devicePage'
import { isNumber, type Format } from '@/utils/format'
import type { PlanOverview } from '@/utils/planOverview'

export const BLOCKS: readonly ItemKind[] = ['flow', 'plan']
/** Tiles of the current state, without period. */
export const LIVE_TILES: readonly ItemKind[] = ['pv_today', 'grid', 'battery', 'price_now', 'house_power', 'heat_power',
  'cheapest_window', 'pv_tomorrow', 'next_event', 'battery_outlook']
/** State of charge and range of one vehicle. */
export const VEHICLE_TILES: readonly ItemKind[] = ['vehicle']
export const CONSUMER_TILES: readonly ItemKind[] = ['consumption', 'cost', 'savings']
export const PERIOD_TILES: readonly ItemKind[] = [...CONSUMER_TILES, 'pv_energy', 'grid_energy', 'grid_price', 'grid_cost', 'battery_energy', 'battery_cost',
  'autarky', 'self_consumption', 'feed_in', 'net_cost', 'savings_split', 'cost_compare', 'cost_forecast', 'co2_savings']
export const PERIODS = ['day', 'month', 'year'] as const
/** Periods a tile allows when not all three (same rule as the backend). */
export const TILE_PERIODS: Readonly<Partial<Record<ItemKind, readonly TilePeriod[]>>> = { cost_forecast: ['month', 'year'] }
export const periodsOf = (kind: ItemKind): readonly TilePeriod[] => TILE_PERIODS[kind] ?? PERIODS
/** Same limit as the backend. */
export const MAX_ITEMS = 24

/** Tiles that are about the storage; they stay out of the page while no storage is set up. */
export const STORAGE_TILES: readonly ItemKind[] = ['battery', 'battery_outlook', 'battery_energy', 'battery_cost']
/** Whether the page leaves the tile out: it shows only what exists. The arrangement mode lists every tile. */
export const tileHidden = (item: OverviewItem, snapshot: OverviewSnapshot) => STORAGE_TILES.includes(item.id) && storageAbsent(snapshot)

/** The previous start page; shown when the snapshot carries no layout. */
export const DEFAULT_LAYOUT: readonly OverviewItem[] = [
  { id: 'pv_today' }, { id: 'grid' }, { id: 'battery' }, { id: 'savings', period: 'day', consumer: 'total' }, { id: 'flow' }, { id: 'plan' },
]

/** Identity of an item; the backend keys the tile values the same way. */
export const tileKey = (item: OverviewItem) => `${item.id}:${item.period ?? ''}:${item.consumer ?? ''}`
export const isBlock = (item: OverviewItem) => BLOCKS.includes(item.id)
/** Whether the tile values need the "overview" request (month, year or a comparison). */
export const needsReports = (item: OverviewItem) => item.period === 'month' || item.period === 'year' || item.id === 'cost_compare'
/** Vehicles a vehicle tile can show: each vehicle of a fleet, otherwise the one vehicle. */
export const vehicleOptions = (consumers: readonly ConsumerOption[]) => {
  const fleet = consumers.filter(item => item.key.startsWith('car/'))
  return fleet.length ? fleet : consumers.filter(item => item.key === 'car')
}

export type OverviewTiles = ReturnType<typeof createOverviewTiles>

export function createOverviewTiles(host: Host, format: Format, plan?: PlanOverview) {
  const { t } = host

  function consumerName(key: string | undefined, consumers: readonly ConsumerOption[] = []): string {
    if (!key) return ''
    const option = consumers.find(item => item.key === key)
    if (option?.name) return option.name
    if (key.startsWith('car/')) return key.slice(4)
    return t(`overview.consumer_${key}`)
  }

  /** Short title of an item, e.g. "Kosten diesen Monat · Wärmepumpe". */
  function title(item: OverviewItem, consumers: readonly ConsumerOption[] = [], name?: string | null): string {
    if (item.id === 'vehicle') return name || (item.consumer?.startsWith('car/') ? consumerName(item.consumer, consumers) : t('overview.consumer_car'))
    if (!item.period) return t(`overview.kind_${item.id}`)
    const base = t(`overview.title_${item.id}`, { period: t(`overview.period_${item.period}`) })
    return item.consumer && item.consumer !== 'total' ? `${base} · ${consumerName(item.consumer, consumers)}` : base
  }

  /** Live values of the snapshot, with the backend's retained or aligned display values. */
  function live(snapshot: OverviewSnapshot) {
    const values = snapshot.live
    const shown = (key: string): number | null | undefined => {
      const retained = snapshot.flow_display?.[key]?.value
      if (retained !== undefined && retained !== null) return retained
      const value = values[key]
      return isNumber(value) ? value : snapshot.display?.[key]?.value
    }
    const approximate = (key: string) => Boolean(snapshot.flow_display?.[key] || (snapshot.display?.[key] && !isNumber(values[key])))
    const power = (key: string) => (approximate(key) ? '≈ ' : '') + format.power(shown(key))
    return { shown, power }
  }

  const unavailable = (heading: string, loading: boolean): Card => ({ title: heading, value: '—', context: t(loading ? 'overview.loading' : 'overview.no_values') })
  const signed = (eur: number) => `${eur >= 0 ? '+' : '−'}${format.euro(Math.abs(eur))}`

  function liveCard(item: OverviewItem, snapshot: OverviewSnapshot, value: TileValue | undefined): Card {
    const { shown, power } = live(snapshot)
    const heading = title(item)
    switch (item.id) {
      case 'pv_today': {
        const remaining = snapshot.pv_daily_forecast?.[0]?.kwh
        return {
          title: t('metric.pv_today'),
          value: isNumber(snapshot.pv_today_kwh) ? `${host.decimal(snapshot.pv_today_kwh)} ${t('unit.kwh')}` : '—',
          context: isNumber(remaining) ? t('metric.remaining', { energy: `${host.decimal(remaining)} ${t('unit.kwh')}` }) : t('metric.available_intervals'),
        }
      }
      case 'grid': {
        const backup = snapshot.power_supply?.grid_active === false
        const grid = shown('grid')
        return {
          title: t('metric.grid_connection'),
          value: backup ? t('power_supply.backup') : power('grid'),
          context: backup ? t('power_supply.grid_disconnected') : snapshot.power_supply?.state === 'unknown' ? t('power_supply.unknown')
            : isNumber(grid) ? t(grid < 0 ? 'metric.export' : grid > 0 ? 'metric.import' : 'metric.no_grid_flow') : '—',
        }
      }
      case 'battery': {
        const battery = shown('battery')
        return {
          title: t('node.battery'),
          value: format.percentText(shown('battery_soc')),
          context: isNumber(battery) && Math.abs(battery) >= 10 ? `${t(battery < 0 ? 'metric.discharging' : 'mode.charging')} · ${power('battery')}` : t('metric.battery_idle'),
        }
      }
      case 'price_now':
        return { title: t('metric.price_now'), value: format.price(shown('price')), context: t('metric.import') }
      case 'heat_power':
        return { title: heading, value: power('heat'), context: t('overview.consumer_heat') }
      case 'next_event': {
        const next = plan?.events(snapshot)[0]
        return next ? { title: heading, value: next.time, context: next.text } : { title: heading, value: '—', context: t('overview.no_event') }
      }
      case 'cheapest_window':
        if (!value?.available || !value.start || !value.end) return unavailable(heading, false)
        return {
          title: heading,
          value: `${format.whenDated(value.start)}–${format.clock(value.end)}`,
          context: [t('billing.average_unit_price', { price: format.price(value.price_ct) }),
            isNumber(value.now_price_ct) ? t('overview.price_now_short', { price: format.price(value.now_price_ct) }) : ''].filter(Boolean).join(' · '),
        }
      case 'pv_tomorrow':
        if (!value?.available) return unavailable(heading, false)
        return { title: heading, value: format.kwh(value.kwh), context: isNumber(value.today_kwh) ? t('overview.pv_today_compare', { energy: format.kwh(value.today_kwh) }) : t('overview.pv_energy_context') }
      case 'battery_outlook':
        if (!value?.available) return unavailable(heading, false)
        if ((value.state === 'full' || value.state === 'empty') && value.time) {
          return { title: heading, value: format.whenDated(value.time), context: t(`overview.battery_${value.state}`, { soc: format.percentText(value.soc) }) }
        }
        return { title: heading, value: format.percentText(value.soc), context: t('overview.battery_steady') }
      default: {
        const key = isNumber(shown('house_total')) ? 'house_total' : 'house'
        return { title: t('overview.kind_house_power'), value: power(key), context: t(key === 'house_total' ? 'metric.house_includes' : 'overview.house_only') }
      }
    }
  }

  function vehicleCard(item: OverviewItem, value: TileValue | undefined, consumers: readonly ConsumerOption[]): Card {
    const heading = title(item, consumers, value?.name)
    if (!value?.available) return unavailable(heading, false)
    const range = isNumber(value.range_km) ? `${value.range_estimated ? '≈ ' : ''}${host.decimal(value.range_km, 0)} km` : ''
    const status = value.connected === false ? t('overview.vehicle_unplugged')
      : isNumber(value.charging_w) && value.charging_w >= 50 ? t('overview.vehicle_charging', { power: format.power(value.charging_w) })
        : value.connected ? t('overview.vehicle_plugged') : ''
    const goal = value.reached_at && isNumber(value.target_soc) && value.connected !== false
      ? t('overview.vehicle_goal', { soc: format.percentText(value.target_soc), time: format.whenDated(value.reached_at) }) : ''
    return { title: heading, value: [format.percentText(value.soc), range].filter(Boolean).join(' · '), context: [status, goal].filter(Boolean).join(' · ') }
  }

  function periodCard(item: OverviewItem, value: TileValue | undefined, consumers: readonly ConsumerOption[], loading: boolean): Card {
    const heading = title(item, consumers)
    if (!value || !value.available) {
      if (!loading && item.period === 'day' && item.id === 'savings') return { title: heading, value: '—', context: t('metric.savings_pending') }
      return unavailable(heading, loading)
    }
    const about = value.estimated ? '≈ ' : ''
    const money = (eur: number | null | undefined) => (isNumber(eur) ? about + format.euro(eur) : '—')
    const known = value.partial ? ` · ${t('billing.known_portion')}` : ''
    const average = () => (value.partial ? t('billing.known_portion') : isNumber(value.price_ct) ? t('billing.average_unit_price', { price: format.price(value.price_ct) }) : '')
    switch (item.id) {
      case 'savings': {
        const percent = value.percent
        return {
          title: heading,
          value: isNumber(value.eur) ? about + signed(value.eur) : '—',
          context: isNumber(percent) ? t(percent >= 0 ? 'metric.savings_cheaper' : 'metric.savings_dearer', { percent: host.decimal(Math.abs(percent), 0) })
            : t('metric.savings_compared'),
        }
      }
      case 'cost':
      case 'grid_cost':
      case 'battery_cost':
        return { title: heading, value: money(value.eur), context: average() }
      case 'pv_energy':
        return { title: heading, value: format.kwh(value.kwh), context: t('overview.pv_energy_context') }
      case 'grid_energy':
        return {
          title: heading,
          value: isNumber(value.kwh) ? about + format.kwh(value.kwh) : '—',
          context: isNumber(value.export_kwh) ? t('overview.grid_export', { energy: format.kwh(value.export_kwh) }) : t('metric.import'),
        }
      case 'grid_price':
        return {
          title: heading,
          value: format.price(value.price_ct),
          context: isNumber(value.eur) ? t(value.partial ? 'overview.grid_cost_partial' : 'overview.grid_cost', { cost: format.euro(value.eur) }) : t('metric.import'),
        }
      case 'battery_energy':
        return {
          title: heading,
          value: isNumber(value.kwh) ? about + format.kwh(value.kwh) : '—',
          context: isNumber(value.price_ct) ? t('overview.battery_supply_price', { price: format.price(value.price_ct) }) : t('overview.battery_supply'),
        }
      case 'autarky':
        return { title: heading, value: format.percentText(value.percent), context: t('overview.autarky_context') }
      case 'self_consumption':
        return { title: heading, value: format.percentText(value.percent), context: isNumber(value.kwh) ? t('overview.self_consumption_context', { energy: format.kwh(value.kwh) }) : '' }
      case 'feed_in':
        return {
          title: heading,
          value: isNumber(value.eur) ? signed(value.eur) : '—',
          context: [format.kwh(value.kwh), isNumber(value.price_ct) ? t('billing.average_unit_price', { price: format.price(value.price_ct) }) : ''].filter(Boolean).join(' · '),
        }
      case 'net_cost':
        return {
          title: heading,
          value: money(value.eur),
          context: value.partial ? t('billing.known_portion') : isNumber(value.base_eur) ? t('overview.net_cost_context', { base: format.euro(value.base_eur) }) : t('overview.net_cost_short'),
        }
      case 'savings_split':
        return {
          title: heading,
          value: isNumber(value.eur) ? about + signed(value.eur) : '—',
          context: t('overview.savings_split_context', { car: isNumber(value.car_eur) ? signed(value.car_eur) : '—', other: isNumber(value.other_eur) ? signed(value.other_eur) : '—' }),
        }
      case 'cost_compare':
        return {
          title: heading,
          value: money(value.eur),
          context: (isNumber(value.previous_eur) ? t(`overview.previous_${item.period}`, { cost: format.euro(value.previous_eur) }) + (value.previous_partial ? ` (${t('billing.known_portion')})` : '') : t('overview.no_previous')) + known,
        }
      case 'co2_savings': {
        // Below a tonne in kg, above in tonnes; the basis tells whether the grid intensity was measured.
        const kg = value.kg ?? 0
        const mass = kg >= 1000 ? `${host.decimal(kg / 1000, 2)} t` : `${host.decimal(kg, 1)} kg`
        const share = value.measured_share
        const basis = !isNumber(share) || share <= 0 ? t('overview.co2_factor', { factor: host.decimal(value.factor_g ?? 0, 0) })
          : share >= 0.995 ? t('overview.co2_measured', { average: host.decimal(value.average_g ?? 0, 0) })
            : t('overview.co2_mixed', { percent: host.decimal(share * 100, 0) })
        return { title: heading, value: mass, context: `${format.kwh(value.kwh)} · ${basis}` }
      }
      case 'cost_forecast':
        return { title: heading, value: `≈ ${format.euro(value.eur ?? 0)}`, context: t('overview.so_far', { cost: format.euro(value.so_far_eur ?? 0) }) + known }
      default:
        return {
          title: heading,
          value: isNumber(value.kwh) ? about + format.kwh(value.kwh) : '—',
          context: item.consumer === 'total' ? t('overview.consumption_total') : consumerName(item.consumer, consumers),
        }
    }
  }

  return {
    title,
    consumerName,
    /** One tile; derived values come from the backend under the tile's key. */
    card(item: OverviewItem, snapshot: OverviewSnapshot, values: Readonly<Record<string, TileValue>>, loading = false): Card {
      const consumers = snapshot.overview?.consumers ?? []
      if (item.id === 'vehicle') return vehicleCard(item, values[tileKey(item)], consumers)
      if (!item.period) return liveCard(item, snapshot, values[tileKey(item)])
      return periodCard(item, values[tileKey(item)], consumers, loading)
    },
  }
}
