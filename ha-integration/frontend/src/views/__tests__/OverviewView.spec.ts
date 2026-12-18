import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { shallowRef } from 'vue'
import { useForecastOverview } from '@/composables/useForecastOverview'
import { createForecastsStore } from '@/stores/forecasts'
import { createOverviewStore } from '@/stores/overview'
import { hostOf, mountOverview } from '@/test/mount'
import { backend } from '@/test/backend'
import { flush, languagePack, testContext } from '@/test/host'
import type { BackendRequest, PanelSnapshot } from '@/types/host'
import { planValue } from '@/test/fixtures/forecasts'

const NOW = Date.parse('2026-11-11T12:00:00Z')
const HOUR = 3_600_000
const at = (hours: number) => new Date(NOW + hours * HOUR).toISOString()
const MOUNT_ID = 'overview-root'
let root: HTMLElement

function reset() {
  root?.remove()
  root = document.createElement('div')
  root.id = MOUNT_ID
  document.body.append(root)
}
beforeEach(reset)
afterEach(() => root.remove())

/**
 * `forecast` is what the forecast overview of EOS answers (the plan reads it for the heat pump, the prices and
 * the outlook); that read is kept apart from `request`, so the requests the tests count stay the tile requests.
 */
function open(data: Record<string, unknown>, code: 'de' | 'en' = 'de', request: BackendRequest = (async () => ({})) as BackendRequest, forecast: unknown = {}) {
  let reads = 0
  const routed = (async (action: string, values?: Record<string, unknown>) => {
    if (action !== 'forecast_overview') return request(action, values)
    reads++
    return forecast
  }) as BackendRequest
  const context = testContext({ code, snapshot: data as PanelSnapshot, request: routed, now: NOW })
  const view = mountOverview(context, MOUNT_ID)
  view.show()
  const node = (id: string) => root.querySelector<HTMLAnchorElement>(`.node[data-node="${id}"]`)
  const pulse = (index: number) => root.querySelectorAll<SVGPathElement>('.pulse')[index]
  /** Next panel refresh: app.js receives a new snapshot object from the backend. */
  const update = async (values: Record<string, unknown>) => {
    context.snapshot = { ...context.snapshot, ...values } as PanelSnapshot
    view.show()
    await flush()
  }
  /** Route change between #overview and #overview/edit. */
  const edit = async (on: boolean) => {
    view.show({ edit: on })
    await flush()
  }
  return { node, pulse, update, edit, forecastReads: () => reads, messages: languagePack(code).messages, text: (selector: string) => root.querySelector(selector)?.textContent?.replace(/\s+/g, ' ').trim() ?? '' }
}

/** Tile values of the real backend (overview_layout.tile_values) for the given layout and reports. */
const tileValues = (layout: readonly Record<string, string>[], reports: Record<string, unknown>, extra: Record<string, unknown> = {}) =>
  ({ values: backend<Record<string, unknown>>('overviewValues', layout, { reports, now: NOW, ...extra }) })

const car = (id: string, soc: number | null, watts: number | null, extra: Record<string, unknown> = {}) =>
  ({ id, name: `Auto ${id}`, live: { car_soc: soc, car: watts, car_connected: true }, power_reference: { car: (watts ?? 0) * 2 }, ...extra })
const base = (values: Record<string, unknown> = {}) => ({
  zone: 'Europe/Berlin',
  live: { time: at(0), solar: 1000, grid: 2000, battery: 0, battery_soc: 60, house: 1000, heat: 0, car: 9000 },
  settings: { battery_min_soc: 20 },
  features: { car: true, heat: true },
  power_reference: { car: 22000 },
  ...values,
})

describe('energy flow', () => {
  it('links PV to its report and the weather symbol to PV and weather', async () => {
    const { node } = open(base({ live: { ...base().live, weather: { condition: 'sunny', temperature: 7, unit: '°C' } } }))
    await flush()
    expect(node('solar')?.getAttribute('href')).toBe('#usage/pv')
    root.querySelector<HTMLButtonElement>('.flow-weather')?.click()
    expect(location.hash).toBe('#pv')
    expect(root.querySelector('.flow-weather')?.textContent).toContain('7 °C')
  })

  it('greys the grid in backup mode and stops even retained pulses until grid operation returns', async () => {
    for (const code of ['de', 'en'] as const) {
      reset()
      const { node, pulse, update, messages } = open(base({ power_supply: { state: 'backup', grid_active: false }, flow_display: { grid: { value: 5000, aligned: true, age_s: 20 } } }), code)
      await flush()
      const grid = node('grid')!
      expect(grid.classList.contains('grid-disconnected')).toBe(true)
      expect(grid.querySelector('.backup-indicator')?.getAttribute('title')).toBe(messages['power_supply.backup'])
      expect(grid.querySelector('.backup-bolt')).not.toBeNull()
      expect(pulse(1)?.classList.contains('inactive')).toBe(true)
      expect(grid.querySelector('strong')?.textContent).toBe('—')
      expect(grid.getAttribute('aria-label')).toContain(messages['power_supply.backup'])
      await update({ power_supply: { state: 'grid', grid_active: true }, flow_display: {} })
      expect(grid.classList.contains('grid-disconnected')).toBe(false)
      expect(grid.querySelector('.backup-indicator')).toBeNull()
      expect(pulse(1)?.classList.contains('inactive')).toBe(false)
      expect(grid.querySelector('strong')?.textContent).toMatch(/^2(,00)? kW$/)
    }
  })

  it('creates no backup state from zero or missing grid watts', async () => {
    for (const grid of [0, null]) {
      reset()
      const { node } = open(base({ live: { ...base().live, grid } }))
      await flush()
      expect(node('grid')?.classList.contains('grid-disconnected')).toBe(false)
      expect(node('grid')?.querySelector('.backup-indicator')).toBeNull()
    }
  })

  it('shows one configured vehicle with its own SoC and link instead of the generic car node', async () => {
    const { node } = open(base({ vehicles: [car('first', 20, 1380)] }))
    await flush()
    const vehicle = node('car/first')!
    expect(vehicle.getAttribute('href')).toBe('#car/first')
    expect(vehicle.querySelector('span:not(.orb)')?.textContent).toBe('Auto first · 20 %')
    expect(vehicle.querySelector('strong')?.textContent).toBe('1,38 kW')
    expect(vehicle.querySelectorAll('.car-soc-bar.filled')).toHaveLength(1)
    expect(node('car')).toBeNull()
  })

  it('gives two cars independent values, SoCs, rows, wires and power references', async () => {
    const vehicles = [car('first', 20, 1380), car('second', 80, 11040)]
    const { node } = open(base({ vehicles }))
    await flush()
    const nodes = vehicles.map(vehicle => node(`car/${vehicle.id}`)!)
    expect(nodes.map(item => item.querySelectorAll('.car-soc-bar.filled').length)).toEqual([1, 4])
    expect(nodes.map(item => item.querySelector('.power-ring')?.getAttribute('data-fraction'))).toEqual(['0.5', '0.5'])
    expect(nodes[0]!.style.getPropertyValue('--y')).not.toBe(nodes[1]!.style.getPropertyValue('--y'))
    const wires = root.querySelector('.wire')?.getAttribute('d') ?? ''
    const pulses = [...root.querySelectorAll('.pulse.car')].map(path => path.getAttribute('d'))
    expect(pulses).toHaveLength(2)
    expect(new Set(pulses).size).toBe(2)
    for (const d of pulses) expect(wires).toContain(d)
  })

  it('greys offline and unplugged cars independently and never animates their retained power', async () => {
    const { node, messages } = open(base({ vehicles: [car('active', 40, 7000),
      car('offline', 70, 7000, { live: { car: 7000, car_soc: 70, car_connected: false, car_available: false } }),
      car('unplugged', 10, 7000, { live: { car: 7000, car_connected: false, car_available: true } })] }))
    await flush()
    expect(node('car/active')?.classList.contains('vehicle-inactive')).toBe(false)
    for (const id of ['offline', 'unplugged']) {
      const item = node(`car/${id}`)!
      expect(item.classList.contains('vehicle-inactive')).toBe(true)
      expect(item.querySelector('strong')?.hidden).toBe(true)
      expect(item.querySelector('.power-ring')?.getAttribute('data-fraction')).toBe('')
    }
    expect([...root.querySelectorAll('.pulse.car')].map(path => path.classList.contains('inactive'))).toEqual([false, true, true])
    expect(node('car/offline')?.title).not.toBe(node('car/unplugged')?.title)
    expect(node('car/offline')?.getAttribute('aria-label')).toContain(messages['vehicle.unavailable'])
  })

  it('never borrows a missing SoC or power from another vehicle and shows retained values with their age', async () => {
    const { node } = open(base({ vehicles: [car('known', 100, 7000), car('missing', null, null),
      car('retained', null, null, { display: { car_soc: { value: 0 }, car: { value: 1400, estimated: true, age_s: 120 } } })] }))
    await flush()
    const missing = node('car/missing')!
    expect(missing.querySelector('strong')?.textContent).toBe('—')
    expect(missing.querySelector('span:not(.orb)')?.textContent).toBe('Auto missing')
    expect(missing.querySelector('.car-soc')?.hasAttribute('hidden')).toBe(true)
    const retained = node('car/retained')!
    expect(retained.querySelector('strong')?.textContent).toBe('≈ 1,4 kW')
    expect(retained.querySelector('span:not(.orb)')?.textContent).toBe('Auto retained · 0 %')
    expect(retained.title).toMatch(/2/)
  })

  it('fits eight vehicles in separate rows, keeps nodes between refreshes and drops removed ones', async () => {
    const { node, update } = open(base({ vehicles: Array.from({ length: 8 }, (_, index) => car(`ev${index}`, index * 10, 0)) }))
    await flush()
    const nodes = [...root.querySelectorAll<HTMLElement>('.node.car')]
    expect(new Set(nodes.map(item => item.style.getPropertyValue('--y'))).size).toBe(8)
    expect(root.querySelector<HTMLElement>('.flow')?.style.height).toBe(`${10 * 144}px`)
    const first = node('car/ev0')
    await update({ live: { ...base().live, solar: 2000 } })
    expect(node('car/ev0')).toBe(first)
    await update({ vehicles: [car('ev7', 70, 0)] })
    expect(root.querySelectorAll('.node.car')).toHaveLength(1)
    expect(root.querySelectorAll('.pulse.car')).toHaveLength(1)
    await update({ features: { car: false, heat: false } })
    expect(root.querySelectorAll('.node.car')).toHaveLength(0)
    expect(node('heat')).toBeNull()
  })

  it('keeps the single-car node and SoC of an installation without a vehicle list', async () => {
    const { node } = open(base({ live: { ...base().live, car_soc: 60 } }))
    await flush()
    expect(node('car')?.querySelector('span:not(.orb)')?.textContent).toMatch(/60 %/)
  })

  it('shows vehicle names as text and restores the power after plugging in again', async () => {
    const vehicle = car('ev', 30, 1400, { name: '<img src=x onerror=alert(1)>' })
    const { node, update } = open(base({ vehicles: [vehicle] }))
    await flush()
    expect(node('car/ev')?.querySelector('span:not(.orb)')?.textContent).toBe('<img src=x onerror=alert(1)> · 30 %')
    expect(root.querySelector('img')).toBeNull()
    await update({ vehicles: [{ ...vehicle, live: { ...vehicle.live, car_connected: false } }] })
    expect(node('car/ev')?.querySelector('strong')?.hidden).toBe(true)
    await update({ vehicles: [vehicle] })
    expect(node('car/ev')?.querySelector('strong')?.textContent).toBe('1,4 kW')
    expect(node('car/ev')?.classList.contains('vehicle-inactive')).toBe(false)
  })

  it('marks the nodes the backend maps open notices to, including one vehicle of a fleet', async () => {
    const { node, update, messages } = open(base({ vehicles: [car('a', 40, 3700), car('b', 50, 0)], node_problems: { 'car/b': 'error', battery: 'warning' } }))
    await flush()
    expect(node('car/b')?.classList.contains('problem-error')).toBe(true)
    expect(node('car/a')?.classList.contains('problem-error')).toBe(false)
    expect(node('battery')?.classList.contains('problem-warning')).toBe(true)
    expect(node('car/b')?.querySelector('.flag')).not.toBeNull()
    expect(node('car/b')?.getAttribute('aria-label')).toContain(messages['flow.problem_error'])
    await update({ node_problems: {} })
    expect(node('car/b')?.querySelector('.flag')).toBeNull()
  })
})

