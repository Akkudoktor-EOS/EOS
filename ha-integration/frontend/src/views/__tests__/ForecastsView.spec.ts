import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BackendRequest } from '@/types/host'
import { flush, testContext, type TestContext } from '@/test/host'
import { mountForecasts } from '@/test/mount'
import { RELOAD_MS } from '@/composables/useForecastOverview'
import { answer, NOW, overview, snapshot } from '@/test/fixtures/forecasts'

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

const table = (title: string) => [...root.querySelectorAll('.fc-table')].find(element => element.querySelector('h3')?.textContent === title)
const tab = (key: string) => root.querySelector<HTMLButtonElement>(`button[data-tab="${key}"]`)

async function show(key: string): Promise<void> {
  tab(key)?.click()
  await flush()
}

describe('Forecasts view', () => {
  it('says that it loads, then leads with the overview of the sections EOS delivered', async () => {
    const { request, text, all } = open()
    expect(text('[role=status]')).toBe('Prognosen werden geladen …')
    await flush()
    expect(request).toHaveBeenCalledWith('forecast_overview')
    expect(root.querySelector('[role=status]')).toBeNull()
    expect(all('.fc-choice:first-of-type button')).toEqual(['Übersicht', 'PV', 'Verbrauch', 'Strompreis', 'Akku', 'Wetter', 'Heizung'])
    expect(tab('overview')?.getAttribute('aria-pressed')).toBe('true')
    const figures = text('.kpis')
    expect(figures).toContain('PV-Prognose heute')
    expect(figures).toContain('16 kWh')
    expect(figures).toContain('Preis jetzt')
    expect(figures).toContain('24,5 ct/kWh')
    expect(figures).toContain('Ladestand')
    expect(figures).toContain('62 %')
    expect(all('.forecast-chart h3')).toEqual(['PV-Erzeugung und Verbrauch', 'Strompreis'])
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
    const svg = root.querySelector('.forecast-chart svg')
    svg?.dispatchEvent(new Event('focus'))
    await flush()
    expect([...root.querySelectorAll('.chart-tooltip .tooltip-series strong')].map(element => element.textContent)).toEqual(['0 W', '500 W'])
    expect(text('.chart-tooltip')).toContain('PV')
    svg?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flush()
    expect(root.querySelectorAll('.chart-tooltip .tooltip-series')).toHaveLength(0)
  })

  it('names an EOS without the overview and an unreachable EOS, and shows no tabs then', async () => {
    const unsupported = open({ request: vi.fn(async () => ({ status: 'unsupported', overview: null, fetched_at: null })) as unknown as BackendRequest })
    await flush()
    expect(unsupported.text('[role=status]')).toContain('Dieses EOS liefert die Prognoseübersicht noch nicht')
    expect(root.querySelector('.fc-choice')).toBeNull()
    unsupported.view.close()

    const failed = open({ request: vi.fn(async () => { throw new Error('private trace') }) as unknown as BackendRequest })
    await flush()
    expect(failed.text('[role=status]')).toContain('Die Prognosen konnten nicht aus EOS gelesen werden')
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
    expect(root.querySelector('[role=status]')).toBeNull()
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
    expect(root.querySelector('[role=status]')).toBeNull()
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

  it('reads English texts from the English pack', async () => {
    const { all, text } = open({ code: 'en' })
    await flush()
    expect(all('.fc-choice:first-of-type button')[0]).toBe('Overview')
    expect(text('.kpis')).toContain('PV forecast today')
  })
})
