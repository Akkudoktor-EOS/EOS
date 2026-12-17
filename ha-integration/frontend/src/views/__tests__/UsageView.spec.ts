import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { backend } from '@/test/backend'
import { flush, languagePack, testContext, type TestContext } from '@/test/host'
import { mountDayBalance, mountUsage } from '@/test/mount'
import type { Preferences } from '@/stores/usage'
import type { BackendRequest, PanelSnapshot } from '@/types/host'
import type { Report } from '@/types/usage'
import { slotsOf } from '@/utils/usageCharts'

const NOW = Date.parse('2026-11-18T12:00:00Z')
const MOUNT_ID = 'usage-root'
const de = languagePack('de').messages
const en = languagePack('en').messages
let root: HTMLElement

/** A new mount point: each page mounts its own app. */
function reset() {
  root?.remove()
  root = document.createElement('div')
  root.id = MOUNT_ID
  document.body.append(root)
}
beforeEach(reset)
afterEach(() => root.remove())

type Raw = { kwh: number; cost_eur: number | null; cost_unknown_kwh: number; seconds?: number; sources: Record<string, { kwh: number; cost_eur: number | null; cost_unknown_kwh: number }> }

/** A grid-only amount as the ledger stores it; the backend adds prices, shares and estimate markers. */
function amount(kwh: number, cost: number | null, unknown = 0): Raw {
  return {
    kwh, cost_eur: cost, cost_unknown_kwh: unknown, seconds: 3600,
    sources: Object.fromEntries(['pv', 'battery', 'grid', 'unknown'].map(source => [source,
      { kwh: source === 'grid' ? kwh : 0, cost_eur: source === 'grid' ? cost : 0, cost_unknown_kwh: source === 'grid' ? unknown : 0 }])),
  }
}
function pvAmount(kwh: number, cost = 0): Raw {
  const value = amount(kwh, cost)
  value.sources['grid'] = { kwh: 0, cost_eur: 0, cost_unknown_kwh: 0 }
  value.sources['pv'] = { kwh, cost_eur: cost, cost_unknown_kwh: 0 }
  return value
}
const report = (raw: object, consumers = ['house', 'heat', 'car']) => backend<Report>('report', raw, { consumers })

function memory(values: Record<string, string> = {}): Preferences & { values: Map<string, string> } {
  const map = new Map(Object.entries(values))
  return { values: map, getItem: key => map.get(key) ?? null, setItem: (key, value) => void map.set(key, value) }
}

function open(answer: (values: Record<string, unknown>) => unknown, options: { snapshot?: object; storage?: Preferences; code?: 'de' | 'en' } = {}) {
  const request = vi.fn(async (_action: string, values: Record<string, unknown> = {}) => answer(values)) as unknown as BackendRequest
  const context: TestContext = testContext({ code: options.code ?? 'de', snapshot: { zone: 'Europe/Berlin', ...options.snapshot } as PanelSnapshot, request, now: NOW })
  const page = mountUsage(context, MOUNT_ID, options.storage ?? memory({ 'eos-energiezentrale.billing-period': 'month' }))
  const $ = <T extends Element = HTMLElement>(selector: string) => root.querySelector<T>(selector)
  const text = (selector: string) => $(selector)?.textContent?.replace(/\s+/g, ' ').trim() ?? ''
  const kpis = () => [...root.querySelectorAll('.kpis > div')].map(card => [...card.children].map(item => item.textContent ?? ''))
  const click = async (selector: string) => {
    $(selector)?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flush()
  }
  return { request, context, page, $, text, kpis, click }
}