describe('overview figures and EOS plan', () => {
  it('show PV today, grid direction, battery state and the savings of today on the right', async () => {
    const { text } = open(base({ pv_today_kwh: 12.4, pv_daily_forecast: [{ kwh: 6 }], live: { ...base().live, grid: -800, price: 31.2, battery: 1500 } }))
    await flush()
    const cards = [...root.querySelectorAll('#overview-kpis > div')].map(card => [...card.children].map(item => item.textContent))
    expect(cards).toEqual([
      ['PV heute', '12,4 kWh', 'Restprognose 6 kWh'],
      ['Netzanschluss', '0,8 kW', 'Einspeisung'],
      ['Speicher', '60 %', 'Lädt · 1,5 kW'],
      ['Ersparnis heute', '—', 'noch keine Werte für heute'],
    ])
    expect(text('.flow-footer .tag')).toMatch(/13:00/)
  })

  it.each([
    [1.25, 12.4, '+1,25 €', '12 % günstiger als ohne Steuerung'],
    [-0.3, -4, '−0,30 €', '4 % teurer als ohne Steuerung'],
    [0.5, null, '+0,50 €', 'gegenüber einem Haus ohne Steuerung'],
  ])('show the savings of today with their percentage instead of the price (%s €)', async (saving, percent, value, context) => {
    open(base({ overview: tileValues([{ id: 'savings', period: 'day', consumer: 'total' }], { day: { savings: { saving_eur: saving, percent, estimated: false, comparison_eur: 10, actual_eur: 10 - saving } } }) }))
    await flush()
    const card = [...root.querySelectorAll('#overview-kpis > div')].at(-1)
    expect([...(card?.children ?? [])].map(item => item.textContent?.replace(/\u00a0/g, ' '))).toEqual(['Ersparnis heute', value, context])
  })

  it('arranges tiles and full-width blocks in the configured order and loads month and year values', async () => {
    const layout = [{ id: 'flow' }, { id: 'price_now' }, { id: 'consumption', period: 'month', consumer: 'heat' }, { id: 'cost', period: 'year', consumer: 'total' },
      { id: 'plan' }, { id: 'savings', period: 'day', consumer: 'total' }]
    const reports = {
      month: { consumers: { heat: { total: { kwh: 120.5, cost_eur: 30, cost_available: true } } } },
      year: { total: { total: { kwh: 4000, cost_eur: 1100.4, cost_available: true, average_price_ct: 27.5 } } },
      day: { savings: { saving_eur: 0.5, percent: 3, estimated: false } },
    }
    const { values } = tileValues(layout, reports)
    const request = vi.fn(async () => ({ layout, values }))
    const today = { 'savings:day:total': values['savings:day:total'] }
    open(base({ live: { ...base().live, price: 31.2 }, overview: { layout, consumers: [{ key: 'total' }, { key: 'house' }, { key: 'heat' }], values: today } }), 'de',
      request as unknown as BackendRequest)
    await flush()
    expect(request).toHaveBeenCalledWith('overview', {})
    const parts = [...root.querySelectorAll('.overview-kpis, .overview-grid')].map(element => element.classList.contains('overview-grid')
      ? (element.querySelector('#plan-panel') ? 'plan' : 'flow')
      : [...element.children].map(card => [...card.children].map(item => item.textContent?.replace(/ /g, ' '))))
    expect(parts).toEqual([
      'flow',
      [['Strompreis jetzt', '31,2 ct/kWh', 'Bezug'], ['Verbrauch diesen Monat · Wärmepumpe', '120,5 kWh', 'Wärmepumpe'],
        ['Kosten dieses Jahr', '1.100,40 €', 'Ø 27,5 ct/kWh']],
      'plan',
      [['Ersparnis heute', '+0,50 €', '3 % günstiger als ohne Steuerung']],
    ])
    // Every tile group shares the fixed-size grid; only the first keeps the historical id.
    expect([...root.querySelectorAll('.overview-kpis')].map(element => element.id)).toEqual(['overview-kpis', ''])
  })

  it('shows grid import, the average price of the period and the energy from the battery', async () => {
    const layout = [{ id: 'grid_energy', period: 'year' }, { id: 'grid_price', period: 'month' }, { id: 'battery_energy', period: 'year' }]
    const year = { balance: { grid_import_kwh: 900.5, export_kwh: 1200 }, total: { total: { kwh: 4000, sources: { battery: { kwh: 850, average_price_ct: 9.5 } } } } }
    const month = { balance: { grid_import_price_ct: 28.44, grid_import_cost_eur: 25.6, cost_partial: false } }
    const request = vi.fn(async () => tileValues(layout, { year, month }))
    open(base({ overview: { layout } }), 'de', request as unknown as BackendRequest)
    await flush()
    const cards = [...root.querySelectorAll('.overview-kpis > div')].map(card => [...card.children].map(item => item.textContent?.replace(/ /g, ' ')))
    expect(cards).toEqual([
      ['Netzbezug dieses Jahr', '900,5 kWh', 'Einspeisung 1.200 kWh'],
      ['Ø Strompreis diesen Monat', '28,4 ct/kWh', 'Bezugskosten 25,60 €'],
      ['Aus Akku dieses Jahr', '850 kWh', 'an die Verbraucher · Ø 9,5 ct/kWh'],
    ])
  })

  it('shows the costs of grid import, battery discharge and one consumer for a period', async () => {
    const layout = [{ id: 'grid_cost', period: 'month' }, { id: 'battery_cost', period: 'month' }, { id: 'cost', period: 'month', consumer: 'car' }]
    const month = {
      balance: { grid_import_cost_eur: 61.2, grid_import_price_ct: 27.1, cost_partial: false },
      total: { total: { kwh: 400, sources: { battery: { kwh: 80, cost_eur: 7.6, average_price_ct: 9.5 } } } },
      consumers: { car: { total: { kwh: 150, cost_eur: 21.3, cost_available: true, average_price_ct: 14.2 } } },
    }
    const request = vi.fn(async () => tileValues(layout, { month }))
    open(base({ overview: { layout, consumers: [{ key: 'total' }, { key: 'car' }] } }), 'de', request as unknown as BackendRequest)
    await flush()
    const cards = [...root.querySelectorAll('.overview-kpis > div')].map(card => [...card.children].map(item => item.textContent?.replace(/ /g, ' ')))
    expect(cards).toEqual([
      ['Kosten Netzbezug diesen Monat', '61,20 €', 'Ø 27,1 ct/kWh'],
      ['Kosten Speicher diesen Monat', '7,60 €', 'Ø 9,5 ct/kWh'],
      ['Kosten diesen Monat · E-Auto', '21,30 €', 'Ø 14,2 ct/kWh'],
    ])
  })

  it('shows the home ratios, feed-in, net cost, savings split, comparison and projection of a period', async () => {
    const layout = [{ id: 'autarky', period: 'month' }, { id: 'self_consumption', period: 'month' }, { id: 'feed_in', period: 'month' },
      { id: 'net_cost', period: 'month' }, { id: 'savings_split', period: 'month' }, { id: 'cost_compare', period: 'month' }, { id: 'cost_forecast', period: 'month' }]
    const month = {
      date: '2026-11-01', end: '2026-12-01', total: { total: { kwh: 300, cost_eur: 40 } },
      balance: { autarky_percent: 71.5, self_consumption_percent: 64.2, pv_kwh: 410, export_kwh: 120, export_eur: 9.6, feed_in_price_ct: 8, net_eur: 48.3, base_eur: 12 },
      savings: { saving_eur: 18.4, car_eur: 11.1, other_eur: 7.3, estimated: false },
    }
    // 11 November, 13:00 in Berlin: 253 of 720 hours of the month have passed.
    const values = tileValues(layout, { month }, { previous: { month: { total: { total: { kwh: 900, cost_eur: 110 } } } } })
    open(base({ overview: { layout } }), 'de', vi.fn(async () => values) as unknown as BackendRequest)
    await flush()
    const cards = [...root.querySelectorAll('.overview-kpis > div')].map(card => [...card.children].map(item => item.textContent?.replace(/ /g, ' ')))
    expect(cards).toEqual([
      ['Autarkie diesen Monat', '71,5 %', 'aus eigener PV und Speicher'],
      ['Eigenverbrauch diesen Monat', '64,2 %', 'von 410 kWh PV selbst genutzt'],
      ['Einspeisung diesen Monat', '+9,60 €', '120 kWh · Ø 8 ct/kWh'],
      ['Netto-Stromkosten diesen Monat', '48,30 €', 'inkl. Grundpreis 12,00 €, abzüglich Einspeisung'],
      ['Ersparnis diesen Monat · Auto/Rest', '+18,40 €', 'Auto +11,10 € · Rest +7,30 €'],
      ['Kosten diesen Monat im Vergleich', '40,00 €', 'Vormonat 110,00 €'],
      ['Kostenprognose diesen Monat', '≈ 113,83 €', 'Hochrechnung · bisher 40,00 €'],
    ])
  })

  it('marks a comparison and a projection that know only a part of the costs', async () => {
    const layout = [{ id: 'cost_compare', period: 'month' }, { id: 'cost_forecast', period: 'month' }]
    const month = { date: '2026-11-01', end: '2026-12-01', total: { total: { kwh: 300, cost_eur: 40, cost_partial: true } } }
    const previous = { month: { total: { total: { kwh: 900, cost_eur: 110, cost_partial: true } } } }
    open(base({ overview: { layout } }), 'de', vi.fn(async () => tileValues(layout, { month }, { previous })) as unknown as BackendRequest)
    await flush()
    const known = languagePack('de').messages['billing.known_portion']
    const cards = [...root.querySelectorAll('.overview-kpis > div')].map(card => card.children[2]?.textContent?.replace(/[\u00a0\u202f]/g, ' '))
    expect(cards).toEqual([`Vormonat 110,00 € (${known}) · ${known}`, `Hochrechnung · bisher 40,00 € · ${known}`])
  })

  it('shows the cheapest grid window, PV tomorrow, the battery outlook, the next EOS event and the vehicle', async () => {
    const half = 30 * 60_000
    const forecast = [30, 31, 29, 20, 18, 26].map((price, index) => ({
      time: new Date(NOW - half + index * half).toISOString(), end: new Date(NOW + index * half).toISOString(), price, battery_soc: [60, 70, 80, 90, 90, 80][index],
    }))
    const snapshot = {
      forecast, settings: { battery_min_soc: 20, battery_max_soc: 90 }, live: { battery_soc: 60, car_soc: 57, car_range: 210, car_connected: true, car: 3600 },
      pv_forecast_totals: [{ kwh: 2, total_kwh: 5.5 }, { kwh: 9.2 }], features: { car: true }, vehicle_name: 'Leapmotor',
      charge_plan: { target_soc: 80, reached_at: at(18), state: 'active' },
    }
    const layout = [{ id: 'cheapest_window' }, { id: 'pv_tomorrow' }, { id: 'battery_outlook' }, { id: 'next_event' }, { id: 'vehicle', consumer: 'car' }, { id: 'heat_power' }]
    const data = base({
      ...snapshot, live: { ...base().live, ...snapshot.live, heat: 1200 },
      plan_events: [{ time: at(2), device: 'battery', kind: 'mode', mode: 'FORCED_CHARGE', effect: 'charge_grid', price_ct: 18 }],
      overview: { layout, ...tileValues(layout, {}, { snapshot }) },
    })
    open(data)
    await flush()
    const cards = [...root.querySelectorAll('.overview-kpis > div')].map(card => [...card.children].map(item => item.textContent?.replace(/ /g, ' ')))
    // 13:00–14:00 UTC is 14:00–15:00 in Berlin; now (12:00 UTC) costs 31 ct.
    expect(cards[0]).toEqual(['Günstigstes Netzfenster', '14:00–15:00', 'Ø 19 ct/kWh · jetzt 31 ct/kWh'])
    expect(cards[1]).toEqual(['PV-Prognose morgen', '9,2 kWh', 'heute 5,5 kWh'])
    expect(cards[2]).toEqual(['Speicher voll/leer um', '14:00', 'voll (90 %) laut Plan'])
    expect(cards[3]?.[0]).toBe('Nächstes EOS-Ereignis')
    expect(cards[3]?.[1]).toMatch(/15:00/)
    expect(cards[4]?.slice(0, 2)).toEqual(['Leapmotor', '57 % · 210 km'])
    expect(cards[4]?.[2]).toMatch(/^lädt · 3,6 kW · Ziel 80 % um .*07:00$/)
    expect(cards[5]).toEqual(['Wärmepumpe jetzt', '1,2 kW', 'Wärmepumpe'])
  })

  it('shows the avoided CO2 with its basis: fixed factor, measured or partly measured', async () => {
    const layout = [{ id: 'co2_savings', period: 'day' }, { id: 'co2_savings', period: 'month' }, { id: 'co2_savings', period: 'year' }]
    const co2 = (kg: number, kwh: number, share: number | null, average: number | null) => ({ co2: { avoided_kg: kg, avoided_kwh: kwh, factor_g: 380, measured_share: share, average_g: average } })
    const values = tileValues(layout, { day: co2(4.56, 12, null, null), month: co2(120.4, 330, 1, 365), year: co2(1520, 4100, 0.42, 371) })
    open(base({ overview: { layout } }), 'de', vi.fn(async () => values) as unknown as BackendRequest)
    await flush()
    const cards = [...root.querySelectorAll('.overview-kpis > div')].map(card => [...card.children].map(item => item.textContent?.replace(/ /g, ' ')))
    expect(cards).toEqual([
      ['CO₂-Einsparung heute', '4,6 kg', '12 kWh · Faktor 380 g/kWh'],
      ['CO₂-Einsparung diesen Monat', '120,4 kg', '330 kWh · gemessen, Ø 365 g/kWh'],
      ['CO₂-Einsparung dieses Jahr', '1,52 t', '4.100 kWh · 42 % gemessen, Rest Faktor'],
    ])
  })

  it('loads month values again once the backend answers after a failed request instead of waiting five minutes', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    try {
      vi.setSystemTime(NOW)
      const layout = [{ id: 'consumption', period: 'month', consumer: 'total' }]
      const { values } = tileValues(layout, { month: { total: { total: { kwh: 80, cost_eur: 20, cost_available: true } } } })
      let fail = true
      const request = vi.fn(async () => { if (fail) throw new Error('timeout'); return { layout, values } })
      const page = open(base({ overview: { layout } }), 'de', request as unknown as BackendRequest)
      await flush()
      const tile = () => [...root.querySelectorAll('.overview-kpis > div > *')].map(item => item.textContent)
      expect(tile()).toEqual(['Verbrauch diesen Monat', '—', 'Noch keine Werte'])
      // Snapshots right after the failure do not repeat the request at once.
      fail = false
      vi.setSystemTime(NOW + 5_000)
      await page.update({ live: { ...base().live, time: at(0.01) } })
      expect(request).toHaveBeenCalledTimes(1)
      vi.setSystemTime(NOW + 20_000)
      await page.update({ live: { ...base().live, time: at(0.02) } })
      expect(request).toHaveBeenCalledTimes(2)
      expect(tile()).toEqual(['Verbrauch diesen Monat', '80 kWh', 'Gesamtverbrauch'])
      // After a successful load, further snapshots leave the five-minute reload in charge.
      vi.setSystemTime(NOW + 60_000)
      await page.update({ live: { ...base().live, time: at(0.03) } })
      expect(request).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it("shows missing month values without guessing and asks nothing for a layout of today's tiles", async () => {
    const failing = vi.fn(async () => { throw new Error('report_unavailable') })
    open(base({ overview: { layout: [{ id: 'consumption', period: 'month', consumer: 'total' }] } }), 'de', failing as unknown as BackendRequest)
    await flush()
    expect([...root.querySelectorAll('.overview-kpis > div > *')].map(item => item.textContent)).toEqual(['Verbrauch diesen Monat', '—', 'Noch keine Werte'])
    expect(root.querySelector('#flow-panel, .flow-panel')).toBeNull()
    reset()
    const quiet = vi.fn(async () => ({}))
    open(base({ overview: { layout: [{ id: 'grid' }, { id: 'savings', period: 'day', consumer: 'total' }] } }), 'de', quiet as unknown as BackendRequest)
    await flush()
    expect(quiet).not.toHaveBeenCalled()
  })

  it('places plan segments by time, so many short EOS changes cannot push the plan before now', async () => {
    const timeline = [{ start: NOW - 3 * HOUR, end: NOW, mode: 'SELF_CONSUMPTION', kind: 'history' }]
    for (let index = 0; index < 48; index++) timeline.push({ start: NOW + index * 15 * 60_000, end: NOW + (index + 1) * 15 * 60_000, mode: index % 2 ? 'NON_EXPORT' : 'FORCED_CHARGE', kind: 'plan' })
    open(base({ mode_timeline: { battery: timeline } }))
    await flush()
    const span = 27 * HOUR
    const segments = [...root.querySelectorAll<HTMLElement>('.plan-track .mode-segment')].map(item => [Number(item.style.getPropertyValue('--start')), Number(item.style.getPropertyValue('--duration'))])
    expect(segments).toHaveLength(49)
    expect(segments[0]).toEqual([0, 3 * HOUR / span])
    segments.slice(1).forEach(([start, duration], index) => {
      expect(Math.abs(start! - (3 * HOUR + index * 15 * 60_000) / span)).toBeLessThan(1e-12)
      expect(Math.abs(duration! - 15 * 60_000 / span)).toBeLessThan(1e-12)
    })
    expect(parseFloat(root.querySelector<HTMLElement>('.plan-now')?.style.left ?? '')).toBeCloseTo(300 / 27, 1)
    root.querySelectorAll<HTMLButtonElement>('.plan-track .mode-segment')[0]?.click()
    await flush()
    expect(root.querySelector('#plan-panel .mode-detail')?.textContent).toMatch(/Eigenverbrauch$/)
  })

  it('names a planned interval by what the battery does, not by the EOS mode alone (#146)', async () => {
    // NON_EXPORT at night only forbids export: the forecast shows no PV and no battery power.
    open(base({ mode_timeline: { battery: [
      { start: NOW - 3 * HOUR, end: NOW, mode: 'SELF_CONSUMPTION', kind: 'history' },
      { start: NOW, end: NOW + 6 * HOUR, mode: 'NON_EXPORT', kind: 'plan', effect: 'hold' },
      { start: NOW + 6 * HOUR, end: NOW + 8 * HOUR, mode: 'FORCED_CHARGE', kind: 'plan', effect: 'charge_grid' },
    ] } }))
    await flush()
    const labels = [...root.querySelectorAll('.plan-track .mode-segment')].map(item => item.textContent?.trim())
    // A name is only written where it fits completely; the legend names the others.
    expect(labels).toEqual(['', 'Hält Ladestand', ''])
    // The legend names the same states, each with its look in the band.
    expect([...root.querySelectorAll('#plan-panel .mode-legend span')].map(item => [item.textContent, item.querySelector<HTMLElement>('i')?.dataset['tone']]))
      .toEqual([['Normalbetrieb oder aus', 'normal'], ['Hält Ladestand', 'hold'], ['Netzladen', 'grid']])
    root.querySelectorAll<HTMLButtonElement>('.plan-track .mode-segment')[1]?.click()
    await flush()
    expect(root.querySelector('#plan-panel .mode-detail')?.textContent).toMatch(/^Hausspeicher · Plan · .* · Speicher hält seinen Ladestand \(EOS-Modus: PV-Laden\)$/)
  })

  it('shows one band per device, with every car and appliance on the same time axis', async () => {
    const interval = (from: number, to: number, mode: string | null, kind = 'plan') => ({ start: NOW + from * HOUR, end: NOW + to * HOUR, mode, kind })
    const appliances = backend<{ id: string }[]>('appliances', [
      { config: { name: 'Geschirrspüler', kind: 'dishwasher', energy_wh: 1200, duration_min: 180 }, action: 'schedule' },
      { config: { name: 'Poolpumpe', kind: 'pump', energy_wh: 2000, duration_min: 240 } },
    ], { now: NOW, planned: [[4, 7]] })
    open(base({
      appliances,
      mode_timeline: { battery: [interval(-3, 0, 'SELF_CONSUMPTION', 'history'), interval(0, 24, 'SELF_CONSUMPTION')] },
      vehicles: [
        car('a', 50, 0, { mode_timeline: { car: [interval(-3, 0, 'IDLE', 'history'), interval(0, 10, 'IDLE'), interval(10, 14, 'GRID_SUPPORT_IMPORT'), interval(14, 24, 'IDLE')] } }),
        // Unplugged: the backend names this state, EOS has no plan for this car.
        car('b', 50, 0, { live: { car_connected: false }, mode_timeline: { car: [interval(-3, 0, 'DISCONNECTED', 'history'), interval(0, 24, 'DISCONNECTED')] } }),
      ],
    }))
    await flush()
    const bands = [...root.querySelectorAll<HTMLElement>('.band')].map(band => [
      band.querySelector('.band-name span')?.textContent, [...band.querySelectorAll<HTMLElement>('.mode-segment')].map(item => item.dataset['tone'])])
    expect(bands).toEqual([
      // The same state before and after "now" is one section.
      ['Hausspeicher', ['normal']],
      ['Auto a', ['normal', 'car', 'normal']],
      ['Auto b', ['normal']],
      ['Geschirrspüler', ['normal', 'run', 'normal']],
      ['Poolpumpe', ['normal']],
    ])
    const run = root.querySelector<HTMLElement>('[data-band="appliance/geschirrspuler"] [data-tone="run"]')
    expect(Number(run?.style.getPropertyValue('--start'))).toBeCloseTo(7 / 27, 6)
    expect(run?.textContent?.trim()).toBe('Läuft')
    expect(root.querySelector('[data-band="car/b"] .band-name')?.getAttribute('href')).toBe('#car/b')
    expect([...root.querySelectorAll('.band-dayname')].map(item => item.textContent)).toEqual(['Heute', 'Morgen'])
    expect([...root.querySelectorAll('.plan-axis > span')].map(item => item.textContent)).toContain('16 Uhr')
    expect(root.querySelectorAll('.band-lines .plan-now')).toHaveLength(1)
  })

  it('names every EOS mode behind a section that looks the same', async () => {
    const hold = (from: number, to: number, mode: string) => ({ start: NOW + from * HOUR, end: NOW + to * HOUR, mode, kind: 'plan', effect: 'hold' })
    open(base({ mode_timeline: { battery: [hold(0, 4, 'IDLE'), hold(4, 24, 'NON_EXPORT')] } }))
    await flush()
    root.querySelector<HTMLButtonElement>('.plan-track .mode-segment')?.click()
    await flush()
    expect(root.querySelectorAll('.plan-track .mode-segment')).toHaveLength(1)
    expect(root.querySelector('#plan-panel .mode-detail')?.textContent?.match(/EOS-Modus/g)).toHaveLength(2)
  })

  it('marks local full hours in a zone that is half an hour off UTC', async () => {
    const interval = (from: number, to: number) => ({ start: NOW + from * HOUR, end: NOW + to * HOUR, mode: 'SELF_CONSUMPTION', kind: 'plan' })
    open(base({ zone: 'Asia/Kolkata', mode_timeline: { battery: [interval(0, 24)] } }))
    await flush()
    const midnight = root.querySelectorAll<HTMLElement>('.band-dayname')[1]?.style.left ?? ''
    const stamp = NOW - 3 * HOUR + parseFloat(midnight) / 100 * 27 * HOUR
    const local = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
    expect(['23:59', '00:00']).toContain(local.format(stamp + 1000))
  })

  it('keeps showing appliances and says so when EOS has no valid plan', async () => {
    const { text, messages } = open(base({ appliances: backend('appliances', [{ config: { name: 'Trockner', kind: 'dryer', energy_wh: 2000, duration_min: 120 } }], { now: NOW }) }))
    await flush()
    expect(root.querySelectorAll('.band')).toHaveLength(1)
    expect(text('#plan-panel > .footnote')).toBe(messages['plan.no_valid'])
  })

  it('reads upcoming battery and car changes as everyday sentences with time and price', async () => {
    for (const code of ['de', 'en'] as const) {
      reset()
      const data = { live: { battery_mode: 'NON_EXPORT', car_mode: 'IDLE' }, features: { car: true }, vehicle_name: 'E-Auto',
        forecast: [{ time: at(0), end: at(6), price: 30.4 }, { time: at(6), end: at(30), price: 24.1 }],
        plan: { battery: [{ time: at(1), mode: 'SELF_CONSUMPTION' }, { time: at(2), mode: 'SELF_CONSUMPTION' }, { time: at(8), mode: 'FORCED_CHARGE' }], car: [{ time: at(9), mode: 'FORCED_CHARGE' }] } }
      const { messages } = open(base({ ...data, plan_events: backend('planEvents', data, { now: NOW }) }), code)
      await flush()
      const rows = [...root.querySelectorAll('.next-details .row')].map(row => row.textContent ?? '')
      expect(rows).toHaveLength(3)
      expect(rows[0]).toContain(messages['plan_event.battery_SELF_CONSUMPTION'])
      expect(rows[0]).toContain(code === 'de' ? '30,4 ct/kWh' : '30.4 ct/kWh')
      expect(rows[1]).toContain(messages['plan_event.battery_FORCED_CHARGE'])
      expect(rows[2]).toContain('E-Auto')
      expect(root.querySelector('.next-details summary .tag')?.textContent).toBe('3')
    }
  })

  it('names what the battery does from the forecast and keeps the EOS mode as detail', async () => {
    const forecast = [{ time: at(0), end: at(1), price: 28.1, battery: 2600, solar: 0 }, { time: at(1), end: at(3), price: 28.4, battery: 0, solar: 0 }]
    const data = { live: { battery_mode: 'FORCED_CHARGE' }, features: { car: true }, forecast, plan: { battery: [{ time: at(1), mode: 'NON_EXPORT' }] } }
    const { messages, text } = open(base({ ...data, plan_events: backend('planEvents', data, { now: NOW }) }))
    await flush()
    expect(text('.next-details .row b')).toBe(messages['plan_event.effect_hold'])
    expect(text('.next-details .row small')).toContain('PV-Laden')
  })

  it('stays calm without a plan and remembers a collapsed event list per viewer', async () => {
    const { text, messages } = open(base({ plan_events: [] }))
    await flush()
    expect(text('#plan-panel > .footnote')).toBe(messages['plan.no_valid'])
    expect(text('.next-details .list')).toBe(messages['status.no_next_mode'])
    const details = root.querySelector<HTMLDetailsElement>('.next-details')!
    expect(details.open).toBe(true)
    details.open = false
    details.dispatchEvent(new Event('toggle'))
    await flush()
    expect(localStorage.getItem('eos-energiezentrale.next-events-open')).toBe('0')
    reset()
    open(base())
    await flush()
    expect(root.querySelector<HTMLDetailsElement>('.next-details')?.open).toBe(false)
    localStorage.clear()
  })

  it('keeps working when the browser blocks storage', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('denied') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('denied') })
    open(base())
    await flush()
    const details = root.querySelector<HTMLDetailsElement>('.next-details')!
    expect(details.open).toBe(true)
    details.open = false
    expect(() => details.dispatchEvent(new Event('toggle'))).not.toThrow()
  })
})

