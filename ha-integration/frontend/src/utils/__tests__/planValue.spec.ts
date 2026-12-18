import { describe, expect, it } from 'vitest'
import { createFormat } from '@/utils/format'
import type { Labels } from '@/utils/forecastTabs'
import { costRows, valueCard, valueChart, valueKpi } from '@/utils/planValue'
import { languagePack, testContext } from '@/test/host'
import { NOW, planValue, snapshot } from '@/test/fixtures/forecasts'
import type { BackendRequest } from '@/types/host'
import type { PlanValue, SavingFacts } from '@/types/forecasts'

/**
 * The panel words, formats and draws what the backend worked out. The figures themselves (what the charge saves, the
 * average, whether the worth falls, the lines of the cost split and their sum) are tested in
 * tests/energy/views/test_forecast_facts.py.
 */
function labels(code: 'de' | 'en' | 'es' = 'de'): Labels {
  const context = testContext({ code: code === 'es' ? 'de' : code, snapshot: snapshot(), request: (async () => ({})) as unknown as BackendRequest, now: NOW })
  const host = { t: context.t, decimal: context.decimal, locale: context.getLocale, now: context.now, lookup: context.lookup }
  return { t: context.t, decimal: context.decimal, lookup: context.lookup, format: createFormat(host as never, () => 'Europe/Berlin') }
}

const withSaving = (values: Partial<SavingFacts>) => planValue({ saving: { ...planValue().saving!, ...values } })
const money = (value: string | undefined) => (value ?? '').replace(/\s/g, ' ')

describe('value card', () => {
  it('words what the charge at the plan end saves against an empty battery, and the average worth per kWh', () => {
    const card = valueCard(labels(), planValue())
    expect(card?.title).toBe('Restwert der Akkuladung')
    expect(money(card?.sentence)).toBe('Die 12,5 kWh am Planende sparen danach etwa 5,26 €, verglichen mit einem leeren Akku.')
    expect(card?.chip).toBe('42 ct/kWh im Schnitt')
    expect(card?.worth).toBe(5.26)
    expect(card?.average).toBe(42.08)
    expect(card?.points).toHaveLength(7)
    expect(card?.points[0]).toEqual({ kwh: 0, euro: 0 })
    expect(card?.points[6]).toEqual({ kwh: 15, euro: 5.39 })
    expect(card?.marker.kwh).toBe(12.5)
    expect(card?.marker.euro).toBe(5.26)
    expect(money(card?.marker.text)).toBe('5,26 € bei 12,5 kWh')
  })

  it('says why every further kWh is worth less only where the backend says that the worth falls', () => {
    expect(valueCard(labels(), planValue())?.note).toBe('Jede weitere kWh im Akku ist etwas weniger wert: die erste ersetzt später den teuersten Strom, jede weitere einen etwas günstigeren.')
    expect(valueCard(labels(), withSaving({ falls: false }))?.note).toBeNull()
  })

  it('writes the average with a decimal below 10 ct and in whole cents from 10 ct on', () => {
    expect(valueCard(labels(), withSaving({ average_ct_per_kwh: 7.46 }))?.chip).toBe('7,5 ct/kWh im Schnitt')
    expect(valueCard(labels(), withSaving({ average_ct_per_kwh: 9.96 }))?.chip).toBe('10 ct/kWh im Schnitt')
    expect(valueCard(labels(), withSaving({ average_ct_per_kwh: 41.5 }))?.chip).toBe('42 ct/kWh im Schnitt')
  })

  it('is absent where the backend has no saving', () => {
    expect(valueCard(labels(), null)).toBeNull()
    expect(valueCard(labels(), undefined)).toBeNull()
    expect(valueCard(labels(), {})).toBeNull()
    expect(valueCard(labels(), planValue({ saving: null }))).toBeNull()
  })

  it('writes the same in English', () => {
    const card = valueCard(labels('en'), planValue())
    expect(card?.title).toBe('Value of the battery charge left')
    expect(money(card?.sentence)).toBe('The 12.5 kWh left at the end of the plan save about €5.26 afterwards, compared with an empty battery.')
    expect(card?.chip).toBe('42 ct/kWh on average')
  })

  it('has every text in all three languages', () => {
    const keys = ['card_value', 'sentence_value', 'value_chip', 'value_note', 'value_mark', 'value_kpi', 'value_kpi_note', 'value_series', 'value_marker', 'value_axis'].map(key => `forecasts.${key}`)
    for (const code of ['de', 'en', 'es'] as const) for (const key of keys) expect(languagePack(code).messages[key], `${code} ${key}`).toBeTruthy()
  })
})

describe('value figure of the overview', () => {
  it('shows what the charge saves against an empty battery', () => {
    const figure = valueKpi(labels(), planValue())
    expect(figure).toMatchObject({ id: 'terminal-value', label: 'Wert der Restladung am Planende' })
    expect(figure?.value).toMatch(/^5,26\s€$/)
    expect(figure?.note).toBe('für 12,5 kWh am Planende, im Schnitt 42 ct/kWh')
  })

  it('is absent where the card is', () => {
    expect(valueKpi(labels(), planValue({ saving: null }))).toBeNull()
    expect(valueKpi(labels(), undefined)).toBeNull()
  })
})