describe('report pages', () => {
  it.each(['de', 'en'] as const)('show dated base fee segments with daily precision in total and grid reports (%s)', async code => {
    const data = report({ period: 'month', date: '2026-11-01', end: '2026-12-01', base_start: '2026-11-01', base_days: 30,
      settings: { base_price_eur_month: 999, base_price_history: [
        { valid_from: '', period: 'month', amount_eur: 18.25 },
        { valid_from: '2026-11-15', period: 'day', amount_eur: 0.123456789 },
      ] }, consumers: { house: { total: amount(4, 1.2), bins: [] } } })
    const page = open(() => data, { code })
    for (const key of ['total', 'grid']) {
      page.page.show(key)
      await flush()
      const table = page.page.store.text.prices(key, data)
      const rows = table.rows.filter(row => row.label.includes('2026-11-'))
      expect(rows).toHaveLength(2)
      expect(rows[0]?.label).toContain('2026-11-01 – 2026-11-14')
      expect(rows[1]?.label).toContain('2026-11-15 – 2026-11-30')
      expect(rows[0]?.rate).toContain(code === 'de' ? '/Monat' : '/month')
      expect(rows[1]?.rate).toContain(code === 'de' ? '0,123457' : '0.123457')
      expect(rows[1]?.rate).toContain(code === 'de' ? '/Tag' : '/day')
      expect(rows[0]?.value).toContain(code === 'de' ? '8,40' : '8.40')
      expect(rows[1]?.value).toContain(code === 'de' ? '1,98' : '1.98')
      expect(page.text('.usage-two')).not.toContain('999')
    }
    page.page.show('house')
    await flush()
    expect(page.page.store.text.prices('house', data).rows.some(row => row.label.includes('2026-11-'))).toBe(false)
  })

  it.each(['de', 'en'] as const)('show savings in euros and percent on every report page (%s)', async code => {
    const messages = code === 'de' ? de : en
    const entry = (comparison: number, saving: number, percent: number | null) =>
      ({ comparison_eur: comparison, actual_eur: comparison - saving, saving_eur: saving, percent, estimated: false })
    const savings = { ...entry(10, 3.5, 35), car_eur: 2.25, other_eur: 1.25, car_actual_kwh: 12, car_baseline_kwh: 12, seconds: 86400,
      consumers: { car: entry(4, 2.25, 56.25), house: entry(5, 1, 20), heat: entry(1, 0.25, null) }, bins: [] }
    const data = report({ period: 'month', date: '2026-11-01', end: '2026-12-01', savings,
      consumers: { house: { total: amount(4, 1.2), bins: [] }, car: { total: amount(2, 0.5), bins: [] } } })
    const page = open(() => data, { code })
    const number = (value: string) => (code === 'de' ? value.replace('.', ',') : value)
    for (const [key, tag, rows] of [
      ['total', number('3.50'), [messages['usage.control_savings_car'], messages['usage.control_savings_other']]],
      ['grid', number('3.50'), [messages['usage.control_savings_scope_home']]],
      ['car', number('2.25'), []],
      ['house', number('1.00'), [messages['usage.control_savings_scope_shared']]],
    ] as const) {
      page.page.show(key)
      await flush()
      const panel = page.text('#usage-savings')
      expect(panel).toContain(messages['usage.control_savings'])
      expect(panel).toContain(messages['usage.control_savings_without'])
      expect(panel).toContain(messages['usage.control_savings_with'])
      for (const text of rows) expect(panel).toContain(text)
      expect(page.text('#usage-savings summary .tag')).toContain(tag)
    }
    page.page.show('total')
    await flush()
    expect(page.text('#usage-savings summary .tag')).toContain('35 %')
    // No percentage without a meaningful cost to compare with.
    page.page.show('heat')
    await flush()
    expect(page.text('#usage-savings summary .tag')).not.toContain('%')
    reset()
    const none = open(() => report({ period: 'month', date: '2026-11-01', end: '2026-12-01', savings: null,
      consumers: { house: { total: amount(4, 1.2), bins: [] } } }), { code })
    none.page.show('total')
    await flush()
    expect(none.$('#usage-savings')).toBeNull()
  })

  it.each(['de', 'en'] as const)('compare real operation with the simulation in figures and charts (%s)', async code => {
    const messages = code === 'de' ? de : en
    const home = (values: Partial<Record<string, number | null>>) => ({ load_kwh: 10, import_kwh: 4, export_kwh: 1, charge_kwh: 3, discharge_kwh: 2,
      cost_eur: 1.5, autarky_percent: 60, self_consumption_percent: 80, soc: 40, ...values })
    const vehicle = (soc: number) => ({ real_kwh: 4, sim_kwh: 6, real_cost_eur: 1, sim_cost_eur: 1.8, real_soc: soc, sim_soc: soc + 10 })
    const compare = (real: object, sim: object, car = vehicle(50)) => ({ pv_kwh: 5, real: home(real), sim: home({ direct_kwh: 2, battery_eur: 0.18, ...sim }),
      vehicle: car, other: { real_cost_eur: 0.5, sim_cost_eur: 0.7 } })
    const bin = (time: string, saving: number, cumulative: number, soc: number) => ({ time, comparison_eur: 1, actual_eur: 1 - saving, saving_eur: saving,
      percent: saving * 100, estimated: false, car_eur: 0, other_eur: saving, car_actual_kwh: 4, car_baseline_kwh: 6, seconds: 3600,
      cumulative_saving_eur: cumulative, compare: compare({ soc }, { soc: soc - 20, import_kwh: 5 }, vehicle(soc)) })
    const hours = ['2026-11-18T10:00:00+00:00', '2026-11-18T11:00:00+00:00']
    const savings = { comparison_eur: 2.5, actual_eur: 1.5, saving_eur: 1, percent: 40, estimated: false, car_eur: 0, other_eur: 1,
      car_actual_kwh: 8, car_baseline_kwh: 12, seconds: 7200, vehicle_pending: true,
      compare: compare({}, { import_kwh: 6, cost_eur: 2.5, autarky_percent: 40, soc: 10 }, { ...vehicle(60), real_kwh: 8, sim_kwh: 12 }),
      consumers: {}, bins: [bin(hours[0] as string, 0.4, 0.4, 50), bin(hours[1] as string, 0.6, 1, 60)] }
    const data = report({ period: 'day', date: '2026-11-18', end: '2026-11-19', hours, savings, consumers: { house: { total: amount(10, 1.5), bins: [] } } })
    const page = open(() => data, { code, storage: memory({ 'eos-energiezentrale.billing-period': 'day' }) })
    page.page.show('simulation')
    await flush()
    expect(page.text('.subnav [aria-current]')).toBe(messages['usage.simulation_nav'])
    expect(page.text('#usage h1')).toBe(messages['usage.simulation_title'])
    // Real cost, simulated cost, saving and autarky come from the backend.
    const cards = page.kpis()
    expect(cards.map(card => card[0])).toEqual([messages['usage.simulation_cost_real'], messages['usage.simulation_cost_sim'],
      messages['usage.control_savings_total'], messages['usage.simulation_autarky']])
    expect(cards[2]?.[1]).toContain('40 %')
    expect(cards[3]?.[1]).toBe('60 %')
    const table = page.text('.compare-table')
    for (const key of ['usage.simulation_real', 'usage.simulation_sim', 'usage.simulation_diff', 'usage.import', 'usage.simulation_discharge',
      'usage.simulation_self_consumption', 'usage.simulation_soc_end', 'usage.simulation_cost']) expect(table).toContain(messages[key])
    // Difference real − simulation: 4 kWh against 6 kWh grid import, 1.50 € against 2.50 €.
    const row = (label: string) => [...root.querySelectorAll('.compare-row')].find(item => item.firstElementChild?.textContent === label)?.textContent ?? ''
    expect(row(messages['usage.import'] as string)).toMatch(/−\s?2/)
    expect(row(messages['usage.simulation_cost'] as string)).toMatch(/−\s?€?1[.,]00/)
    expect(page.text('#simulation-report')).toContain(code === 'de' ? '0,18' : '0.18')
    // Vehicle charging and the rest of the home are listed separately: 8 kWh real against 12 kWh simulated.
    for (const key of ['usage.simulation_vehicle_energy', 'usage.simulation_vehicle_soc', 'usage.simulation_vehicle_cost',
      'usage.simulation_other_cost']) expect(table).toContain(messages[key])
    expect(row(messages['usage.simulation_vehicle_energy'] as string)).toMatch(/−\s?4/)
    expect(row(messages['usage.simulation_vehicle_soc'] as string)).toMatch(/60 %.*70 %/)
    expect(page.text('#simulation-report')).toContain(messages['usage.simulation_vehicle_pending'])
    // Day: costs, running saving, grid, battery SoC and the vehicle per hour.
    const titles = [...root.querySelectorAll('.compare-chart h3')].map(item => item.textContent)
    expect(titles).toEqual([messages['usage.simulation_cost_chart'], messages['usage.simulation_saving_chart'],
      messages['usage.simulation_grid_chart'], messages['usage.simulation_soc_chart'], messages['usage.simulation_vehicle_chart']])
    expect(root.querySelectorAll('.compare-chart .compare-line').length).toBe(5)
    const chart = (index: number) => root.querySelectorAll('.compare-chart')[index] as HTMLElement
    chart(3).querySelector('.compare-hit')?.dispatchEvent(new Event('pointerdown'))
    await flush()
    expect(chart(3).querySelector('.compare-readout')?.textContent).toMatch(/50 %.*30 %/)
    // The vehicle chart: charged energy as bars, the SoC as lines on a right axis in percent.
    expect(chart(4).querySelectorAll('rect:not(.compare-hit)').length).toBe(4)
    expect([...chart(4).querySelectorAll('text')].map(item => item.textContent)).toContain('100 %')
    chart(4).querySelector('.compare-hit')?.dispatchEvent(new Event('pointerdown'))
    await flush()
    expect(chart(4).querySelector('.compare-readout')?.textContent).toMatch(/50 %.*60 %/)
    // The consumer report parts stay away from the simulation page.
    expect(page.$('#usage-charts')).toBeNull()
    expect(page.$('#usage-savings')).toBeNull()
    reset()
    const month = open(() => report({ period: 'month', date: '2026-11-01', end: '2026-12-01', savings: { ...savings, bins: [{ ...bin('2026-11-18', 1, 1, 50) }] },
      consumers: { house: { total: amount(10, 1.5), bins: [] } } }), { code })
    month.page.show('simulation')
    await flush()
    expect([...root.querySelectorAll('.compare-chart h3')].map(item => item.textContent)).toContain(messages['usage.simulation_discharge_chart'])
    reset()
    const none = open(() => report({ period: 'month', date: '2026-11-01', end: '2026-12-01', savings: null,
      consumers: { house: { total: amount(4, 1.2), bins: [] } } }), { code })
    none.page.show('simulation')
    await flush()
    expect(none.text('#simulation-report')).toBe(messages['usage.simulation_empty'])
  })

  it('show total consumption for every period from backend totals, without ledger rows as consumers', async () => {
    for (const period of ['day', 'month', 'year'] as const) {
      const stamp = period === 'day' ? '2026-02-01T00:00:00+00:00' : period === 'month' ? '2026-02-01' : '2026-02'
      const data = report({
        date: '2026-02-01', end: period === 'year' ? '2027-01-01' : period === 'month' ? '2026-03-01' : '2026-02-02', hours: [stamp],
        consumers: { house: { total: amount(4, 1), bins: [{ time: stamp, ...amount(4, 1) }] }, export: { total: amount(999, 999), bins: [] }, storage: { total: amount(999, 999), bins: [] } },
      })
      const page = open(() => data, { storage: memory({ 'eos-energiezentrale.billing-period': period }) })
      page.page.show('total')
      await flush()
      expect(page.request).toHaveBeenCalledWith('accounting', { period, date: '2026-11-18' })
      expect(page.text('#usage h1')).toBe(de['usage.total_title'])
      expect(page.$<HTMLAnchorElement>('.d-head .back')?.getAttribute('href')).toBe('#overview')
      expect(page.kpis()[0]?.[1]).toBe('4 kWh')
      expect(page.text('#usage-charts title')).toMatch(/4 kWh.*Ø 25 ct\/kWh/)
      expect(page.text('.usage-two')).toContain(de['usage.net'])
      expect(page.text('#usage-charts') + page.text('#usage-table')).not.toMatch(/999/)
      reset()
    }
  })

  it('place the backend unit price under the cost figure of every consumer and mark estimates', async () => {
    for (const key of ['house', 'heat', 'car', 'car/one']) {
      const data = report({ date: '2026-02-01', end: '2026-03-01', consumers: { [key]: { total: amount(4, 1), bins: [] } } }, ['house', 'heat', 'car', key])
      const page = open(() => data, { snapshot: { vehicles: [{ id: 'one', name: 'Auto One' }, { id: 'two', name: 'Two' }] } })
      page.page.show(key)
      await flush()
      expect(page.kpis()[2]?.[1]).toMatch(/1,00/)
      expect(page.kpis()[2]?.[2]).toBe('Ø 25 ct/kWh')
      expect(page.text('#usage-table')).toContain('25 ct/kWh')
      expect(page.$('.d-head .back')?.getAttribute('href')).toBe(key.startsWith('car') ? '#car' : '#overview')
      if (key === 'car/one') expect(page.text('#usage h1')).toBe('Auto One')
      reset()
    }
    const partial = report({ date: '2026-02-01', end: '2026-03-01', consumers: { house: { total: amount(4, 0.6, 2), bins: [{ time: '2026-02-01', ...amount(4, 0.6, 2) }] } } })
    const page = open(() => partial)
    page.page.show('house')
    await flush()
    // 0.60 € is only the known part; the average of the priced energy is an estimate.
    expect(page.kpis()[2]?.[2]).toBe('Ø ≈ 30 ct/kWh')
    expect(page.text('.usage-two > details:first-child summary .tag')).toBe('Ø ≈ 30 ct/kWh')
    expect(page.text('.usage-two > details:first-child .ph')).toBe('Ø ≈ 30 ct/kWh')
    expect(page.kpis()[2]?.[1]).toContain(de['billing.known_portion'])
    expect(page.text('#usage-charts title')).toContain('Ø ≈ 30 ct/kWh')
    expect(page.text('#usage > details:last-of-type')).toContain(de['billing.estimated_average_note'])
  })

  it.each(['day', 'month', 'year'] as const)('show the weighted all-source price above the breakdown of each %s report', async period => {
    const mixed = amount(4, 1.1)
    mixed.sources['pv'] = { kwh: 1, cost_eur: 0.1, cost_unknown_kwh: 0 }
    mixed.sources['battery'] = { kwh: 1, cost_eur: 0.2, cost_unknown_kwh: 0 }
    mixed.sources['grid'] = { kwh: 2, cost_eur: 0.8, cost_unknown_kwh: 0 }
    const data = report({
      period, date: period === 'year' ? '2026-01-01' : '2026-02-01',
      end: period === 'year' ? '2027-01-01' : period === 'day' ? '2026-02-02' : '2026-03-01',
      base_days: 28, settings: { base_price_eur_month: 18.25 },
      consumers: {
        ...Object.fromEntries(['house', 'heat', 'car', 'car/one'].map(key => [key, { total: mixed, bins: [] }])),
        export: { total: pvAmount(2, 0.16), bins: [] },
        storage: { total: amount(100, 40), bins: [] },
      },
    })
    for (const key of ['house', 'heat', 'car', 'car/one', 'total']) {
      const page = open(() => data, { storage: memory({ 'eos-energiezentrale.billing-period': period }) })
      page.page.show(key)
      await flush()
      // (0.10 EUR PV + 0.20 EUR battery + 0.80 EUR grid) / 4 kWh, rather than the 40 ct grid tariff.
      expect(page.text('.usage-two > details:first-child summary .tag')).toBe('Ø 27,5 ct/kWh')
      expect(page.text('.usage-two > details:first-child .ph')).toBe('Ø 27,5 ct/kWh')
      expect(page.text('.usage-two > details:first-child')).toContain('40 ct/kWh')
      reset()
    }
  })

  it('leave the average price unavailable when the consumption has no known costs', async () => {
    const data = report({ date: '2026-02-01', end: '2026-03-01', consumers: { house: { total: amount(4, 0, 4), bins: [] } } })
    const page = open(() => data)
    page.page.show('house')
    await flush()
    expect(page.text('.usage-two > details:first-child summary .tag')).toBe('Ø — ct/kWh')
    expect(page.text('.usage-two > details:first-child .ph')).toBe('Ø — ct/kWh')
  })

  it('mark the grid cost as incomplete when the storage charged from the grid at an unknown price', async () => {
    const stamp = '2026-02-01'
    const data = report({
      date: stamp, end: '2026-03-01', base_days: 28, settings: { base_price_eur_month: 10 },
      consumers: {
        house: { total: amount(4, 1.2), bins: [{ time: stamp, ...amount(4, 1.2) }] },
        storage: { total: amount(1, 0, 1), bins: [{ time: stamp, ...amount(1, 0, 1) }] },
      },
    })
    const page = open(() => data)
    page.page.show('grid')
    await flush()
    // The consumers' costs are complete; the grid import of the storage is not.
    expect(data.balance?.cost_partial).toBe(false)
    expect(page.kpis()[1]?.[2]).toMatch(/^≈ 1,20/)
    expect(page.text('.usage-two')).toMatch(/≈ 1,20/)
  })

  it('show grid import above and feed-in below, prices and where the PV energy went', async () => {
    const stamp = '2026-02-01'
    const data = report({
      date: stamp, end: '2026-03-01', base_days: 28, settings: { base_price_eur_month: 10 },
      consumers: {
        house: { total: amount(4, 1.2), bins: [{ time: stamp, ...amount(4, 1.2) }] },
        export: { total: pvAmount(3, 0.24), bins: [{ time: stamp, ...pvAmount(3, 0.24) }] },
        storage: { total: amount(1, 0.3), bins: [{ time: stamp, ...amount(1, 0.3) }] },
      },
    })
    const storage = memory({ 'eos-energiezentrale.billing-period': 'month' })
    const page = open(() => data, { storage })
    page.page.show('grid')
    await flush()
    expect(page.text('#usage h1')).toBe(de['usage.grid_title'])
    expect(page.kpis()[0]?.[1]).toBe('3 kWh')
    expect(page.kpis()[1]?.[1]).toBe('5 kWh')
    expect(page.$('#usage-charts g')?.getAttribute('aria-label')).toMatch(new RegExp(`${de['usage.import']} 5 kWh \\([^)]*1,50[^)]*\\) · ${de['usage.feed_in']} 3 kWh \\(\\+[^)]*0,24`))
    expect(page.text('.chart-tools .tag')).toBe(de['usage.unit_day'])
    expect(page.text('.series-legend')).toContain(`↓ ${de['usage.feed_in']}`)
    expect(page.text('.usage-two')).toContain(de['usage.grid_balance']!)
    expect(page.text('.usage-two')).toContain('−0,24')
    expect(page.text('#usage-table')).toMatch(/3 kWh · 100 %/)
    expect(page.$('.usage-head .plan-link')?.getAttribute('href')).toBe('#grid')
    // The euro chart draws import cost up and feed-in credit down; only the drawing changes.
    await page.click('.chart-tools button:nth-child(3)')
    expect(page.$('#usage-charts svg')?.getAttribute('aria-label')).toBe(de['usage.grid_cost_chart'])
    expect(page.text('.chart-tools .tag')).toBe(de['usage.unit_eur_day'])
    expect(storage.values.get('eos-energiezentrale.billing-unit')).toBe('eur')
    expect(page.page.store.selectUnit('W')).toBe(false)
    page.page.show('house')
    await flush()
    expect(page.$('#usage-charts svg')?.getAttribute('aria-label')).toBe(de['billing.cost_chart'])
  })

  it('draw negative import costs below zero and give every amount one sign', async () => {
    const stamps = ['2026-02-01', '2026-02-02'] as const
    const data = report({
      date: stamps[0], end: '2026-03-01', base_days: 28,
      consumers: {
        house: { total: amount(8, 0.9), bins: [{ time: stamps[0], ...amount(4, 1.2) }, { time: stamps[1], ...amount(4, -0.3) }] },
        export: { total: pvAmount(3, -0.24), bins: [{ time: stamps[0], ...pvAmount(3, -0.24) }] },
      },
    })
    const page = open(() => data)
    page.page.show('grid')
    await flush()
    const { charts, text } = page.page.store
    const chart = charts.grid(data.balance?.bins ?? [], slotsOf(data, 'month', 'de-DE', 'Europe/Berlin'), true, { width: 1000 })
    const zero = chart?.axis.find(item => item.strong)?.y ?? 0
    const [first, second] = chart?.groups ?? []
    // Paying for the feed-in stacks on the import cost; being paid for the import points down.
    expect(first?.shapes[0]?.y).toBeLessThan(zero)
    expect(first?.shapes[1]).toMatchObject({ height: expect.closeTo((first?.shapes[0]?.height ?? 0) / 5, 3) })
    expect((first?.shapes[1]?.y ?? 0) + (first?.shapes[1]?.height ?? 0)).toBeCloseTo(first?.shapes[0]?.y ?? 0, 3)
    expect(second?.shapes[0]?.y).toBeCloseTo(zero, 3)
    expect(second?.shapes[0]?.height).toBeGreaterThan(10)
    // Below zero lies a credit for the import here, not feed-in: the axis keeps the sign and the legend names no direction.
    expect(chart?.axis.filter(item => item.y > zero).every(item => item.label.startsWith('-'))).toBe(true)
    page.page.store.unit.value = 'eur'
    await flush()
    expect(page.text('.series-legend')).not.toMatch(/[↑↓]/)
    page.page.store.unit.value = 'kwh'
    await flush()
    expect(page.text('.series-legend')).toContain('↑')
    const shown = [first?.tooltip, ...text.prices('grid', data).rows.map(row => row.value), text.figures('grid', data, 'month').kpis[0]?.context,
      text.fact({ id: 'max_export', time: stamps[0], unit: 'day', kwh: 3, eur: -0.24 }).tag].join(' | ')
    expect(shown).toContain('-0,24')
    expect(shown).not.toMatch(/[+−-]\s*[+−-]\d/)
  })

  it('say when the cost of a notable grid hour covers only its priced part', () => {
    const { text } = open(() => report({ date: '2026-02-01', end: '2026-03-01', consumers: {} })).page.store
    expect(text.fact({ id: 'max_import', time: '2026-02-01', unit: 'day', kwh: 2, eur: 0.3, cost_partial: true }).text).toContain(de['billing.known_portion'])
    expect(text.fact({ id: 'max_import', time: '2026-02-01', unit: 'day', kwh: 2, eur: 0.3 }).text).not.toContain(de['billing.known_portion'])
  })

  it('draw the power profile of a day in kW; costs and older days stay hourly', async () => {
    const hours = ['2026-11-18T08:00:00+00:00', '2026-11-18T09:00:00+00:00']
    const point = (time: string, pv: number, grid: number) => ({ time, house: { pv, battery: 0, grid, unknown: 0 }, total: { pv, battery: 0, grid, unknown: 0 }, grid: { import: grid, export: 0 } })
    const day = report({
      date: '2026-11-18', end: '2026-11-19', hours, base_days: 1, settings: {},
      consumers: { house: { total: amount(2, 0.6), bins: hours.map(time => ({ time, ...amount(1, 0.3) })) } },
      power_profile: { step_s: 120, gap_s: 600, points: [point(hours[0]!, 1500, 500), point('2026-11-18T08:02:00+00:00', 1200, 800), point('2026-11-18T09:30:00+00:00', 0, 2000)] },
    }) as Report
    let answer: Report = day
    const page = open(() => answer, { storage: memory({ 'eos-energiezentrale.billing-period': 'day', 'eos-energiezentrale.billing-unit': 'kw' }) })
    page.page.show('house')
    await flush()
    const svg = () => page.$('#usage-charts svg')
    expect(svg()?.getAttribute('aria-label')).toBe(de['usage.power_chart'])
    expect(page.text('.chart-tools .tag')).toBe(de['usage.unit_power'])
    // PV and grid as areas; the gap after 08:02 splits them (no PV at 09:30); hours stay tappable.
    expect(root.querySelectorAll('polygon.area')).toHaveLength(3)
    expect(root.querySelectorAll('[data-billing-bin]')).toHaveLength(2)
    expect(root.querySelector('[data-billing-bin]')?.getAttribute('aria-label')).toContain('1 kWh')
    expect(root.querySelector('#usage-charts title')).toBeNull()
    // The pointer readout names the time, the total and each source with power.
    const readout = page.page.store.charts.readout(day.power_profile!.points[0]!, 'house')
    expect(readout.title).toMatch(/2 kW$/)
    expect(readout.lines.map(([label, value]) => [label, value])).toEqual([[de['billing.pv'], '1,5 kW'], [de['billing.grid'], '0,5 kW']])
    const estimated = page.page.store.charts.readout({ ...day.power_profile!.points[0]!, source_estimated: true }, 'house')
    expect(estimated.title).toBe(readout.title)
    expect(estimated.lines.map(([, value]) => value)).toEqual(['≈ 1,5 kW', '≈ 0,5 kW'])
    expect(page.page.store.charts.readout(day.power_profile!.points[2]!, 'grid').lines.map(([label, value]) => [label, value])).toEqual([[de['usage.import'], '2 kW'], [de['usage.feed_in'], '0 kW']])
    // Costs stay bars on the day view as well.
    page.page.store.selectUnit('eur')
    await flush()
    expect(svg()?.getAttribute('aria-label')).toBe(de['billing.cost_chart'])
    expect(root.querySelector('polygon.area')).toBeNull()
    // kWh: the hourly bars; tapping an hour shows its values below the chart.
    page.page.store.selectUnit('kwh')
    await flush()
    expect(svg()?.getAttribute('aria-label')).toBe(de['billing.energy_chart'])
    await page.click('[data-billing-bin]')
    expect(page.$('[data-billing-bin]')?.getAttribute('aria-pressed')).toBe('true')
    expect(page.text('.chart-panel > .footnote')).toContain('1 kWh')
    // A day beyond the local history has no profile: kW shows the hourly bars with a note.
    answer = { ...day, power_profile: { points: [] } }
    page.page.store.selectUnit('kw')
    await page.page.store.load(true)
    await flush()
    expect(svg()?.getAttribute('aria-label')).toBe(de['billing.energy_chart'])
    expect(page.text('.chart-panel > .footnote')).toContain(de['usage.profile_hourly'])
  })

  it('show PV production by use, the forecast ahead and its power curve, never in euros', async () => {
    const hours = ['2026-11-18T10:00:00+00:00', '2026-11-18T11:00:00+00:00', '2026-11-18T12:00:00+00:00']
    const data = report({
      date: '2026-11-18', end: '2026-11-19', hours, base_days: 1, settings: {},
      consumers: { house: { total: pvAmount(3), bins: hours.slice(0, 2).map(time => ({ time, ...pvAmount(1.5) })) }, export: { total: pvAmount(1), bins: [{ time: hours[1], ...pvAmount(1) }] } },
      power_profile: { step_s: 120, gap_s: 600, points: [{ time: hours[0], solar: 2500, pv_flow: { house: 2500, car: 0, heat: 0, storage: 0, export: 0 }, pv_gap: { battery_pv: 0, battery_grid: 0, battery_unknown: 0, grid: 0, unknown: 0 }, house: { pv: 2500, battery: 0, grid: 0, unknown: 0 }, total: { pv: 2500, battery: 0, grid: 0, unknown: 0 }, grid: { import: 0, export: 0 } }] },
      pv_forecast: { bins: [{ time: hours[2], kwh: 2.2 }], points: [{ time: hours[2], end: '2026-11-18T13:00:00+00:00', w: 2200 }], kwh: 2.2, complete: true },
    })
    const page = open(() => data, { storage: memory({ 'eos-energiezentrale.billing-period': 'day', 'eos-energiezentrale.billing-unit': 'kwh' }) })
    page.page.show('pv')
    await flush()
    expect(page.text('#usage h1')).toBe(de['usage.pv_title'])
    expect(page.$('#usage-charts svg')?.getAttribute('aria-label')).toBe(de['usage.pv_chart'])
    expect(root.querySelectorAll('.forecast-bar')).toHaveLength(1)
    const labels = [...root.querySelectorAll('[data-billing-bin]')].map(item => item.getAttribute('aria-label')).join('\n')
    expect(labels).toContain(`${de['usage.pv_produced']} 2,5 kWh: ${de['usage.pv_to_house']} 1,5 kWh · ${de['usage.pv_to_export']} 1 kWh`)
    expect(labels).toContain(`${de['usage.pv_forecast']} 2,2 kWh`)
    expect(page.kpis()[0]?.[1]).toBe('4 kWh')
    expect(page.kpis()[3]?.[1]).toBe('2,2 kWh')
    expect(page.$<HTMLButtonElement>('.chart-tools button:nth-child(3)')?.hidden).toBe(true)
    page.page.store.selectUnit('kw')
    await flush()
    expect(page.$('#usage-charts svg')?.getAttribute('aria-label')).toBe(de['usage.pv_power_chart'])
    expect(root.querySelector('.forecast-line')).not.toBeNull()
    expect(root.querySelector('polygon.area')).not.toBeNull()
    page.page.store.selectUnit('eur')
    await flush()
    expect(page.$('#usage-charts svg')?.getAttribute('aria-label')).toBe(de['usage.pv_chart'])
  })

  it('stack PV uses above zero and the uncovered consumption below, battery by charging origin', async () => {
    const hour = '2026-11-18T10:00:00+00:00'
    const data = report({ date: '2026-11-18', end: '2026-11-19', hours: [hour], consumers: {} }) as Report
    const page = open(() => ({ ...data, balance: { ...(data.balance ?? {}), bins: [{ time: hour, pv_kwh: 3.5, pv_flow: { house: 1, car: 2, heat: 0, storage: 0.5, export: 0 }, pv_gap: { battery_pv: 0.6, battery_grid: 0.2, battery_unknown: 0, grid: 0.4, unknown: 0 } }] } }),
      { storage: memory({ 'eos-energiezentrale.billing-period': 'day', 'eos-energiezentrale.billing-unit': 'kwh' }) })
    page.page.show('pv')
    await flush()
    const fills = [...root.querySelectorAll<SVGRectElement>('[data-billing-bin] rect')].map(rect => rect.style.fill).filter(Boolean)
    expect(fills).toHaveLength(6)
    expect(fills.slice(0, 3)).toEqual(['var(--house)', 'var(--car)', 'var(--battery)'])
    expect(page.$('[data-billing-bin]')?.getAttribute('aria-label')).toContain(
      `${de['usage.pv_uncovered']}: ${de['usage.pv_gap_battery_pv']} 0,6 kWh · ${de['usage.pv_gap_battery_grid']} 0,2 kWh · ${de['usage.pv_gap_grid']} 0,4 kWh`)
    const readout = page.page.store.charts.readout({ time: hour, solar: 3500, pv_flow: { house: 1000, car: 2000, heat: 0, storage: 500, export: 0 }, pv_gap: { battery_pv: 600, battery_grid: 0, battery_unknown: 0, grid: 400, unknown: 0 } }, 'pv')
    expect(readout.lines.map(line => line[0])).toEqual([de['usage.pv_to_house'], de['usage.pv_to_car'], de['usage.pv_to_storage'], de['usage.pv_gap_battery_pv'], de['usage.pv_gap_grid']])
  })

  it('split own power by origin so grid-charged storage is not listed as own power', async () => {
    const part = (kwh: number, cost: number, price: number | null) => ({ kwh, cost_eur: cost, price_ct: price })
    const view = { grid_kwh: 1, grid_price_ct: 30, grid_cost_eur: 0.3, self_kwh: 4, self_price_ct: 10, self_cost_eur: 0.4, cost_available: true, cost_eur: 0.7,
      self_origin: { pv_direct: part(2, 0.2, 10), battery_pv: part(1, 0.11, 11), battery_grid: part(1, 0.33, 33), battery_unknown: part(0, 0, null) } }
    const page = open(() => ({ date: '2026-11-01', end: '2026-12-01', consumers: {}, views: { house: view } }))
    const prices = (data: object) => page.page.store.text.prices('house', { consumers: {}, ...data } as Report).rows.map(row => row.label).join('|')
    const labels = prices({ views: { house: view } })
    expect(labels).toMatch(new RegExp(`${de['usage.self_pv_direct']!.split('{')[0]}.*${de['usage.self_battery_pv']!.split('{')[0]}.*${de['usage.self_battery_grid']!.split('{')[0]}`))
    expect(labels).not.toContain(de['usage.self_power']!.split('{')[0])
    expect(prices({ views: { house: { ...view, self_origin: { ...view.self_origin, battery_unknown: part(0.5, 0.15, 30) } } } })).toContain(de['usage.self_battery_unknown']!.split('{')[0])
    // Reports without the split keep the combined row.
    expect(prices({ views: { house: { ...view, self_origin: undefined } } })).toContain(de['usage.self_power']!.split('{')[0])
  })

  it('word the facts the backend selected', () => {
    const page = open(() => ({}))
    const { fact } = page.page.store.text
    expect(fact({ id: 'best', time: '2026-02-03', unit: 'day', percent: 80 })).toMatchObject({ title: de['usage.fact_best_day'], tag: '80 %' })
    expect(fact({ id: 'savings', eur: -0.5, self_price_ct: 40, grid_price_ct: 30 }).title).toBe(de['usage.fact_extra_cost'])
    expect(fact({ id: 'savings', eur: -0.5, self_price_ct: 40, grid_price_ct: 30 }).tag).toMatch(/^-0,50/)
    expect(fact({ id: 'consumer', key: 'house', kwh: 2, cost_available: true, cost_eur: 0.5 }).href).toBe('#usage/house')
  })
})

