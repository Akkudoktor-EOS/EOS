import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BackendRequest } from '@/types/host'
import { flush, testContext, type TestContext } from '@/test/host'
import { mountForecasts } from '@/test/mount'
import { RELOAD_MS } from '@/composables/useForecastOverview'
import { answer, minimalOverview, NOW, overview, planValue, priceFacts, priceFactsByWindow, snapshot, TODAY } from '@/test/fixtures/forecasts'
import type { PriceFacts } from '@/types/forecasts'

const HOUR = 3_600_000

const MOUNT_ID = 'forecasts-root'
let root: HTMLElement

beforeEach(() => {
  root = document.createElement('div')
  root.id = MOUNT_ID
  document.body.append(root)
})
afterEach(() => root.remove())

function open(options: { request?: BackendRequest; code?: 'de' | 'en' } = {}) {
  const request = options.request ?? (vi.fn(async () => answer()) as unknown as BackendRequest)
  const context: TestContext = testContext({ code: options.code ?? 'de', snapshot: snapshot(), request, now: NOW })
  const view = mountForecasts(context, MOUNT_ID)
  view.open()
  const all = (selector: string) => [...root.querySelectorAll(selector)].map(element => element.textContent?.trim() ?? '')
  return { context, view, request, all, text: (selector: string) => root.querySelector(selector)?.textContent?.trim() ?? '' }
}

const serve = (data: ReturnType<typeof answer>) => vi.fn(async () => data) as unknown as BackendRequest
const greyed = () => [...root.querySelectorAll('.fc-choice:first-of-type button.is-empty')].map(element => element.getAttribute('data-tab'))
const hints = () => [...root.querySelectorAll('[data-hint]')].map(element => element.textContent?.trim() ?? '')

const table = (title: string) => [...root.querySelectorAll('.fc-table')].find(element => element.querySelector('h3')?.textContent === title)
const tab = (key: string) => root.querySelector<HTMLButtonElement>(`button[data-tab="${key}"]`)

async function show(key: string): Promise<void> {
  tab(key)?.click()
  await flush()
}