describe('arranging the overview in place', () => {
  const layout = [{ id: 'pv_today' }, { id: 'flow' }, { id: 'grid' }]
  const consumers = [{ key: 'total' }, { key: 'house' }, { key: 'heat' }]
  const month = { consumers: { heat: { total: { kwh: 120, cost_eur: 30, cost_available: true, average_price_ct: 25 } } } }
  const items = () => [...root.querySelectorAll<HTMLElement>('[data-item]')].map(item => item.dataset['item'])
  const click = async (selector: string) => {
    root.querySelector<HTMLElement>(selector)?.click()
    await flush()
  }
  const choose = async (name: string, value: string) => {
    const select = root.querySelector<HTMLSelectElement>(`[name="${name}"]`)!
    select.value = value
    select.dispatchEvent(new Event('change', { bubbles: true }))
    await flush()
  }
  const fire = async (key: string, type: string) => {
    [...root.querySelectorAll<HTMLElement>('[data-item]')].find(item => item.dataset['item'] === key)?.dispatchEvent(new Event(type, { bubbles: true, cancelable: true }))
    await flush()
  }

  it('shows the real tiles and blocks with tools, previews a new tile and saves the arrangement', async () => {
    const calls: [string, Record<string, unknown>][] = []
    const request = vi.fn(async (action: string, values: Record<string, unknown> = {}) => {
      calls.push([action, values])
      if (values['preview']) return tileValues(values['preview'] as Record<string, string>[], { month })
      return values['layout'] ? { layout: values['layout'] } : {}
    })
    const page = open(base({ pv_today_kwh: 3, overview: { layout, default: layout, consumers } }), 'de', request as unknown as BackendRequest)
    await flush()
    // A pencil as in Home Assistant dashboards, named for screen readers and as tooltip.
    const pencil = root.querySelector('[data-layout-action="edit"]')
    expect(pencil?.getAttribute('href')).toBe('#overview/edit')
    expect([pencil?.getAttribute('aria-label'), pencil?.getAttribute('title'), pencil?.textContent?.trim()]).toEqual(['Übersicht bearbeiten', 'Übersicht bearbeiten', ''])
    expect(pencil?.querySelector('svg')).not.toBeNull()
    expect(items()).toEqual([])
    await page.edit(true)
    expect(root.querySelector('[data-layout-action="edit"]')).toBeNull()
    expect(items()).toEqual(['pv_today::', 'flow::', 'grid::'])
    // The blocks show the real energy flow, but its links cannot be used while arranging.
    expect(root.querySelector('.edit-block .flow-panel')).not.toBeNull()
    expect(root.querySelector('.edit-block-body')?.hasAttribute('inert')).toBe(true)
    expect(root.querySelector<HTMLButtonElement>('[data-layout-action="save"]')?.disabled).toBe(true)
    // Moving with the keyboard: the grid tile moves before the flow and joins the first tile row.
    await click('[data-item="grid::"] [data-layout-action="up"]')
    expect(items()).toEqual(['pv_today::', 'grid::', 'flow::'])
    expect([...root.querySelectorAll('.overview-kpis')][0]?.querySelectorAll('[data-item]')).toHaveLength(2)
    // Dragging the flow onto the first tile places it at the top.
    await fire('flow::', 'dragstart')
    await fire('pv_today::', 'drop')
    expect(items()).toEqual(['flow::', 'pv_today::', 'grid::'])
    // A new tile shows its real value before saving.
    await click('[data-layout-action="open-picker"]')
    await choose('overview_kind', 'cost')
    await choose('overview_period', 'month')
    await choose('overview_consumer', 'heat')
    await click('[data-layout-action="add"]')
    await flush()
    expect(calls.at(-1)).toEqual(['overview', { preview: [{ id: 'flow' }, { id: 'pv_today' }, { id: 'grid' }, { id: 'cost', period: 'month', consumer: 'heat' }] }])
    const added = [...root.querySelectorAll<HTMLElement>('[data-item]')].find(item => item.dataset['item'] === 'cost:month:heat')
    expect([...(added?.children ?? [])].slice(0, 3).map(item => item.textContent?.replace(/ /g, ' '))).toEqual(['Kosten diesen Monat · Wärmepumpe', '30,00 €', 'Ø 25 ct/kWh'])
    expect(root.querySelector('[data-layout-action="open-picker"]')).not.toBeNull()
    await click('[data-item="pv_today::"] [data-layout-action="remove"]')
    expect(root.querySelector('#overview-layout-status')?.textContent).toBe('Ungespeicherte Änderungen an der Anordnung.')
    await click('[data-layout-action="save"]')
    expect(calls.find(([, values]) => values['layout'])).toEqual(['overview', { layout: [{ id: 'flow' }, { id: 'grid' }, { id: 'cost', period: 'month', consumer: 'heat' }] }])
    expect(location.hash).toBe('#overview')
  })

  it('cancels without saving and restores the stored arrangement', async () => {
    const request = vi.fn(async () => ({}))
    const page = open(base({ overview: { layout, default: [{ id: 'flow' }], consumers } }), 'de', request as unknown as BackendRequest)
    await page.edit(true)
    await click('[data-item="flow::"] [data-layout-action="remove"]')
    expect(items()).toEqual(['pv_today::', 'grid::'])
    await click('[data-layout-action="reset"]')
    expect(items()).toEqual(['flow::'])
    await click('[data-layout-action="cancel"]')
    expect(location.hash).toBe('#overview')
    await page.edit(false)
    expect(request).not.toHaveBeenCalledWith('overview', expect.objectContaining({ layout: expect.anything() }))
    await page.edit(true)
    expect(items()).toEqual(['pv_today::', 'flow::', 'grid::'])
  })
})