describe('report values', () => {
  it('never present unknown costs as free and keep tiny costs visible', () => {
    const page = open(() => ({}))
    const { costValue, money, averageCostLabel } = page.page.store.text
    const value = (raw: object) => backend<Parameters<typeof costValue>[0]>('amount', raw)
    expect(costValue(value({ kwh: 5, cost_eur: 0, cost_unknown_kwh: 5 }))).toBe('—')
    expect(costValue(value({ kwh: 5, cost_eur: 1, cost_unknown_kwh: 2 }))).toMatch(/^≈/)
    expect(costValue(value({ kwh: 5, cost_eur: -1, cost_unknown_kwh: 0 }))).not.toMatch(/^≈/)
    expect(costValue(value({ kwh: 0.03, cost_eur: 0.009, cost_unknown_kwh: 0 }))).toMatch(/0,009/)
    expect(averageCostLabel(value({ kwh: 1, cost_eur: 0, cost_unknown_kwh: 1 }))).toBe('Ø — ct/kWh')
    expect(money(0.000001)).toMatch(/^< /)
    expect(money(-0.000001)).toMatch(/^> /)
    expect(money(0)).toMatch(/^0,00/)
  })

  it('label the unit price in German and English', () => {
    for (const [code, messages, label] of [['de', de, 'Ø 25 ct/kWh'], ['en', en, 'Avg 25 ct/kWh']] as const) {
      const page = open(() => ({}), { code })
      const value = backend<Parameters<typeof page.page.store.text.averageCostLabel>[0]>('amount', { kwh: 4, cost_eur: 1, cost_unknown_kwh: 0 })
      expect(page.page.store.text.averageCostLabel(value)).toBe(label)
      expect(page.page.store.text.name('total')).toBe(messages['billing.total_consumption'])
    }
  })

  it('keep all calendar positions: days of a month, twelve months and repeated DST hours', () => {
    expect(slotsOf({ date: '2026-02-01', end: '2026-03-01', consumers: {} }, 'month', 'de-DE', 'Europe/Berlin').map(slot => slot.key)).toHaveLength(28)
    const year = slotsOf({ date: '2026-01-01', end: '2027-01-01', consumers: {} }, 'year', 'de-DE', 'Europe/Berlin')
    expect(year).toHaveLength(12)
    expect(year[11]?.key).toBe('2026-12')
    const dst = slotsOf({ date: '2026-10-25', end: '2026-10-26', hours: ['2026-10-25T00:00:00+00:00', '2026-10-25T01:00:00+00:00'], consumers: {} }, 'day', 'de-DE', 'Europe/Berlin')
    expect(dst).toHaveLength(2)
    expect(dst[0]?.label).not.toBe(dst[1]?.label)
  })
})

