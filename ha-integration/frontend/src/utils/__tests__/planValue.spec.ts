import { describe, expect, it } from 'vitest'
import { createFormat } from '@/utils/format'
import type { Labels } from '@/utils/forecastTabs'
import { costRows, valueCard, valueChart, valueKpi } from '@/utils/planValue'
import { languagePack, testContext } from '@/test/host'
import { NOW, planValue, snapshot } from '@/test/fixtures/forecasts'
import type { BackendRequest } from '@/types/host'

function labels(code: 'de' | 'en' | 'es' = 'de'): Labels {
  const context = testContext({ code: code === 'es' ? 'de' : code, snapshot: snapshot(), request: (async () => ({})) as unknown as BackendRequest, now: NOW })
  const host = { t: context.t, decimal: context.decimal, locale: context.getLocale, now: context.now, lookup: context.lookup }
  return { t: context.t, decimal: context.decimal, lookup: context.lookup, format: createFormat(host as never, () => 'Europe/Berlin') }
}

const withTerminal = (values: Partial<NonNullable<ReturnType<typeof planValue>['terminal']>>) => {
  const base = planValue().terminal
  return planValue({ terminal: { ...base!, ...values } })
}

describe('value card', () => {
  it('words the worth of the next kWh at the charge the plan leaves, in ct/kWh over kWh', () => {
    const card = valueCard(labels(), planValue())
    expect(card?.title).toBe('Restwert der Akkuladung')
    expect(card?.chip).toBe('12 ct/kWh')
    expect(card?.sentence).toBe('Am Planende bleiben 3,2 kWh im Akku. Die nächste kWh wäre dann 12 ct wert.')
    expect(card?.note).toContain('je voller der Akku am Planende ist')
    expect(card?.steps).toHaveLength(5)
    expect(card?.steps[0]).toEqual({ from: 0, to: 1, ct: 30 })
    expect(card?.marker).toMatchObject({ kwh: 3.2, ct: 12, text: '12 ct/kWh bei 3,2 kWh' })
  })

  it('takes the nearest interval when the charge lies outside the curve', () => {
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: 9000 }))?.marker.ct).toBeCloseTo(6)
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: -50 }))?.marker.ct).toBeCloseTo(30)
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: 5000 }))?.marker.ct).toBeCloseTo(6)
  })

  it('does not claim that a fuller battery is worth less where the curve does not fall', () => {
    const rising = withTerminal({ curve: { energy_wh: [0, 1000, 2000], marginal_euro_per_kwh: [0.1, 0.2] } })
    expect(valueCard(labels(), rising)?.note).toBeNull()
  })

  it('has no card without a battery, without a curve or with one that does not hold together', () => {
    expect(valueCard(labels(), null)).toBeNull()
    expect(valueCard(labels(), planValue({ terminal: null }))).toBeNull()
    expect(valueCard(labels(), {})).toBeNull()
    expect(valueCard(labels(), withTerminal({ curve: { energy_wh: [0, 1000], marginal_euro_per_kwh: [0.1, 0.2] } }))).toBeNull()
    expect(valueCard(labels(), withTerminal({ curve: { energy_wh: [0], marginal_euro_per_kwh: [] } }))).toBeNull()
    expect(valueCard(labels(), withTerminal({ curve: { energy_wh: [0, 1000], marginal_euro_per_kwh: [Number.NaN] } }))).toBeNull()
    expect(valueCard(labels(), withTerminal({ curve: { energy_wh: [1000, 0], marginal_euro_per_kwh: [0.1] } }))).toBeNull()
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: Number.NaN }))).toBeNull()
  })

  it('writes the same in English', () => {
    const card = valueCard(labels('en'), planValue())
    expect(card?.title).toBe('Value of the battery charge left')
    expect(card?.sentence).toBe('3.2 kWh stay in the battery at the end of the plan. The next kWh would then be worth 12 ct.')
  })

  it('has every text in all three languages', () => {
    const keys = ['card_value', 'sentence_value', 'value_note', 'value_mark', 'value_kpi', 'value_kpi_note', 'value_series', 'value_marker', 'value_axis'].map(key => `forecasts.${key}`)
    for (const code of ['de', 'en', 'es'] as const) for (const key of keys) expect(languagePack(code).messages[key], `${code} ${key}`).toBeTruthy()
  })
})

describe('value figure of the overview', () => {
  it('shows the credit with the charge and the worth of the next kWh', () => {
    const figure = valueKpi(labels(), planValue())
    expect(figure).toMatchObject({ id: 'terminal-value', label: 'Wert der Restladung am Planende' })
    expect(figure?.value).toMatch(/^0,87\s€$/)
    expect(figure?.note).toBe('3,2 kWh bleiben im Akku, die nächste kWh ist 12 ct wert')
  })

  it('is absent where the card is', () => {
    expect(valueKpi(labels(), planValue({ terminal: null }))).toBeNull()
    expect(valueKpi(labels(), undefined)).toBeNull()
  })
})