describe('value chart', () => {
  const chart = (plan: PlanValue = planValue()) => {
    const l = labels()
    return valueChart(l, valueCard(l, plan)!)
  }
  /** The y of every point of the line, in the order of the charge. */
  const heights = (line: string) => [...line.matchAll(/[ML][\d.]+ ([\d.]+)/g)].map(match => Number(match[1]))

  it('draws the worth over the charge as one smooth line from the first to the last charge and marks the planned charge', () => {
    const drawn = chart()
    expect(drawn?.line.startsWith('M0.00 98.0L')).toBe(true)
    expect(drawn?.line.match(/L/g)).toHaveLength(6)
    expect(drawn?.line.endsWith('L100.00 11.8')).toBe(true)
    expect(drawn?.line).not.toMatch(/[HV]/)
    expect(drawn?.area.endsWith('Z')).toBe(true)
    // 12.5 of 15 kWh; 5.26 EUR on an axis of 0 to 6 EUR lies at 98 - 5.26 / 6 * 96 = 13.84 % from the top.
    expect(drawn?.marker.x).toBeCloseTo(83.33, 1)
    expect(drawn?.marker.y).toBeCloseTo(13.84, 1)
  })

  it('rises from point to point where the curve does', () => {
    const rising = heights(chart()!.line)
    expect(rising).toHaveLength(7)
    rising.slice(1).forEach((height, index) => expect(height).toBeLessThan(rising[index]!))
  })

  it('labels the value axis in EUR and the charge axis in kWh, with round numbers only', () => {
    const drawn = chart()
    expect(drawn?.yTicks.map(tick => tick.label)).toEqual(['0 €', '2 €', '4 €', '6 €'])
    expect(drawn?.yTicks.every(tick => tick.y >= 0 && tick.y <= 100)).toBe(true)
    expect(drawn?.xTicks.map(tick => tick.label)).toEqual(['0', '5', '10', '15'])
    expect(drawn?.xTicks.map(tick => Math.round(tick.x))).toEqual([0, 33, 67, 100])
  })

  it('uses decimals on the value axis where the worth is small', () => {
    const drawn = chart(withSaving({ kwh: 1.5, worth_euro: 0.4, average_ct_per_kwh: 26, curve: [[0, 0], [1, 0.3], [2, 0.45]] }))
    expect(drawn?.yTicks.map(tick => tick.label)).toEqual(['0 €', '0,2 €', '0,4 €', '0,6 €'])
  })

  it('draws nothing for a curve without width', () => {
    const l = labels()
    expect(valueChart(l, valueCard(l, withSaving({ curve: [[1, 0]] }))!)).toBeNull()
    expect(valueChart(l, valueCard(l, withSaving({ curve: [[1, 0], [1, 2]] }))!)).toBeNull()
  })
})

describe('cost split', () => {
  const rows = (plan: PlanValue | null | undefined, code: 'de' | 'en' = 'de') => costRows(labels(code), plan)

  it('words the lines the backend delivers with their signs, and the sum', () => {
    const list = rows(planValue())
    expect(list.map(row => row.id)).toEqual(['balance', 'tail_operating', 'tail_continuation', 'total'])
    expect(list.map(row => row.label)).toEqual([
      'Stromkosten bis zum Planende',
      'Strom im Ausblick nach dem Planende (bis 72 h nach Planstart)',
      'Wert der Akkuladung am Ende des Ausblicks',
      'Summe, die der Plan klein hält',
    ])
    expect(list.map(row => money(row.text))).toEqual(['+8,30 €', '+6,00 €', '−2,80 €', '11,50 €'])
    expect(list.map(row => row.total)).toEqual([false, false, false, true])
  })

  it('writes a negative sum and a credit with their sign', () => {
    const list = rows({ cost: { lines: [{ id: 'balance', amount_euro: 0.2 }, { id: 'vehicle_value', amount_euro: -0.5 }], total_euro: -0.3 } })
    expect(list.map(row => money(row.text))).toEqual(['+0,20 €', '−0,50 €', '−0,30 €'])
  })

  it('has no sum row where the backend delivers no sum', () => {
    expect(rows({ cost: { lines: [{ id: 'balance', amount_euro: 1 }], total_euro: null } }).map(row => row.id)).toEqual(['balance'])
  })

  it('has nothing without lines', () => {
    expect(rows(null)).toEqual([])
    expect(rows(undefined)).toEqual([])
    expect(rows({})).toEqual([])
    expect(rows({ cost: null })).toEqual([])
    expect(rows({ cost: { lines: [], total_euro: 0 } })).toEqual([])
  })

  it('names the parts in English and has every text in all three languages', () => {
    expect(rows(planValue(), 'en').map(row => row.label)).toEqual([
      'Electricity costs until the end of the plan',
      'Electricity in the outlook after the plan end (until 72 h after the plan start)',
      'Value of the battery charge at the end of the outlook',
      'Sum the plan keeps small',
    ])
    // Every id the backend delivers has its text (see COST_PARTS in energy/views/forecast_facts.py).
    const ids = ['balance', 'terminal', 'tail_operating', 'tail_continuation', 'vehicle_value', 'heat_terminal', 'vehicle_target', 'full_charge', 'reserve', 'break_even', 'import_limit', 'comfort', 'protection', 'other', 'total']
    for (const code of ['de', 'en', 'es'] as const) for (const id of ids) expect(languagePack(code).messages[`plan.cost_${id}`], `${code} ${id}`).toBeTruthy()
    for (const code of ['de', 'en', 'es'] as const) expect(languagePack(code).messages['plan.cost_tail_operating'], code).toContain('{hours}')
  })
})