describe('report selection', () => {
  it('remembers the period, drills into a bin without remembering the date and steps back and forth', async () => {
    const storage = memory()
    const data = report({ date: '2026-11-01', end: '2026-12-01', consumers: { house: { total: amount(4, 1), bins: [{ time: '2026-11-03', ...amount(4, 1) }] } } })
    const page = open(() => data, { storage })
    page.page.show('house')
    await flush()
    // Without a saved choice the month opens.
    expect(page.request).toHaveBeenLastCalledWith('accounting', { period: 'month', date: '2026-11-18' })
    await page.click('[data-billing-bin]')
    expect(page.request).toHaveBeenLastCalledWith('accounting', { period: 'day', date: '2026-11-03' })
    expect(storage.values.get('eos-energiezentrale.billing-period')).toBe('day')
    expect([...storage.values.values()]).not.toContain('2026-11-03')
    await page.click('.pnav .pbtn')
    expect(page.request).toHaveBeenLastCalledWith('accounting', { period: 'day', date: '2026-11-02' })
    await page.click('.segctl button:nth-child(3)')
    expect(page.request).toHaveBeenLastCalledWith('accounting', { period: 'year', date: '2026-11-02' })
  })

  it('ignores invalid saved values and keeps working when the browser blocks its storage', async () => {
    const blocked: Preferences = { getItem: () => { throw new Error('blocked') }, setItem: () => { throw new Error('blocked') } }
    for (const storage of [memory({ 'eos-energiezentrale.billing-period': 'week', 'eos-energiezentrale.billing-unit': 'W' }), blocked]) {
      const page = open(() => ({ date: '2026-11-01', end: '2026-12-01', consumers: {} }), { storage })
      page.page.show('house')
      await flush()
      expect(page.page.store.period.value).toBe('month')
      expect(page.page.store.unit.value).toBe('kwh')
      expect(page.page.store.selectPeriod('week')).toBe(false)
      expect(page.page.store.selectPeriod('year')).toBe(true)
      reset()
    }
  })

  it('never shows the figures of another period under a heading whose report failed', async () => {
    const data = report({ date: '2026-03-01', end: '2026-04-01', consumers: { house: { total: amount(123, 30), bins: [{ time: '2026-03-01', ...amount(123, 30) }] } } })
    let fail = false
    const page = open(() => { if (fail) throw new Error('timeout'); return data })
    page.page.show('house')
    await flush()
    expect(page.kpis()[0]?.[1]).toBe('123 kWh')
    fail = true
    // A failed refresh of the same period keeps its report.
    await page.page.store.load(true)
    await flush()
    expect(page.kpis()[0]?.[1]).toBe('123 kWh')
    await page.click('[data-billing-bin]')
    expect(page.text('[role="status"]')).toBe('timeout')
    expect(page.kpis()[0]?.[1]).toBe('—')
    // A timeout proves neither zero consumption nor missing intervals.
    expect(root.textContent).not.toContain(de['usage.lead_none'])
    expect(root.textContent).not.toContain(de['billing.no_data'])
    expect(page.text('#usage-charts')).toBe(de['billing.report_unavailable'])
    expect(page.text('.pnav b')).toBe('1. März 2026')
    // The way forward stays open without a report.
    expect(page.$<HTMLButtonElement>('.pnav [aria-label="' + de['billing.next'] + '"]')?.disabled).toBe(false)
  })

  it('ignores the failure of a selection that was left before it failed', async () => {
    const month = report({ date: '2026-11-01', end: '2026-12-01', consumers: { house: { total: amount(123, 30), bins: [] } } })
    let failYear: (reason: Error) => void = () => undefined
    let failMonth = false
    const page = open(values => {
      if (values['period'] === 'year') return new Promise((_, reject) => { failYear = reject })
      if (failMonth) throw new Error('timeout')
      return month
    })
    page.page.show('house')
    await flush()
    expect(page.kpis()[0]?.[1]).toBe('123 kWh')
    const { store } = page.page
    store.selectPeriod('year')
    const pending = store.load(true)
    await flush()
    // Back to the month before the year request fails; its refresh fails as well.
    store.selectPeriod('month')
    failMonth = true
    failYear(new Error('year timeout'))
    await pending
    await flush()
    expect(page.text('[role="status"]')).toBe('timeout')
    expect(page.kpis()[0]?.[1]).toBe('123 kWh')
  })

  it('reloads a shown report at most once a minute while the panel refreshes', async () => {
    const page = open(() => ({ date: '2026-11-01', end: '2026-12-01', consumers: {} }))
    page.page.show('house')
    await flush()
    page.context.clock.now += 5_000
    page.page.show('house')
    await flush()
    expect(page.request).toHaveBeenCalledTimes(1)
    page.page.store.invalidate()
    page.context.clock.now += 5_000
    page.page.show('house')
    await flush()
    expect(page.request).toHaveBeenCalledTimes(2)
  })
})