describe('value chart', () => {
  const chart = () => {
    const l = labels()
    return valueChart(l, valueCard(l, planValue())!)
  }

  it('draws the steps from the first to the last charge and marks the planned charge', () => {
    const drawn = chart()
    expect(drawn?.line.startsWith('M0.00 ')).toBe(true)
    expect(drawn?.line.endsWith('H100.00')).toBe(true)
    expect(drawn?.line.match(/V/g)).toHaveLength(4)
    expect(drawn?.area.endsWith('Z')).toBe(true)
    // 3.2 of 5 kWh; 12 ct on an axis of 0 to 30 ct lies at 98 - 12/30 * 96 = 59.6 % from the top.
    expect(drawn?.marker.x).toBeCloseTo(64, 5)
    expect(drawn?.marker.y).toBeGreaterThan(55)
    expect(drawn?.marker.y).toBeLessThan(65)
  })

  it('labels the value axis in ct and the charge axis in kWh', () => {
    const drawn = chart()
    expect(drawn?.yTicks.map(tick => tick.label)[0]).toBe('0 ct')
    expect(drawn?.yTicks.every(tick => tick.y >= 0 && tick.y <= 100)).toBe(true)
    // Round numbers only: 0, 2 and 4 of 5 kWh.
    expect(drawn?.xTicks.map(tick => tick.label)).toEqual(['0', '2', '4'])
    expect(drawn?.xTicks.map(tick => tick.x)).toEqual([0, 40, 80])
  })
})

describe('cost split', () => {
  const rows = (parts: Record<string, number> | null | undefined, code: 'de' | 'en' = 'de') => costRows(labels(code), parts)
  const money = (value: string) => value.replace(/\s/g, ' ')

  it('names every part that is not zero, credits with a minus, and the sum', () => {
    const list = rows(planValue().objective)
    expect(list.map(row => row.id)).toEqual(['balance_eur', 'terminal_value_eur', 'heat_terminal_eur', 'total_eur'])
    expect(list.map(row => row.label)).toEqual([
      'Stromkosten im Planzeitraum',
      'Gutschrift für die Restladung im Akku',
      'Zuschlag für weniger Wärme im Haus am Planende',
      'Summe, die der Plan klein hält',
    ])
    expect(list.map(row => money(row.text))).toEqual(['+1,25 €', '−0,87 €', '+0,05 €', '0,43 €'])
    expect(list.map(row => row.total)).toEqual([false, false, false, true])
  })

  it('hides parts that are zero or round to zero', () => {
    const list = rows({ balance_eur: 2, comfort_penalty_eur: 0.004, protection_penalty_eur: 0, total_eur: 2.004 })
    expect(list.map(row => row.id)).toEqual(['balance_eur', 'total_eur'])
  })

  it('sums up what the panel has no words for, so that the rows add up', () => {
    const list = rows({ balance_eur: 1, future_penalty_eur: 0.5, total_eur: 1.5 })
    expect(list.map(row => [row.id, money(row.text)])).toEqual([['balance_eur', '+1,00 €'], ['other', '+0,50 €'], ['total_eur', '1,50 €']])
  })

  it('shows a credit of a part the panel knows with the sign it has in the sum', () => {
    const list = rows({ balance_eur: 0.2, vehicle_value_eur: 0.5, total_eur: -0.3 })
    expect(list.map(row => [row.id, money(row.text)])).toEqual([['balance_eur', '+0,20 €'], ['vehicle_value_eur', '−0,50 €'], ['total_eur', '−0,30 €']])
  })

  it('has nothing without parts or when all are zero', () => {
    expect(rows(null)).toEqual([])
    expect(rows(undefined)).toEqual([])
    expect(rows({})).toEqual([])
    expect(rows({ balance_eur: 0, terminal_value_eur: 0, total_eur: 0 })).toEqual([])
  })

  it('names the parts in English and has every text in all three languages', () => {
    expect(rows(planValue().objective, 'en')[0]?.label).toBe('Electricity costs in the planning period')
    const keys = ['title', 'intro', 'balance', 'terminal', 'vehicle_value', 'heat_terminal', 'vehicle_target', 'full_charge', 'reserve', 'break_even', 'import_limit', 'comfort', 'protection', 'other', 'total'].map(key => `plan.cost_${key}`)
    for (const code of ['de', 'en', 'es'] as const) for (const key of keys) expect(languagePack(code).messages[key], `${code} ${key}`).toBeTruthy()
  })
})