describe('EOS plan: price band, heat pump band and range', () => {
  const time = (hours: number) => NOW + hours * HOUR
  const iso = (hours: number) => new Date(time(hours)).toISOString()
  /** Grid price of the slot that starts `hour` hours after now, 20 … 32 ct/kWh. */
  const price = (hour: number) => 20 + (((hour + 3) * 7) % 13 + 13) % 13
  const priceRows = (from: number, to: number) => Array.from({ length: to - from }, (_, index) => ({ time: iso(from + index), end: iso(from + index + 1), price: price(from + index) }))
  const hourly = (from: number, to: number, value: (hour: number) => number) => Array.from({ length: to - from + 1 }, (_, index): [number, number] => [time(from + index), value(from + index)])
  const interval = (from: number, to: number, mode: string, kind: 'history' | 'plan', effect?: string) => ({ start: time(from), end: time(to), mode, kind, ...(effect ? { effect } : {}) })

  /** Battery and car plan of the next 24 hours, hourly prices: what the backend puts into the snapshot. */
  const full = () => base({
    // The plan's own price slots start at "now", as the backend delivers them; the hours gone come from the overview.
    forecast: priceRows(0, 24),
    mode_timeline: {
      battery: [
        interval(-3, 0, 'SELF_CONSUMPTION', 'history'),
        interval(0, 4, 'NON_EXPORT', 'plan', 'hold'),
        interval(4, 8, 'FORCED_CHARGE', 'plan', 'charge_grid'),
        interval(8, 24, 'SELF_CONSUMPTION', 'plan'),
      ],
      car: [interval(2, 6, 'CHARGING', 'plan')],
    },
  })
  /** The forecast overview: heat pump plan for 48 hours, measured power of the past, prices for three days. */
  const forecastOverview = (estimatedFrom = 36) => ({
    status: 'available',
    fetched_at: iso(0),
    overview: {
      price: {
        unit: 'ct/kWh',
        price: hourly(-3, 47, hour => (hour < 24 ? price(hour) : 25)),
        estimated_from: time(estimatedFrom),
        estimate_beyond_horizon: hourly(48, 71, () => 30),
        daily: [],
      },
      battery: { batteries: [{ battery_id: 'akku', modes: hourly(24, 47, hour => (hour < 30 ? 1 : 0)).map(([stamp, flag]) => [stamp, flag ? 'forced_charge' : 'self_consumption']) }] },
      heat: {
        zones: [{
          zone_id: 'wohnzimmer',
          source_id: 'klima',
          room_target: [],
          power_planned: hourly(-3, 48, hour => (((hour % 4) + 4) % 4 === 1 ? 800 : 0)),
          power_measured: [[time(-3), 600], [time(-2), 0], [time(-1), 700], [time(1), 900]],
        }],
        absences: null,
      },
    },
  })
  const bandIds = () => [...root.querySelectorAll<HTMLElement>('#plan-panel [data-band]')].map(item => item.dataset['band'])
  const ranges = () => [...root.querySelectorAll('#plan-panel .plan-ranges button')].map(item => item.textContent)
  const nowAt = () => Number.parseFloat(root.querySelector<HTMLElement>('#plan-panel .band-lines .plan-now')?.style.left ?? '')
  const detail = () => root.querySelector('#plan-panel .mode-detail')?.textContent
  const choose = async (hours: number) => {
    root.querySelector<HTMLButtonElement>(`#plan-panel .plan-ranges [data-range="${hours}"]`)!.click()
    await flush()
  }

  it('draws only the battery for a minimal setup: no price, no heat pump, no range switch', async () => {
    open(base({
      features: { car: false, heat: false },
      mode_timeline: { battery: [interval(-3, 0, 'SELF_CONSUMPTION', 'history'), interval(0, 10, 'NON_EXPORT', 'plan', 'hold')] },
    }), 'de', undefined, { status: 'unavailable', overview: null, fetched_at: null })
    await flush()
    expect(bandIds()).toEqual(['battery'])
    expect(root.querySelector('#plan-panel .plan-ranges')).toBeNull()
    expect(root.querySelector('#plan-panel .band-outlook')).toBeNull()
    expect(root.querySelector('#plan-panel .price-scale')).toBeNull()
    // The usual window: 3 h of history and 24 h of plan.
    expect(nowAt()).toBeCloseTo(11.11, 1)
    expect([...root.querySelectorAll('#plan-panel .mode-legend span')].map(item => item.textContent)).toEqual(['Normalbetrieb oder aus', 'Hält Ladestand'])
  })

  it('shows price, battery, car and heat pump on one time axis for a full setup', async () => {
    open(full(), 'de', undefined, forecastOverview())
    await flush()
    expect(bandIds()).toEqual(['price', 'battery', 'car', 'heat/klima'])
    expect([...root.querySelectorAll('#plan-panel .band-name span')].map(item => item.textContent)).toEqual(['Netzstrompreis', 'Hausspeicher', 'E-Auto', 'Wärmepumpe'])
    expect(root.querySelector('#plan-panel [data-band="heat/klima"] .band-name')?.getAttribute('href')).toBe('#heat')
    // Prices from 3 h ago to 24 h ahead, shaded from the cheapest to the most expensive slot.
    const cells = [...root.querySelectorAll<HTMLElement>('#plan-panel .price-cell')]
    expect(cells).toHaveLength(27)
    const levels = cells.map(cell => Number(cell.style.getPropertyValue('--level')))
    expect(Math.min(...levels)).toBe(0)
    expect(Math.max(...levels)).toBe(1)
    // The cheapest slot is the palest, the most expensive the strongest (a reversed scale would explain nothing).
    const levelOf = (cents: number) => Number(cells.find(cell => cell.getAttribute('aria-label')?.endsWith(`· ${cents} ct/kWh`))?.style.getPropertyValue('--level'))
    expect(levelOf(20)).toBe(0)
    expect(levelOf(32)).toBe(1)
    expect(root.querySelector('#plan-panel .price-scale')?.textContent).toBe('Strompreis: blass = günstig (20 ct/kWh), kräftig = teuer (32 ct/kWh)')
    // One axis for all bands: a single "now" line at 3 h of 27 h.
    expect(root.querySelectorAll('#plan-panel .plan-now')).toHaveLength(1)
    expect(nowAt()).toBeCloseTo(11.11, 1)
    expect([...root.querySelectorAll('#plan-panel .mode-legend span')].map(item => [item.textContent, item.querySelector<HTMLElement>('i')?.dataset['tone']])).toEqual([
      ['Strompreis: blass = günstig (20 ct/kWh), kräftig = teuer (32 ct/kWh)', undefined],
      ['Normalbetrieb oder aus', 'normal'], ['Hält Ladestand', 'hold'], ['Netzladen', 'grid'], ['Auto lädt', 'car'],
      ['Wärmepumpe geplant', 'heat'], ['Wärmepumpe gemessen', 'actual'],
    ])
  })

  it('shows the planned heat power as blocks and the measured power of the past as thin bars', async () => {
    open(full(), 'de', undefined, forecastOverview())
    await flush()
    const planned = [...root.querySelectorAll<HTMLElement>('[data-band="heat/klima"] .plan-bar.planned')]
    // 800 W every fourth hour: 3 h ago, then 1, 5, 9, 13, 17 and 21 h ahead; only the one of the past is not in the future.
    expect(planned).toHaveLength(7)
    expect(planned.map(item => item.classList.contains('future'))).toEqual([false, true, true, true, true, true, true])
    // Only what has happened is measured: the value after "now" and the zero are left out.
    const actual = [...root.querySelectorAll<HTMLElement>('[data-band="heat/klima"] .plan-bar.actual')]
    expect(actual).toHaveLength(2)
    actual.forEach(item => expect(Number(item.style.getPropertyValue('--start')) + Number(item.style.getPropertyValue('--duration'))).toBeLessThanOrEqual(3 / 27 + 1e-9))
    planned[1]!.click()
    await flush()
    expect(detail()).toBe(`Wärmepumpe · Geplant · 14:00 – 15:00 · 800 W · 0,8 kWh · ${price(1)} ct/kWh`)
    actual[0]!.click()
    await flush()
    expect(detail()).toBe(`Wärmepumpe · Gemessen · 10:00 – 11:00 · 600 W · 0,6 kWh · ${price(-3)} ct/kWh`)
  })

  it('names the price of a slot when it is tapped', async () => {
    open(full(), 'de', undefined, forecastOverview())
    await flush()
    root.querySelectorAll<HTMLButtonElement>('#plan-panel .price-cell')[3]!.click()
    await flush()
    expect(detail()).toBe(`Strompreis · 13:00 bis 14:00 · ${price(0)} ct/kWh`)
  })

  it('switches between 12 h, 24 h and 3 days and draws what lies beyond 24 h paler', async () => {
    open(full(), 'de', undefined, forecastOverview())
    await flush()
    expect(ranges()).toEqual(['12 h', '24 h', '3 Tage'])
    expect(root.querySelector('#plan-panel .plan-ranges [aria-pressed="true"]')?.textContent).toBe('24 h')
    expect(root.querySelector('#plan-panel .band-outlook')).toBeNull()
    await choose(72)
    // The plan ends 49 h ahead: the window is 3 h of history and 49 h of plan, the outlook starts at 24 h.
    expect(nowAt()).toBeCloseTo(5.77, 1)
    expect(Number.parseFloat(root.querySelector<HTMLElement>('#plan-panel .band-outlook')?.style.left ?? '')).toBeCloseTo(51.92, 1)
    expect(root.querySelector('#plan-panel .plan-outlook-note')?.textContent).toMatch(/grobe Vorschau/)
    expect([...root.querySelectorAll('#plan-panel .band-dayname')].map(item => item.textContent)).toEqual(['Heute', 'Morgen', 'Freitag'])
    const cells = [...root.querySelectorAll<HTMLElement>('#plan-panel .price-cell')]
    expect(cells).toHaveLength(52)
    // Published prices end at 36 h; what follows (and the estimate beyond the series) is marked as estimated.
    expect(cells.filter(cell => cell.classList.contains('estimated'))).toHaveLength(13)
    cells.at(-1)!.click()
    await flush()
    expect(detail()).toMatch(/geschätzt$/)
    // The battery plan goes on with the forecast overview: two stretches of one mode each.
    expect(root.querySelectorAll('#plan-panel [data-band="battery"] .mode-segment')).toHaveLength(4 + 2)
    await choose(12)
    expect(nowAt()).toBeCloseTo(20.0, 1)
    expect(root.querySelector('#plan-panel .band-outlook')).toBeNull()
    expect(root.querySelectorAll('#plan-panel .price-cell')).toHaveLength(15)
  })

  it('offers only the ranges the plan reaches and falls back when it shrinks', async () => {
    const plan = (hours: number) => base({ mode_timeline: { battery: [interval(-3, 0, 'SELF_CONSUMPTION', 'history'), interval(0, hours, 'NON_EXPORT', 'plan', 'hold')] } })
    const page = open(plan(14), 'en')
    await flush()
    expect(ranges()).toEqual(['12 h', '24 h'])
    // Without a choice the plan shows the usual 24 hours, as before.
    expect(nowAt()).toBeCloseTo(11.11, 1)
    await choose(12)
    expect(nowAt()).toBeCloseTo(20.0, 1)
    await page.update(plan(10))
    // Nothing to choose any more: the usual 24 hours again.
    expect(root.querySelector('#plan-panel .plan-ranges')).toBeNull()
    expect(nowAt()).toBeCloseTo(11.11, 1)
    await page.update(plan(30))
    expect(ranges()).toEqual(['12 h', '24 h', '3 days'])
  })

  it('fills the hours gone from the forecast overview and marks estimated slots inside the plan', async () => {
    open(full(), 'de', undefined, forecastOverview(20))
    await flush()
    // The plan's price slots start at "now"; the first 3 cells are the hours before.
    const cells = [...root.querySelectorAll<HTMLElement>('#plan-panel .price-cell')]
    expect(cells.slice(0, 3).map(cell => cell.getAttribute('aria-label'))).toEqual([
      `Strompreis · 10:00 bis 11:00 · ${price(-3)} ct/kWh`,
      `Strompreis · 11:00 bis 12:00 · ${price(-2)} ct/kWh`,
      `Strompreis · 12:00 bis 13:00 · ${price(-1)} ct/kWh`,
    ])
    // EOS marks everything from 20 h ahead as estimated, also the slots of the plan itself.
    expect(root.querySelectorAll('#plan-panel .price-cell.estimated')).toHaveLength(4)
  })

  it('does not stretch a measured value over a gap in the measurements', async () => {
    const answer = forecastOverview()
    ;(answer.overview.heat.zones[0] as { power_measured: unknown }).power_measured = [[time(-3), 600], [time(-2.75), 500], [time(-2.5), 400], [time(-1), 700]]
    open(full(), 'de', undefined, answer)
    await flush()
    const actual = [...root.querySelectorAll<HTMLElement>('.plan-bar.actual')]
    expect(actual).toHaveLength(4)
    // Quarter hours: the value before the gap lasts a quarter hour, not the 90 minutes up to the next value.
    expect(Number(actual[2]!.style.getPropertyValue('--duration'))).toBeCloseTo(0.25 / 27, 6)
    actual[2]!.click()
    await flush()
    expect(detail()).toMatch(/^Wärmepumpe · Gemessen · 10:30 – 10:45 · 400 W · 0,1 kWh · /)
  })

  it('draws a band per heat source and names the bands by their source', async () => {
    const answer = forecastOverview()
    const zones = answer.overview.heat.zones
    zones.push({ ...zones[0]!, zone_id: 'schlafzimmer', source_id: 'fbh', power_measured: [] } as typeof zones[number])
    open(full(), 'de', undefined, answer)
    await flush()
    expect(bandIds()).toEqual(['price', 'battery', 'car', 'heat/klima', 'heat/fbh'])
    expect([...root.querySelectorAll('#plan-panel [data-band^="heat"] .band-name span')].map(item => item.textContent)).toEqual(['Wärmepumpe · klima', 'Wärmepumpe · fbh'])
  })

  it('shows the battery and car at once and adds the heat pump and the earlier prices when the forecast overview arrives', async () => {
    let answer!: (value: unknown) => void
    const pending = new Promise(resolve => { answer = resolve })
    open(full(), 'de', undefined, pending)
    await flush()
    // Without the answer: the plan's own price slots (24 h ahead), battery and car.
    expect(bandIds()).toEqual(['price', 'battery', 'car'])
    expect(root.querySelectorAll('#plan-panel .price-cell')).toHaveLength(24)
    answer(forecastOverview())
    await flush()
    expect(bandIds()).toEqual(['price', 'battery', 'car', 'heat/klima'])
    expect(root.querySelectorAll('#plan-panel .price-cell')).toHaveLength(27)
  })

  it('shares one read of the forecast overview with the page and tries again when the answer had none', async () => {
    const page = open(full(), 'de', undefined, forecastOverview())
    await flush()
    expect(page.forecastReads()).toBe(1)
    // A new snapshot of the panel does not read it again within the five minutes the answer stays fresh.
    await page.update({})
    expect(page.forecastReads()).toBe(1)
    reset()
    const failed = open(full(), 'de', undefined, { status: 'unsupported', overview: null, fetched_at: null })
    await flush()
    expect(failed.forecastReads()).toBe(1)
    expect(bandIds()).toEqual(['price', 'battery', 'car'])
  })

  it('leaves out the heat pump when EOS has no heat plan or the heat pump is switched off', async () => {
    const withoutHeat = forecastOverview()
    ;(withoutHeat.overview as { heat: unknown }).heat = null
    open(full(), 'de', undefined, withoutHeat)
    await flush()
    expect(bandIds()).toEqual(['price', 'battery', 'car'])
    reset()
    open({ ...full(), features: { car: true, heat: false } }, 'de', undefined, forecastOverview())
    await flush()
    expect(bandIds()).toEqual(['price', 'battery', 'car'])
    reset()
    // Without the forecast overview the plan shows what the snapshot holds: price, battery and car.
    open(full(), 'de', undefined, { status: 'unavailable', overview: null, fetched_at: null })
    await flush()
    expect(bandIds()).toEqual(['price', 'battery', 'car'])
    expect(ranges()).toEqual(['12 h', '24 h'])
  })

  describe('cost split under the plan', () => {
    const withParts = (parts: unknown) => ({ ...forecastOverview(), plan_value: parts })
    const rows = () => [...root.querySelectorAll('#plan-panel [data-cost-row]')].map(row => [...row.children].map(cell => cell.textContent?.replace(/\s+/g, ' ').trim()))
    const fold = () => root.querySelector<HTMLDetailsElement>('#plan-panel [data-cost]')

    it('folds what the objective is made of, in plain words, the credit for the battery as the power of the outlook and the charge at its end', async () => {
      localStorage.clear()
      const { messages } = open(full(), 'de', undefined, withParts(planValue()))
      await flush()
      expect(fold()?.open).toBe(false)
      expect(fold()?.querySelector('summary')?.textContent?.trim()).toBe('Wie setzt sich das zusammen?')
      expect(fold()?.querySelector('.footnote')?.textContent).toBe(messages['plan.cost_intro'])
      expect(rows()).toEqual([
        ['Stromkosten bis zum Planende', '+8,30 €'],
        ['Strom im Ausblick nach dem Planende (bis 72 h nach Planstart)', '+6,00 €'],
        ['Wert der Akkuladung am Ende des Ausblicks', '−2,80 €'],
        ['Summe, die der Plan klein hält', '11,50 €'],
      ])
      expect(fold()?.querySelector('[data-cost-row="total_eur"]')?.classList.contains('total')).toBe(true)
      // Opening it is not remembered: the plan stays as calm as it was.
      fold()!.open = true
      fold()!.dispatchEvent(new Event('toggle'))
      await flush()
      expect(localStorage.length).toBe(0)
    })

    it('does not touch the list of what happens next', async () => {
      open(full(), 'de', undefined, withParts(planValue()))
      await flush()
      expect(root.querySelectorAll('#plan-panel .next-details')).toHaveLength(1)
      expect(root.querySelector('#plan-panel .next-details')?.hasAttribute('data-cost')).toBe(false)
    })

    it('is absent without parts, with parts that are all zero and while EOS has no overview', async () => {
      open(full(), 'de', undefined, forecastOverview())
      await flush()
      expect(fold()).toBeNull()
      reset()
      open(full(), 'de', undefined, withParts({ terminal: null, objective: { balance_eur: 0, terminal_value_eur: 0, total_eur: 0 } }))
      await flush()
      expect(fold()).toBeNull()
      reset()
      open(full(), 'de', undefined, withParts(null))
      await flush()
      expect(fold()).toBeNull()
      reset()
      open(full(), 'de', undefined, { status: 'unavailable', overview: null, fetched_at: null })
      await flush()
      expect(fold()).toBeNull()
    })

    it('reads the names from the English pack', async () => {
      open(full(), 'en', undefined, withParts(planValue()))
      await flush()
      expect(fold()?.querySelector('summary')?.textContent?.trim()).toBe('How does this add up?')
      expect(rows()[2]).toEqual(['Value of the battery charge at the end of the outlook', '−€2.80'])
    })
  })

  it('lets the overview and the Forecasts page use one loader, so EOS is asked once for both', () => {
    const host = hostOf(testContext({ code: 'de', snapshot: base() as PanelSnapshot, request: (async () => ({})) as BackendRequest, now: NOW }))
    const snapshot = shallowRef(base() as never)
    const loader = useForecastOverview(host)
    expect(createOverviewStore(host, snapshot, shallowRef(NOW), '', loader).forecast).toBe(loader)
    expect(createForecastsStore(host, snapshot, loader).loader).toBe(loader)
  })

  it('counts a heat pump plan as a plan when the battery has none', async () => {
    open(base({ features: { car: false, heat: true } }), 'de', undefined, forecastOverview())
    await flush()
    // The prices of the forecast overview explain the heat pump plan as well.
    expect(bandIds()).toEqual(['price', 'heat/klima'])
    expect(root.querySelector('#plan-panel > .footnote')).toBeNull()
    reset()
    // Neither a plan nor a heat pump: no bands, and the plan says so.
    const { text, messages } = open(base({ features: { car: false, heat: true } }), 'de', undefined, { status: 'unavailable', overview: null, fetched_at: null })
    await flush()
    expect(bandIds()).toEqual([])
    expect(text('#plan-panel > .footnote')).toBe(messages['plan.no_valid'])
  })

  it('says that EOS has planned when there is nothing to switch yet, keeps the link and offers no range', async () => {
    // A fresh installation: EOS answers with a valid plan without any instruction; no storage, vehicle or heat pump is set up.
    // The forecast overview carries a battery plan for three days all the same.
    const fresh = () => base({ features: { car: false, heat: false }, eos_status: 'plan_available', forecast: priceRows(0, 24) })
    for (const code of ['de', 'en'] as const) {
      reset()
      const { text, messages } = open({ ...fresh(), battery_group: { battery_count: 0 } }, code, undefined, forecastOverview())
      await flush()
      expect(text('#plan-panel > .footnote')).toBe(messages['plan.nothing_to_switch'])
      expect(text('#plan-panel .plan-link')).toBe(messages['plan.appliances_link'])
      expect(root.querySelector('#plan-panel .plan-link')?.getAttribute('href')).toBe('#appliances')
      expect(bandIds()).toEqual([])
      expect(root.querySelector('#plan-panel .plan-ranges')).toBeNull()
    }
    // The same without any word about the storage: no plan of the storage, so nothing to choose from either.
    reset()
    open(fresh(), 'de', undefined, forecastOverview())
    await flush()
    expect(root.querySelector('#plan-panel .plan-ranges')).toBeNull()
  })

  it('keeps saying that there is no valid plan unless EOS reports one', async () => {
    for (const status of ['no_plan', 'fetch_failed', 'updating', undefined]) {
      reset()
      const { text, messages } = open(base({ features: { car: false, heat: false }, eos_status: status, battery_group: { battery_count: 0 } }), 'de', undefined, forecastOverview())
      await flush()
      expect(text('#plan-panel > .footnote')).toBe(messages['plan.no_valid'])
    }
  })

  it('leaves the storage out of the plan while none is set up, and keeps it where one is', async () => {
    const data = (group: unknown) => ({ ...full(), battery_group: group })
    open(data({ battery_count: 0 }), 'de', undefined, forecastOverview())
    await flush()
    // The car's plan is a plan: its band and the ranges stay, the battery's band goes.
    expect(bandIds()).toEqual(['price', 'car', 'heat/klima'])
    expect(root.querySelector('#plan-panel > .footnote')).toBeNull()
    for (const group of [{ battery_count: 1 }, undefined, null]) {
      reset()
      open(data(group), 'de', undefined, forecastOverview())
      await flush()
      expect(bandIds()).toEqual(['price', 'battery', 'car', 'heat/klima'])
      expect(ranges()).toEqual(['12 h', '24 h', '3 Tage'])
    }
  })
})