describe('Forecasts view', () => {
  it('says that it loads, then leads with the overview of the sections EOS delivered', async () => {
    const { request, text, all } = open()
    expect(text('p[role=status]')).toBe('Prognosen werden geladen …')
    await flush()
    expect(request).toHaveBeenCalledWith('forecast_overview')
    expect(root.querySelector('p[role=status]')).toBeNull()
    expect(all('.fc-choice:first-of-type button')).toEqual(['Übersicht', 'PV', 'Verbrauch', 'Strompreis', 'Akku', 'Wetter', 'Heizung'])
    expect(tab('overview')?.getAttribute('aria-pressed')).toBe('true')
    const figures = text('.kpis')
    expect(figures).toContain('PV-Prognose heute')
    expect(figures).toContain('16 kWh')
    expect(figures).toContain('Preis jetzt')
    expect(figures).toContain('24,5 ct/kWh')
    expect(figures).toContain('Ladestand')
    expect(figures).toContain('62 %')
    expect(all('.fc-card h3')).toEqual(['Strompreis', 'PV-Erzeugung', 'Verbrauch', 'Akku und Plan', 'Wetter', 'Heizung'])
    expect(root.querySelectorAll('.fc-card .forecast-chart')).toHaveLength(6)
    expect(all('.fc-table h3')).toEqual(['Die nächsten Tage'])
  })

  it('shows only the tabs for sections EOS has data for', async () => {
    const data = answer({ overview: overview({ load: null, price: null, battery: null, weather: null, heat: null }) })
    const { all } = open({ request: vi.fn(async () => data) as unknown as BackendRequest })
    await flush()
    expect(all('.fc-choice:first-of-type button')).toEqual(['Übersicht', 'PV'])
  })

  it('explains the PV forecast: key figures, learning state, factors and accuracy by lead time', async () => {
    const { all, text } = open()
    await flush()
    await show('pv')
    expect(all('.forecast-chart h3')).toEqual(['PV-Erzeugung'])
    expect(text('.series-legend')).toContain('Prognose ohne Lernen')
    const figures = text('.kpis')
    expect(figures).toContain('14,5 kWh ohne Lernen')
    expect(figures).toContain('Heute bisher erzeugt')
    expect(figures).toContain('8,2 kWh')
    expect(figures).toContain('± 210 W')
    expect(figures).toContain('40 Stunden verglichen')
    expect(figures).toContain('aktiv')
    expect(figures).toContain('21 Tage Training (mindestens 14 nötig)')
    expect(all('.fc-table h3')).toEqual(['Prognose je Tag', 'Vergangene Tage: Prognose und Messung', 'Gelernte Korrektur je Fläche', 'Genauigkeit je Vorlaufzeit'])
    const factors = table('Gelernte Korrektur je Fläche')?.textContent ?? ''
    expect(factors).toContain('Süd')
    expect(factors).toContain('1,08')
  })

  it('shows backend text as text, never as markup', async () => {
    const data = answer()
    const pv = data.overview?.pv
    if (!pv?.learning) throw new Error('fixture without learning state')
    const learning = { ...pv.learning, state: 'custom', message: 'Meldung <b>fett</b>' }
    const { text } = open({ request: vi.fn(async () => ({ ...data, overview: overview({ pv: { ...pv, learning } }) })) as unknown as BackendRequest })
    await flush()
    await show('pv')
    expect(text('.kpis')).toContain('Meldung <b>fett</b>')
    expect(root.querySelector('.kpis b')).toBeNull()
  })

  it('shows the price as a heat map with the cheapest hour of each day and estimated hours marked', async () => {
    const { all, text } = open()
    await flush()
    await show('price')
    expect(all('.forecast-chart h3')).toEqual(['Strompreis'])
    expect(text('.series-legend')).toContain('Geschätzter Preis')
    expect(text('.series-legend')).toContain('Ab hier geschätzt')
    expect(root.querySelectorAll('.fc-heat tbody tr')).toHaveLength(3)
    expect(root.querySelectorAll('.fc-heat tbody tr:first-child td')).toHaveLength(24)
    expect(root.querySelectorAll('.fc-heat td.cheapest')).toHaveLength(3)
    expect(root.querySelectorAll('.fc-heat td.estimated')).toHaveLength(24)
    expect(text('.fc-heat .footnote')).toContain('18 ct/kWh')
    expect(text('.fc-heat .footnote')).toContain('43 ct/kWh')
    const figures = text('.kpis')
    expect(figures).toContain('Niedrigster Preis heute')
    expect(figures).toContain('um 00:00')
    expect(figures).toContain('7,5 ct/kWh')
  })

  it('says in the tooltip of a heat map cell that the hour happens twice where the clocks went back', async () => {
    const base = priceFacts()
    const rows = base.heat!.rows.map((row, index) => (index === 0 ? { ...row, cells: row.cells.map((cell, hour) => (hour === 2 && cell ? { ...cell, repeated: true } : cell)) } : row))
    open({ request: serve(answer({ price_facts: priceFactsByWindow(priceFacts({ heat: { ...base.heat!, rows } })) })) })
    await flush()
    await show('price')
    const titles = [...root.querySelectorAll('.fc-heat tbody tr:first-child td')].map(cell => cell.getAttribute('title') ?? '')
    expect(titles[2]).toContain('Diese Stunde gibt es wegen der Zeitumstellung zweimal')
    expect(titles.filter(title => title.includes('Zeitumstellung'))).toHaveLength(1)
  })

  it('shows the battery plan: charge level, limits, grid charging window and the plan figures', async () => {
    const { all, text } = open()
    await flush()
    await show('battery')
    expect(all('.forecast-chart h3')).toEqual(['Akku house: Ladestand'])
    expect(text('.series-legend')).toContain('Geplant')
    expect(text('.series-legend')).toContain('Laden aus dem Netz')
    const figures = text('.kpis')
    expect(figures).toContain('10 bis 95 %')
    expect(figures).toContain('20:00 bis 21:00')
    expect(figures).toContain('11,2 kWh aus dem Netz')
  })

  it('shows the heat plan per zone', async () => {
    const { all } = open()
    await flush()
    await show('heat')
    expect(all('.forecast-chart h3')).toEqual(['Raumtemperatur living', 'Heizleistung ac', 'Anwesenheit und Abtauen living'])
  })

  it('shows the running and the next stored absence in the heat tab', async () => {
    const { text } = open()
    await flush()
    await show('heat')
    const figures = text('.kpis')
    expect(figures).toContain('Abwesenheit')
    expect(figures).toContain('Abwesend bis')
    expect(figures).toContain('18:00')
    expect(figures).toContain('Skiurlaub')
    expect(figures).toContain('Nächste Abwesenheit')
    expect(figures).toContain('08:00')
    expect(figures).toContain('20:00')
    expect(figures).toContain('living')
  })

  it('says when no absence is stored, when one runs without an end and when only a later one is stored', async () => {
    const base = overview()
    const heat = base.heat
    if (!heat) throw new Error('fixture without heat')
    const absences = (value: NonNullable<typeof heat.absences>) => serve(answer({ overview: overview({ heat: { ...heat, absences: value } }) }))
    const none = open({ request: absences({ active: null, next: null }) })
    await flush()
    await show('heat')
    expect(none.text('.kpis')).toContain('keine eingetragen')
    expect(none.text('.kpis')).not.toContain('Nächste Abwesenheit')
    none.view.close()

    const later = open({ request: absences({ active: null, next: { id: 'n', label: null, start: base.today + 3 * 86_400_000, end: null, zone_ids: [] } }) })
    await flush()
    await show('heat')
    expect(later.text('.kpis')).toContain('zurzeit keine')
    expect(later.text('.kpis')).toContain('offen')
    later.view.close()

    const openEnded = open({ request: absences({ active: { id: 'a', label: null, start: base.today, end: null, zone_ids: [] }, next: null }) })
    await flush()
    await show('heat')
    expect(openEnded.text('.kpis')).toContain('Abwesend bis auf Weiteres')
  })

  it('does not show absences when the EOS has no presence store', async () => {
    const heat = overview().heat
    if (!heat) throw new Error('fixture without heat')
    const { text } = open({ request: serve(answer({ overview: overview({ heat: { zones: heat.zones, absences: null } }) })) })
    await flush()
    await show('heat')
    expect(text('.kpis')).not.toContain('Abwesenheit')
  })

  it('says why the last run planned no heat, with the text EOS gave', async () => {
    const notes = [{ section: 'heat', code: 'thermal_not_planned', message: 'Room temperature of zone living is older than 300 s.' }]
    const data = answer({ overview: overview({ heat: { zones: [], absences: { active: null, next: null } }, notes }) })
    const { all, text } = open({ request: serve(data) })
    await flush()
    await show('heat')
    expect(tab('heat')?.classList.contains('is-empty')).toBe(false)
    expect(hints()).toEqual(['Beim letzten Lauf hat EOS keine Wärme geplant. EOS meldet: Room temperature of zone living is older than 300 s.'])
    expect(all('.forecast-chart h3')).toEqual([])
    expect(text('.kpis')).toContain('keine eingetragen')
  })

  it('keeps the heat charts and adds the warning when the plan breaks a protection limit', async () => {
    const notes = [{ section: 'heat', code: 'thermal_protection_violated', message: 'living 14.2 °C' }]
    const { all } = open({ request: serve(answer({ overview: overview({ notes }) })) })
    await flush()
    await show('heat')
    expect(all('.forecast-chart h3')).toHaveLength(3)
    expect(hints()).toEqual(['Der Wärmeplan unterschreitet die Schutztemperatur eines Raums. EOS meldet: living 14.2 °C'])
  })

  it('shows a note of a code it does not know with the text EOS sent', async () => {
    const notes = [{ section: 'heat', code: 'something_new', message: 'Ein neuer Hinweis <b>von EOS</b>' }, { section: 'heat', code: 'bare' }]
    const { text } = open({ request: serve(answer({ overview: overview({ notes }) })) })
    await flush()
    await show('heat')
    expect(hints()).toEqual(['Ein neuer Hinweis <b>von EOS</b>', 'bare'])
    expect(text('[data-hint]')).toContain('<b>')
    expect(root.querySelector('[data-hint] b')).toBeNull()
  })

  it('shows more days of history on request', async () => {
    const { all } = open()
    await flush()
    const days = () => root.querySelector('.forecast-chart')?.querySelectorAll('.forecast-days span').length
    expect(days()).toBe(4)
    const buttons = [...root.querySelectorAll<HTMLButtonElement>('.fc-choice:last-of-type button')]
    expect(all('.fc-choice:last-of-type button')).toEqual(['1 Tag', '3 Tage', '7 Tage'])
    buttons[1]?.click()
    await flush()
    expect(buttons[1]?.getAttribute('aria-pressed')).toBe('true')
    expect(days()).toBe(6)
  })

  it('shows the values at the selected time and hides them again', async () => {
    const { text } = open()
    await flush()
    const svg = root.querySelector('[data-card="load"] svg')
    svg?.dispatchEvent(new Event('focus'))
    await flush()
    expect([...root.querySelectorAll('.chart-tooltip .tooltip-series strong')].map(element => element.textContent)).toEqual(['0,5 kW', '—'])
    expect(text('[data-card="load"] .chart-tooltip')).toContain('Prognose')
    svg?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flush()
    expect(root.querySelectorAll('.chart-tooltip .tooltip-series')).toHaveLength(0)
  })

  it('names an EOS without the overview and an unreachable EOS, and shows no tabs then', async () => {
    const unsupported = open({ request: vi.fn(async () => ({ status: 'unsupported', overview: null, fetched_at: null })) as unknown as BackendRequest })
    await flush()
    expect(unsupported.text('p[role=status]')).toBe('Diese Seite braucht eine neuere EOS-Version. Alles andere in der Energiezentrale funktioniert auch ohne sie.')
    // Plain words for laypeople: no address of an endpoint, no version number that is not released yet.
    expect(unsupported.text('p[role=status]')).not.toMatch(/\/v1|endpoint|Endpunkt|\d\.\d/i)
    expect(root.querySelector('.fc-choice')).toBeNull()
    unsupported.view.close()

    const failed = open({ request: vi.fn(async () => { throw new Error('private trace') }) as unknown as BackendRequest })
    await flush()
    expect(failed.text('p[role=status]')).toContain('Die Prognosen konnten nicht aus EOS gelesen werden')
    expect(root.textContent).not.toContain('private trace')
  })

  it('reloads once the answer is stale and keeps the page when that reload fails', async () => {
    const request = vi.fn()
      .mockResolvedValueOnce(answer())
      .mockRejectedValueOnce(new Error('offline')) as unknown as BackendRequest
    const { context, view, all } = open({ request })
    await flush()
    view.update()
    await flush()
    expect(request).toHaveBeenCalledTimes(1)
    context.clock.now += RELOAD_MS
    view.update()
    await flush()
    expect(request).toHaveBeenCalledTimes(2)
    expect(all('.fc-choice:first-of-type button')).toHaveLength(7)
    expect(root.querySelector('p[role=status]')).toBeNull()
  })

  it('keeps the page when the backend answers a reload with a read error', async () => {
    const request = vi.fn()
      .mockResolvedValueOnce(answer())
      .mockResolvedValueOnce({ status: 'unavailable', overview: null, fetched_at: null }) as unknown as BackendRequest
    const { context, view, all } = open({ request })
    await flush()
    context.clock.now += RELOAD_MS
    view.update()
    await flush()
    expect(request).toHaveBeenCalledTimes(2)
    expect(all('.fc-choice:first-of-type button')).toHaveLength(7)
    expect(root.querySelector('p[role=status]')).toBeNull()
  })

  it('discards the answer of a request that was running when the page was left', async () => {
    let finish: (value: unknown) => void = () => undefined
    const request = vi.fn(() => new Promise(resolve => { finish = resolve })) as unknown as BackendRequest
    const { view } = open({ request })
    view.close()
    finish(answer())
    await flush()
    expect(root.querySelector('.fc-choice')).toBeNull()
  })

  describe('overview cards', () => {
    const card = (id: string) => root.querySelector(`[data-card="${id}"]`)
    const inside = (id: string, selector: string) => [...(card(id)?.querySelectorAll(selector) ?? [])].map(element => element.textContent?.trim() ?? '')
    const one = (id: string, selector: string) => inside(id, selector)[0] ?? ''

    it('shows the price as hourly bars in three levels with the limits at the axis and the level now', async () => {
      open()
      await flush()
      expect(one('price', '[data-chip]')).toBe('jetzt 24,5 ct · günstig')
      expect(card('price')?.querySelector('[data-chip]')?.classList.contains('level-low')).toBe(true)
      // One bar per hour: 48 published and 24 estimated hours.
      expect(card('price')?.querySelectorAll('.bar')).toHaveLength(72)
      for (const level of ['low', 'mid', 'high']) expect(card('price')?.querySelectorAll(`.bar.level-${level}`).length, level).toBeGreaterThan(10)
      // The limits of the lower and the upper third: dashed lines with their value at the axis.
      expect(card('price')?.querySelectorAll('.guide.limit')).toHaveLength(2)
      expect(inside('price', '.limit-label')).toEqual(['24,8 ct', '31,3 ct'])
      expect(inside('price', '.forecast-axis span')).toEqual(expect.arrayContaining(['0 ct', '50 ct']))
      expect(one('price', '.series-legend')).toContain('günstig bis 24,8 ct')
      expect(one('price', '.series-legend')).toContain('teuer ab 31,3 ct')
      // The past is drawn lighter than what is still to come.
      expect(card('price')?.querySelectorAll('.bar.past').length).toBeGreaterThan(0)
      expect(card('price')?.querySelectorAll('.bar:not(.past)').length).toBeGreaterThan(0)
      expect(inside('price', '[data-mark]')).toEqual(['18 ct um Sa., 00:00', '43 ct um 23:00'])
      expect(one('price', '[data-sentence]')).toBe('Am günstigsten Samstag 0–14 Uhr (18–25 ct).')
    })

    it('names the level of a price in the tooltip of a bar', async () => {
      open()
      await flush()
      card('price')?.querySelector('svg')?.dispatchEvent(new Event('focus'))
      await flush()
      expect(one('price', '.chart-tooltip .tooltip-series strong')).toMatch(/ct\/kWh · (günstig|mittel|teuer)$/)
    })

    /** The price of the fixture replaced by these hourly values from 16:00 on; `facts` is what the backend delivers for them. */
    const priced = (values: number[], facts: Partial<PriceFacts> = {}) => {
      const price = overview().price!
      const points = values.map((value, index) => [TODAY + 16 * HOUR + index * HOUR, value] as [number, number])
      const data = overview({ price: { ...price, price: points, estimate_beyond_horizon: [], estimated_from: null, now: values[0] ?? null } })
      const hours = points.map(([time, value]) => [time, value, null] as [number, number, null])
      const delivered = priceFacts({ limits: null, hours, now: { value: values[0] ?? 0, level: null }, cheapest: null, flat: null, lowest: null, highest: null, heat: null, ...facts })
      return serve(answer({ overview: data, price_facts: priceFactsByWindow(delivered) }))
    }

    it('has no levels or limit lines for a price that does not change, and says that it stays', async () => {
      open({ request: priced(Array.from({ length: 48 }, () => 25), { flat: 25 }) })
      await flush()
      expect(card('price')?.querySelectorAll('.guide.limit')).toHaveLength(0)
      expect(card('price')?.querySelector('.bar.level-low')).toBeNull()
      expect(one('price', '[data-chip]')).toBe('jetzt 25 ct')
      expect(one('price', '[data-sentence]')).toBe('Der Preis bleibt bei 25 ct.')
      // No lowest or highest point to write down.
      expect(card('price')?.querySelectorAll('[data-mark]')).toHaveLength(0)
    })

    it('names the cheapest stretch the backend found, and has no limit lines where it found no levels', async () => {
      open({ request: priced([20, 30], { cheapest: { from: TODAY + 16 * HOUR, until: TODAY + 17 * HOUR, low: 20, high: 20 } }) })
      await flush()
      expect(one('price', '[data-sentence]')).toBe('Am günstigsten heute 16–17 Uhr (20 ct).')
      expect(one('price', '[data-chip]')).toBe('jetzt 20 ct')
      expect(card('price')?.querySelectorAll('.guide.limit')).toHaveLength(0)
    })

    it('never prints a minus zero and sets a range with a negative value apart', async () => {
      open({ request: priced([-3, -0.3, 5, 6, 7, 8], { cheapest: { from: TODAY + 16 * HOUR, until: TODAY + 18 * HOUR, low: -3, high: -0.3 } }) })
      await flush()
      expect(one('price', '[data-sentence]')).toBe('Am günstigsten heute 16–18 Uhr (-3 – 0 ct).')
      expect(root.querySelector('[data-card="price"]')?.textContent).not.toMatch(/-0(?![,.\d])/)
    })

    it('writes the end of a stretch at midnight as 24 o\'clock', async () => {
      open({ request: priced([5, 20], { cheapest: { from: TODAY + 16 * HOUR, until: TODAY + 24 * HOUR, low: 5, high: 5 } }) })
      await flush()
      expect(one('price', '[data-sentence]')).toBe('Am günstigsten heute 16–24 Uhr (5 ct).')
    })

    it('marks the lowest and the highest hour the backend names', async () => {
      open({ request: priced([20, 30], { lowest: [TODAY + 16 * HOUR, 20], highest: [TODAY + 17 * HOUR, 30] }) })
      await flush()
      expect(inside('price', '[data-mark]')).toEqual(['20 ct um 16:00', '30 ct um 17:00'])
    })

    it('does not look for the lowest and the highest hour itself: none delivered, none marked, however the prices differ', async () => {
      open({ request: priced([20, 30, 10, 40]) })
      await flush()
      expect(card('price')?.querySelectorAll('[data-mark]')).toHaveLength(0)
    })

    it('says nothing about a stretch where the backend names none', async () => {
      open({ request: priced([5, 20]) })
      await flush()
      expect(card('price')?.querySelector('[data-sentence]')).toBeNull()
    })

    it('colours the bars and names the level of the price now as the backend delivered them, without weighing the prices itself', async () => {
      const base = priceFacts()
      // The backend calls the cheapest hour dear and the price now dear: that is what the page shows.
      const hours = base.hours.map(([time, value]): [number, number, 'low' | 'mid' | 'high'] => [time, value, 'high'])
      open({ request: serve(answer({ price_facts: priceFactsByWindow(priceFacts({ hours, now: { value: 24.5, level: 'high' } })) })) })
      await flush()
      expect(card('price')?.querySelectorAll('.bar.level-high')).toHaveLength(72)
      expect(card('price')?.querySelector('.bar.level-low')).toBeNull()
      expect(one('price', '[data-chip]')).toBe('jetzt 24,5 ct · teuer')
      expect(card('price')?.querySelector('[data-chip]')?.classList.contains('level-high')).toBe(true)
    })

    it('uses the price facts of the window of past days that is shown', async () => {
      const wide = priceFacts({ limits: { low: 22, high: 33 } })
      open({ request: serve(answer({ price_facts: { '1': priceFacts(), '3': wide, '7': priceFacts() } })) })
      await flush()
      expect(inside('price', '.limit-label')).toEqual(['24,8 ct', '31,3 ct'])
      const buttons = [...root.querySelectorAll<HTMLButtonElement>('.fc-choice:last-of-type button')]
      buttons[1]?.click()
      await flush()
      expect(inside('price', '.limit-label')).toEqual(['22 ct', '33 ct'])
    })

    it('has no price card and no heat map without price facts, but still the price chart', async () => {
      const { all } = open({ request: serve(answer({ price_facts: null })) })
      await flush()
      expect(card('price')).toBeNull()
      expect(all('.fc-card h3')).toEqual(['PV-Erzeugung', 'Verbrauch', 'Akku und Plan', 'Wetter', 'Heizung'])
      await show('price')
      expect(all('.forecast-chart h3')).toEqual(['Strompreis'])
      expect(root.querySelector('.fc-heat')).toBeNull()
    })

    it('shows a power with units at the axis, its peak at the mark and the day totals under the days', async () => {
      open()
      await flush()
      expect(inside('pv', '.forecast-axis span')).toEqual(['0 kW', '1 kW', '2 kW'])
      expect(inside('pv', '[data-mark]')).toEqual(['2 kW um 14:00'])
      // The measured total of yesterday, the forecast of today and tomorrow; the last day is not covered completely.
      expect(inside('pv', '.forecast-days small')).toEqual(['13 kWh', '16 kWh', '12 kWh'])
      expect(one('pv', '[data-chip]')).toMatch(/^jetzt [\d,]+ kW$/)
      expect(one('pv', '[data-sentence]')).toBe('Bester Tag: heute (16 kWh).')
      expect(inside('load', '.forecast-days small')).toEqual(['14 kWh', '14 kWh', '13 kWh'])
      expect(one('load', '[data-sentence]')).toBe('Höchster Verbrauch: heute (14 kWh).')
      // Hour marks every 3 hours up to two days, none at midnight where the day name stands.
      expect(inside('pv', '.forecast-hours span')).toEqual(['6', '12', '18', '6', '12', '18', '6', '12', '18', '6', '12', '18'])
    })

    it('shows the charge level at 0, 50 and 100 percent with grid and PV charging as segments', async () => {
      open()
      await flush()
      expect(inside('battery-house', '.forecast-axis span')).toEqual(['0 %', '50 %', '100 %'])
      expect(one('battery-house', '[data-chip]')).toBe('jetzt 62 %')
      expect(one('battery-house', '[data-sentence]')).toBe('Netzladen geplant von 20:00 bis 21:00.')
      expect(one('battery-house', '.series-legend')).toContain('Laden aus dem Netz')
      expect(one('battery-house', '.series-legend')).toContain('Laden mit PV')
      // The plan rises from now: the high is written, the low is only the start and the chip says it.
      expect(inside('battery-house', '[data-mark]')).toEqual(['73 % um Fr., 12:30'])
    })

    it('says that no grid charging is planned when the plan has no window', async () => {
      const data = overview()
      // The charging blocks of the plan are in the past; the window EOS names must not bring one back.
      const entry = { ...data.battery!.batteries[0]!, modes: data.battery!.batteries[0]!.modes!.slice(0, 3) }
      open({ request: serve(answer({ overview: overview({ battery: { ...data.battery!, batteries: [entry] } }) })) })
      await flush()
      expect(one('battery-house', '[data-sentence]')).toBe('Kein Netzladen geplant.')
    })

    it('names the next block of grid charging, not the window around several', async () => {
      const data = overview()
      const base = data.battery!.batteries[0]!
      const modes: [number, string][] = [...base.modes!.slice(0, 3).map(([time, mode]): [number, string] => [time, mode]), [TODAY + 20 * HOUR, 'forced_charge'], [TODAY + 21 * HOUR, 'self_consumption'], [TODAY + 29 * HOUR, 'forced_charge']]
      const entry = { ...base, modes, grid_charge_from: TODAY + 20 * HOUR, grid_charge_until: TODAY + 30 * HOUR }
      open({ request: serve(answer({ overview: overview({ battery: { ...data.battery!, batteries: [entry] } }) })) })
      await flush()
      expect(one('battery-house', '[data-sentence]')).toBe('Netzladen geplant von 20:00 bis 21:00.')
    })

    it('does not call a rising charge level PV charging when the slot charges from the grid', async () => {
      const data = overview()
      const entry = { ...data.battery!.batteries[0]!, modes: [[NOW - HOUR, 'grid_support_import']] as [number, string][] }
      open({ request: serve(answer({ overview: overview({ battery: { ...data.battery!, batteries: [entry] } }) })) })
      await flush()
      expect(one('battery-house', '.series-legend')).not.toContain('Laden mit PV')
    })

    it('shows the daily range of the temperature under each day and the coldest and warmest time', async () => {
      open()
      await flush()
      expect(inside('weather', '.forecast-days small')).toEqual(['2 / 8 °C', '2 / 8 °C', '2 / 8 °C', '2 / 8 °C'])
      expect(one('weather', '[data-chip]')).toBe('jetzt 5,5 °C')
      expect(one('weather', '[data-sentence]')).toBe('Am kältesten Fr., 00:00 (2 °C), am wärmsten 23:00 (7,8 °C).')
      expect(inside('weather', '.forecast-axis span')).toEqual(['0 °C', '5 °C', '10 °C'])
    })

    it('writes a temperature just below zero as 0, not as -0', async () => {
      const data = overview()
      const weather = { ...data.weather!, temperature_forecast: (data.weather!.temperature_forecast ?? []).map(([time, value]) => [time, value - 2.4] as [number, number]) }
      open({ request: serve(answer({ overview: overview({ weather }) })) })
      await flush()
      expect(inside('weather', '.forecast-days small')[0]).toBe('0 / 5 °C')
      expect(root.querySelector('[data-card="weather"] .forecast-days')?.textContent).not.toContain('-0')
    })

    it('has no peak label for a heating plan of only zeros', async () => {
      const data = overview()
      const zone = { ...data.heat!.zones[0]!, power_planned: (data.heat!.zones[0]!.power_planned ?? []).map(([time]) => [time, 0] as [number, number]) }
      open({ request: serve(answer({ overview: overview({ heat: { ...data.heat!, zones: [zone] } }) })) })
      await flush()
      expect(card('heat-living')?.querySelectorAll('[data-mark]')).toHaveLength(0)
      expect(card('heat-living')?.querySelector('[data-sentence]')).toBeNull()
    })

    it('shows the planned heating power with the highest value', async () => {
      open()
      await flush()
      expect(one('heat-living', '[data-chip]')).toBe('jetzt 800 W')
      expect(one('heat-living', '[data-sentence]')).toBe('Höchste geplante Heizleistung: 800 W (13:30).')
      expect(inside('heat-living', '[data-mark]')).toEqual(['800 W um 13:30'])
    })

    it('shows a card only for a section EOS has data for', async () => {
      const { all } = open({ request: serve(answer({ overview: overview({ load: null, price: null, weather: null, heat: null }) })) })
      await flush()
      expect(all('.fc-card h3')).toEqual(['PV-Erzeugung', 'Akku und Plan'])
    })

    it('has no hour marks for a long time range, and names the days by weekday with the totals without unit', async () => {
      open()
      await flush()
      expect(root.querySelector('[data-card="pv"] .forecast-days.compact')).toBeNull()
      expect(one('pv', '.series-legend')).not.toContain('Unter den Tagen')
      const buttons = [...root.querySelectorAll<HTMLButtonElement>('.fc-choice:last-of-type button')]
      buttons[2]?.click()
      await flush()
      expect(root.querySelector('[data-card="pv"] .forecast-hours')).toBeNull()
      expect(root.querySelector('[data-card="pv"] .forecast-days.compact')).not.toBeNull()
      expect(inside('pv', '.forecast-days span').every(label => !/\d\d\./.test(label.split(/\d/)[0] ?? ''))).toBe(true)
      expect(inside('pv', '.forecast-days small')).toEqual(['13', '16', '12'])
      expect(one('pv', '.series-legend')).toContain('Unter den Tagen: Summe in kWh')
    })

    it('leaves the charts of the tabs as they were: no pale past bars, no compact day names', async () => {
      open()
      await flush()
      await show('heat')
      const buttons = [...root.querySelectorAll<HTMLButtonElement>('.fc-choice:last-of-type button')]
      buttons[2]?.click()
      await flush()
      expect(root.querySelectorAll('.bar.past')).toHaveLength(0)
      expect(root.querySelectorAll('.forecast-days.compact')).toHaveLength(0)
      expect(root.querySelector('.chart.forecast.card')).toBeNull()
    })

    it('reads the sentences from the English pack', async () => {
      open({ code: 'en' })
      await flush()
      expect(one('price', '[data-sentence]')).toBe('Cheapest Saturday 0–14 h (18–25 ct).')
      expect(one('price', '[data-chip]')).toBe('now 24.5 ct · cheap')
      expect(one('pv', '[data-sentence]')).toBe('Best day: today (16 kWh).')
    })
  })

  describe('with a full setup', () => {
    it('shows every tab, greys none out and has no hint to give', async () => {
      const { all } = open()
      await flush()
      expect(all('.fc-choice:first-of-type button')).toHaveLength(7)
      expect(greyed()).toEqual([])
      for (const key of ['overview', 'pv', 'load', 'price', 'battery', 'weather', 'heat']) {
        await show(key)
        expect(hints(), key).toEqual([])
      }
    })
  })

  describe('with a minimal setup: only a PV forecast', () => {
    const minimal = () => open({ request: serve(answer({ overview: minimalOverview() })) })

    it('greys out the tabs of everything EOS does not have, and not the PV tab', async () => {
      const { all } = minimal()
      await flush()
      expect(all('.fc-choice:first-of-type button')).toEqual(['Übersicht', 'PV', 'Verbrauch', 'Strompreis', 'Akku', 'Wetter', 'Heizung'])
      expect(greyed()).toEqual(['load', 'price', 'battery', 'weather', 'heat'])
    })

    it('leads with the overview of what exists and shows no empty chart or error', async () => {
      const { all, text } = minimal()
      await flush()
      expect(root.querySelector('p[role=status]')).toBeNull()
      expect(hints()).toEqual([])
      expect(text('.kpis')).toContain('PV-Prognose heute')
      expect(text('.kpis')).not.toContain('Preis jetzt')
      expect(text('.kpis')).not.toContain('Ladestand')
      expect(all('.fc-table h3')).toEqual(['Die nächsten Tage'])
      expect(table('Die nächsten Tage')?.querySelectorAll('thead th')).toHaveLength(2)
      // One card for the one section there is: no card without data, no empty chart.
      expect(all('.fc-card h3')).toEqual(['PV-Erzeugung'])
      expect(root.querySelector('.fc-card .limit-label')).toBeNull()
      expect(root.querySelector('.fc-card .bar')).toBeNull()
    })

    it('says in one line what is missing when a greyed tab is opened', async () => {
      minimal()
      await flush()
      const reasons: [string, string][] = [
        ['load', 'In EOS ist keine Verbrauchsprognose eingerichtet.'],
        ['price', 'In EOS ist keine Strompreisquelle eingerichtet.'],
        ['battery', 'In EOS ist kein Akku eingerichtet.'],
        ['weather', 'In EOS ist keine Wetterquelle eingerichtet.'],
        ['heat', 'In EOS ist keine Wärmepumpe eingerichtet.'],
      ]
      for (const [key, reason] of reasons) {
        await show(key)
        expect(tab(key)?.getAttribute('aria-pressed'), key).toBe('true')
        expect(hints(), key).toEqual([reason])
        expect(root.querySelectorAll('.forecast-chart, .fc-table, .kpis'), key).toHaveLength(0)
        expect(root.querySelectorAll('.footnote:not([data-hint])'), key).toHaveLength(0)
      }
    })

    it('shows the PV forecast without the comparison with meters and says why it is missing', async () => {
      const { all, text } = minimal()
      await flush()
      await show('pv')
      expect(hints()).toEqual(['In EOS sind keine PV-Zähler eingerichtet, darum fehlt der Vergleich mit der gemessenen Erzeugung.'])
      expect(all('.forecast-chart h3')).toEqual(['PV-Erzeugung'])
      expect(all('.fc-table h3')).toEqual(['Prognose je Tag'])
      expect(text('.kpis')).toContain('PV-Prognose heute')
      expect(text('.kpis')).not.toContain('Heute bisher erzeugt')
      expect(text('.kpis')).not.toContain('Typische Abweichung')
      expect(text('.kpis')).not.toContain('Lernen')
    })

    it('tells configured meters without readings from meters that are not configured', async () => {
      const notes = [{ section: 'pv', code: 'no_measurements' }, { section: 'days', code: 'no_measurements' }]
      open({ request: serve(answer({ overview: minimalOverview({ notes }) })) })
      await flush()
      await show('pv')
      expect(hints()).toEqual(['Von den PV-Zählern liegen noch keine Messwerte vor, darum fehlt der Vergleich mit der gemessenen Erzeugung.'])
    })

    it('says why a section that is set up has no data yet', async () => {
      const notes = [
        { section: 'load', code: 'no_data' },
        { section: 'battery', code: 'no_plan' },
        { section: 'heat', code: 'not_configured' },
      ]
      const { all } = open({ request: serve(answer({ overview: minimalOverview({ notes }) })) })
      await flush()
      expect(all('.fc-choice:first-of-type button')).toEqual(['Übersicht', 'PV', 'Verbrauch', 'Akku', 'Heizung'])
      await show('load')
      expect(hints()).toEqual(['EOS hat noch keine Verbrauchsprognose berechnet.'])
      await show('battery')
      expect(hints()).toEqual(['EOS hat noch keinen Akkuplan berechnet.'])
    })

    it('shows the past days note on the PV tab when the section has no note of its own', async () => {
      const notes = [{ section: 'days', code: 'no_measurements' }]
      open({ request: serve(answer({ overview: minimalOverview({ notes }) })) })
      await flush()
      await show('pv')
      expect(hints()).toEqual(['Von den Zählern liegen noch keine Messwerte für einen Vergleich vergangener Tage vor.'])
    })

    it('reads the reasons from the English pack', async () => {
      const { all } = open({ code: 'en', request: serve(answer({ overview: minimalOverview() })) })
      await flush()
      await show('heat')
      expect(all('[data-hint]')).toEqual(['EOS has no heat pump set up.'])
    })

    it('shows an EOS without notes as before: only the sections it delivers', async () => {
      const { notes, ...older } = minimalOverview()
      expect(notes).toBeDefined()
      const { all } = open({ request: serve(answer({ overview: older })) })
      await flush()
      expect(all('.fc-choice:first-of-type button')).toEqual(['Übersicht', 'PV'])
      expect(greyed()).toEqual([])
    })
  })

  describe('worth of the battery at the end of the plan', () => {
    const CARD = '[data-card="terminal-value"]'
    const cardTitles = (all: (selector: string) => string[]) => all('.fc-card h3')
    const plain = (value: string) => value.replace(/\s/g, ' ')

    it('adds a card after the battery card and a figure to the overview, with the curve over the charge', async () => {
      const { all, text } = open({ request: serve(answer({ plan_value: planValue() })) })
      await flush()
      expect(cardTitles(all)).toEqual(['Strompreis', 'PV-Erzeugung', 'Verbrauch', 'Akku und Plan', 'Restwert der Akkuladung', 'Wetter', 'Heizung'])
      expect(text(`${CARD} [data-chip]`)).toBe('42 ct/kWh im Schnitt')
      expect(plain(text(`${CARD} [data-sentence]`))).toBe('Die 12,5 kWh am Planende sparen danach etwa 5,26 €, verglichen mit einem leeren Akku.')
      expect(text(`${CARD} [data-note]`)).toContain('Jede weitere kWh im Akku ist etwas weniger wert')
      expect(all(`${CARD} .forecast-axis span`).map(plain)).toEqual(['0 €', '2 €', '4 €', '6 €'])
      expect(all(`${CARD} .forecast-hours span`)).toEqual(['0', '5', '10', '15'])
      expect(text(`${CARD} .forecast-days`)).toBe('Ladung im Akku in kWh · Ersparnis gegenüber einem leeren Akku in €')
      expect(all(`${CARD} [data-mark]`).map(plain)).toEqual(['5,26 € bei 12,5 kWh'])
      expect(all(`${CARD} .series-legend span`)).toEqual(['Was die Ladung danach einspart', 'Restladung am Planende'])
      expect(root.querySelectorAll(`${CARD} path.curve`)).toHaveLength(1)
      expect(root.querySelectorAll(`${CARD} line.marker`)).toHaveLength(1)
      expect(text('.kpis')).toContain('Wert der Restladung am Planende')
      expect(text('.kpis')).toContain('für 12,5 kWh am Planende, im Schnitt 42 ct/kWh')
      // What the charge saves against an empty battery, not the credit of the objective (-3.20 EUR).
      expect(all('.kpis > div:last-child strong')[0]).toMatch(/^5,26\s€$/)
      expect(text('.kpis')).not.toContain('3,20')
    })

    it('is shown on the battery tab too, and not on the others', async () => {
      const { all } = open({ request: serve(answer({ plan_value: planValue() })) })
      await flush()
      await show('battery')
      expect(root.querySelectorAll(CARD)).toHaveLength(1)
      expect(all('.kpis small')).toContain('Wert der Restladung am Planende')
      await show('pv')
      expect(root.querySelector(CARD)).toBeNull()
      expect(all('.kpis small')).not.toContain('Wert der Restladung am Planende')
    })

    it.each([
      ['without figures', () => answer()],
      ['with null figures', () => answer({ plan_value: null })],
      ['with empty figures', () => answer({ plan_value: {} })],
      ['without a battery (no saving)', () => answer({ plan_value: planValue({ saving: null }) })],
      ['with only the cost split', () => answer({ plan_value: { cost: { lines: [{ id: 'balance', amount_euro: 1 }], total_euro: 1 } } })],
    ])('stays away %s', async (_name, data) => {
      const { all, text } = open({ request: serve(data()) })
      await flush()
      expect(root.querySelector(CARD)).toBeNull()
      expect(cardTitles(all)).toEqual(['Strompreis', 'PV-Erzeugung', 'Verbrauch', 'Akku und Plan', 'Wetter', 'Heizung'])
      expect(text('.kpis')).not.toContain('Restladung')
    })

    it('comes last when the overview has no battery card', async () => {
      const { all } = open({ request: serve(answer({ overview: overview({ battery: null }), plan_value: planValue() })) })
      await flush()
      expect(cardTitles(all)).toEqual(['Strompreis', 'PV-Erzeugung', 'Verbrauch', 'Wetter', 'Heizung', 'Restwert der Akkuladung'])
    })

    it('leaves out the sentence about a fuller battery where the backend says that the worth does not fall', async () => {
      const { text } = open({ request: serve(answer({ plan_value: planValue({ saving: { ...planValue().saving!, falls: false } }) })) })
      await flush()
      expect(root.querySelector(`${CARD} [data-note]`)).toBeNull()
      expect(text(`${CARD} [data-sentence]`)).toContain('sparen danach etwa')
    })

    it('reads the English pack', async () => {
      const { text } = open({ code: 'en', request: serve(answer({ plan_value: planValue() })) })
      await flush()
      expect(text(`${CARD} h3`)).toBe('Value of the battery charge left')
      expect(plain(text(`${CARD} [data-mark]`))).toBe('€5.26 at 12.5 kWh')
      expect(text('.kpis')).toContain('Value of the charge left at the end of the plan')
    })
  })

  it('reads English texts from the English pack', async () => {
    const { all, text } = open({ code: 'en' })
    await flush()
    expect(all('.fc-choice:first-of-type button')[0]).toBe('Overview')
    expect(text('.kpis')).toContain('PV forecast today')
  })
})