describe('today on the overview', () => {
  it('shows each consumer with its unit price, the feed-in and the total, each linking to its report', async () => {
    const context = testContext({ snapshot: { zone: 'Europe/Berlin' } as PanelSnapshot, request: (async () => ({})) as BackendRequest, now: NOW })
    mountDayBalance(context, MOUNT_ID, report({ date: '2026-02-01', consumers: { house: { total: amount(1, 0.1) }, heat: { total: amount(3, 0.9) }, export: { total: pvAmount(2, 0.16) } } }))
    await flush()
    const tiles = [...root.querySelectorAll<HTMLAnchorElement>('.balance-card')]
    expect(tiles.map(tile => tile.getAttribute('href'))).toEqual(['#usage/house', '#usage/heat', '#usage/grid', '#usage/total'])
    expect(tiles[0]?.textContent).toMatch(/0,10[^Ø]*Ø 10 ct\/kWh/)
    expect(tiles[1]?.textContent).toMatch(/0,90[^Ø]*Ø 30 ct\/kWh/)
    expect(tiles[2]?.className).toContain('feed')
    expect(tiles[2]?.textContent).toMatch(new RegExp(`${de['usage.feed_in']}2 kWh\\+0,16`))
    expect(tiles[3]?.textContent).toMatch(/4 kWh.*Ø 25 ct\/kWh/)
    expect(root.querySelector('#day-balance .panel-heading')?.textContent).toContain(de['billing.today'])
  })

  it('shows no unpriced day as free', async () => {
    const context = testContext({ snapshot: { zone: 'Europe/Berlin' } as PanelSnapshot, request: (async () => ({})) as BackendRequest, now: NOW })
    mountDayBalance(context, MOUNT_ID, report({ date: '2026-11-10', consumers: { heat: { total: { kwh: 3, cost_eur: 0, cost_unknown_kwh: 3, sources: { pv: { kwh: 3, cost_eur: 0, cost_unknown_kwh: 3 } } } } } }))
    await flush()
    expect(root.querySelector('.panel-heading span')?.textContent).toContain('3 kWh · —')
  })
})