describe('the overview of an installation without a storage', () => {
  const layout = [{ id: 'pv_today' }, { id: 'battery' }, { id: 'battery_outlook' }, { id: 'battery_energy', period: 'year' }, { id: 'grid' }, { id: 'flow' }, { id: 'plan' }]
  const none = { battery_group: { battery_count: 0 } }
  const titles = () => [...root.querySelectorAll('.overview-kpis > div > :first-child')].map(item => item.textContent)
  const items = () => [...root.querySelectorAll<HTMLElement>('[data-item]')].map(item => item.dataset['item'])
  const data = (values: Record<string, unknown> = {}) => base({ pv_today_kwh: 3, overview: { layout, default: layout, consumers: [{ key: 'total' }] }, ...values })

  it('shows no storage card, no storage node in the flow and no storage band in the plan', async () => {
    const { messages, node } = open(data(none), 'de')
    await flush()
    expect(titles()).toEqual([messages['metric.pv_today'], messages['metric.grid_connection']])
    expect(root.textContent).not.toContain(messages['overview.kind_battery_outlook'])
    expect(node('battery')).toBeNull()
    expect(node('solar')).not.toBeNull()
    expect(node('grid')).not.toBeNull()
    expect(root.querySelector('#plan-panel [data-band="battery"]')).toBeNull()
  })

  it('shows the storage card and node as before while a storage exists or the site says nothing', async () => {
    for (const group of [{ battery_count: 1 }, { battery_count: 2 }, null, undefined]) {
      reset()
      const { messages, node } = open(data({ battery_group: group, mode_timeline: { battery: [{ start: NOW, end: NOW + 4 * HOUR, mode: 'FORCED_CHARGE', kind: 'plan', effect: 'charge_grid' }] } }), 'de')
      await flush()
      expect(titles()).toEqual([messages['metric.pv_today'], messages['node.battery'], messages['overview.kind_battery_outlook'], 'Aus Akku dieses Jahr', messages['metric.grid_connection']])
      expect(node('battery')).not.toBeNull()
      expect(root.querySelector('#plan-panel [data-band="battery"]')).not.toBeNull()
    }
  })

  it('still lists the storage tiles in the arrangement mode, so they can be moved or removed', async () => {
    const page = open(data(none), 'de', (async () => ({})) as BackendRequest)
    await page.edit(true)
    expect(items()).toEqual(['pv_today::', 'battery::', 'battery_outlook::', 'battery_energy:year:', 'grid::', 'flow::', 'plan::'])
    await page.edit(false)
    expect(items()).toEqual([])
    expect(root.querySelector('.node[data-node="battery"]')).toBeNull()
  })
})
