import { describe, expect, it } from 'vitest'
import { createFormat } from '@/utils/format'
import type { Labels } from '@/utils/forecastTabs'
import { costRows, valueCard, valueChart, valueKpi } from '@/utils/planValue'
import { languagePack, testContext } from '@/test/host'
import { NOW, planValue, snapshot } from '@/test/fixtures/forecasts'
import type { BackendRequest } from '@/types/host'
import type { PlanValue } from '@/types/forecasts'

function labels(code: 'de' | 'en' | 'es' = 'de'): Labels {
  const context = testContext({ code: code === 'es' ? 'de' : code, snapshot: snapshot(), request: (async () => ({})) as unknown as BackendRequest, now: NOW })
  const host = { t: context.t, decimal: context.decimal, locale: context.getLocale, now: context.now, lookup: context.lookup }
  return { t: context.t, decimal: context.decimal, lookup: context.lookup, format: createFormat(host as never, () => 'Europe/Berlin') }
}

const withTerminal = (values: Partial<NonNullable<ReturnType<typeof planValue>['terminal']>>) => {
  const base = planValue().terminal
  return planValue({ terminal: { ...base!, ...values } })
}
const withCurve = (energy_wh: number[], value_euro: number[], battery_energy_wh = 12500) => withTerminal({ battery_energy_wh, curve: { energy_wh, value_euro } })
const money = (value: string | undefined) => (value ?? '').replace(/\s/g, ' ')
/** The signed amount of a row of the cost split: "+8,30 €" is 8.3 and "−2,80 €" is -2.8. */
const amount = (text: string) => Number(text.replace(/[^\d,+−-]/g, '').replace('−', '-').replace(',', '.'))

/** A value curve of 100 points whose worth per kWh jumps between 45 and 22 ct from point to point, like the grid steps of EOS. */
function jagged(slope = (_index: number) => 1) {
  const energy: number[] = []
  const value: number[] = [-5]
  for (let index = 0; index < 100; index++) {
    energy.push(index * 150)
    if (index > 0) value.push((value[index - 1] ?? 0) + (index % 6 === 0 ? 0.22 : 0.45) * 0.15 * slope(index))
  }
  return { energy, value }
}

describe('value card', () => {
  it('words what the charge at the plan end saves against an empty battery, and the average worth per kWh', () => {
    const card = valueCard(labels(), planValue())
    expect(card?.title).toBe('Restwert der Akkuladung')
    expect(money(card?.sentence)).toBe('Die 12,5 kWh am Planende sparen danach etwa 5,26 €, verglichen mit einem leeren Akku.')
    // 5.26 EUR over 12.5 kWh.
    expect(card?.chip).toBe('42 ct/kWh im Schnitt')
    expect(card?.worth).toBeCloseTo(5.26, 10)
    expect(card?.average).toBeCloseTo(42.08, 8)
    expect(card?.note).toBe('Jede weitere kWh im Akku ist etwas weniger wert: die erste ersetzt später den teuersten Strom, jede weitere einen etwas günstigeren.')
    expect(card?.points).toHaveLength(7)
    expect(card?.points[0]).toEqual({ kwh: 0, euro: 0 })
    expect(card?.points[6]?.kwh).toBe(15)
    expect(card?.points[6]?.euro).toBeCloseTo(5.39, 10)
    expect(card?.marker.kwh).toBe(12.5)
    expect(card?.marker.euro).toBeCloseTo(5.26, 10)
    expect(money(card?.marker.text)).toBe('5,26 € bei 12,5 kWh')
  })

  it('never shows the credit of the objective as a worth', () => {
    const card = valueCard(labels(), planValue())
    expect(JSON.stringify([card?.chip, card?.sentence, card?.marker.text, valueKpi(labels(), planValue())])).not.toMatch(/3,2|−3|-3/)
  })

  it('does not depend on the level of the curve, only on the difference to the empty battery', () => {
    const base = planValue().terminal!.curve
    const shifted = withCurve([...base.energy_wh], base.value_euro.map(euro => euro + 100))
    expect(valueCard(labels(), shifted)?.worth).toBeCloseTo(5.26, 8)
    expect(valueCard(labels(), shifted)?.sentence).toBe(valueCard(labels(), planValue())?.sentence)
  })

  it('interpolates between the breakpoints and takes the nearest end for a charge beyond the curve', () => {
    // 1 kWh of the first 2.5 kWh that save 1.40 EUR.
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: 1000 }))?.worth).toBeCloseTo(0.56, 10)
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: 20000 }))?.worth).toBeCloseTo(5.39, 10)
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: 20000 }))?.marker.kwh).toBe(20)
  })

  it('has no card for an empty battery at the plan end or where the charge saves nothing', () => {
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: 0 }))).toBeNull()
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: -50 }))).toBeNull()
    expect(valueCard(labels(), withCurve([0, 5000, 10000], [-3, -3, -3]))).toBeNull()
    expect(valueCard(labels(), withCurve([0, 5000, 10000], [-3, -4, -5]))).toBeNull()
  })

  it('says that every further kWh is worth less only where the worth clearly flattens', () => {
    expect(valueCard(labels(), planValue())?.note).not.toBeNull()
    // The same worth per kWh everywhere, and one that rises.
    expect(valueCard(labels(), withCurve([0, 5000, 10000, 15000], [0, 2, 4, 6], 10000))?.note).toBeNull()
    expect(valueCard(labels(), withCurve([0, 5000, 10000, 15000], [0, 1, 3, 6], 10000))?.note).toBeNull()
    // Falling by 1.6 ct/kWh from the first to the last part of the curve is not clear enough.
    expect(valueCard(labels(), withCurve([0, 5000, 10000, 15000], [0, 2.08, 4.08, 6.08], 10000))?.note).toBeNull()
  })

  it('is not led astray by the steps of the grid: an even curve with a jagged worth per kWh does not flatten', () => {
    const { energy, value } = jagged()
    const card = valueCard(labels(), withCurve(energy, value, 12000))
    expect(card?.note).toBeNull()
    // Smoothed over the charge the worth is the one of the grid steps on average: about 41 ct/kWh.
    expect(card?.average).toBeGreaterThan(40)
    expect(card?.average).toBeLessThan(42.5)
    expect(card?.chip).toMatch(/^4[012] ct\/kWh im Schnitt$/)
  })

  it('still sees a jagged curve that flattens', () => {
    const { energy, value } = jagged(index => 1.6 - index / 80)
    expect(valueCard(labels(), withCurve(energy, value, 12000))?.note).not.toBeNull()
  })

  it('has no card without a battery, without a curve or with one that does not hold together', () => {
    expect(valueCard(labels(), null)).toBeNull()
    expect(valueCard(labels(), planValue({ terminal: null }))).toBeNull()
    expect(valueCard(labels(), {})).toBeNull()
    expect(valueCard(labels(), withCurve([0, 5000], [0]))).toBeNull()
    expect(valueCard(labels(), withCurve([0], [0]))).toBeNull()
    expect(valueCard(labels(), withCurve([0, 5000], [0, Number.NaN]))).toBeNull()
    expect(valueCard(labels(), withCurve([5000, 0], [0, 1]))).toBeNull()
    expect(valueCard(labels(), withCurve([0, 0], [0, 1]))).toBeNull()
    expect(valueCard(labels(), withTerminal({ battery_energy_wh: Number.NaN }))).toBeNull()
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
  it('shows what the charge saves against an empty battery, not the credit of the objective', () => {
    const figure = valueKpi(labels(), planValue())
    expect(figure).toMatchObject({ id: 'terminal-value', label: 'Wert der Restladung am Planende' })
    expect(figure?.value).toMatch(/^5,26\s€$/)
    expect(figure?.note).toBe('für 12,5 kWh am Planende, im Schnitt 42 ct/kWh')
  })

  it('is absent where the card is', () => {
    expect(valueKpi(labels(), planValue({ terminal: null }))).toBeNull()
    expect(valueKpi(labels(), undefined)).toBeNull()
    expect(valueKpi(labels(), withTerminal({ battery_energy_wh: 0 }))).toBeNull()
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

  it('rises without a step: the worth never falls where the curve does not', () => {
    const rising = heights(chart()!.line)
    expect(rising).toHaveLength(7)
    rising.slice(1).forEach((height, index) => expect(height).toBeLessThan(rising[index]!))
    // A jagged worth per kWh gives a smooth worth.
    const { energy, value } = jagged()
    const smooth = heights(chart(withCurve(energy, value, 12000))!.line)
    expect(smooth).toHaveLength(100)
    smooth.slice(1).forEach((height, index) => expect(height).toBeLessThanOrEqual(smooth[index]!))
  })

  it('labels the value axis in EUR and the charge axis in kWh, with round numbers only', () => {
    const drawn = chart()
    expect(drawn?.yTicks.map(tick => tick.label)).toEqual(['0 €', '2 €', '4 €', '6 €'])
    expect(drawn?.yTicks.every(tick => tick.y >= 0 && tick.y <= 100)).toBe(true)
    expect(drawn?.xTicks.map(tick => tick.label)).toEqual(['0', '5', '10', '15'])
    expect(drawn?.xTicks.map(tick => Math.round(tick.x))).toEqual([0, 33, 67, 100])
  })

  it('uses decimals on the value axis where the worth is small', () => {
    const drawn = chart(withCurve([0, 1000, 2000], [0, 0.3, 0.45], 1500))
    expect(drawn?.yTicks.map(tick => tick.label)).toEqual(['0 €', '0,2 €', '0,4 €', '0,6 €'])
  })
})

describe('cost split', () => {
  const rows = (plan: PlanValue | null | undefined, code: 'de' | 'en' = 'de') => costRows(labels(code), plan)
  const cells = (plan: PlanValue | null | undefined, code: 'de' | 'en' = 'de') => rows(plan, code).map(row => [row.id, money(row.text)])
  const objective = (parts: Record<string, number>, tail: PlanValue['tail'] = null): PlanValue => ({ tail, objective: parts })

  it('splits the credit for the battery into the power of the outlook and the charge at its end, with exact sums', () => {
    const list = rows(planValue())
    expect(list.map(row => row.id)).toEqual(['balance_eur', 'tail_operating', 'tail_continuation', 'total_eur'])
    expect(list.map(row => row.label)).toEqual([
      'Stromkosten bis zum Planende',
      'Strom im Ausblick nach dem Planende (bis 72 h nach Planstart)',
      'Wert der Akkuladung am Ende des Ausblicks',
      'Summe, die der Plan klein hält',
    ])
    expect(list.map(row => money(row.text))).toEqual(['+8,30 €', '+6,00 €', '−2,80 €', '11,50 €'])
    expect(list.map(row => row.total)).toEqual([false, false, false, true])
    // 8.30 + 6.00 - 2.80 = 11.50: no credit appears as a cost.
    const [balance, power, charge, sum] = list.map(row => amount(row.text)) as [number, number, number, number]
    expect(balance + power + charge).toBeCloseTo(sum, 10)
    expect(sum).toBe(11.5)
  })

  it('splits the real shape the same way: the two parts of the credit with their signs, a credit that is a cost', () => {
    const plan = objective({ balance_eur: 21.15, terminal_value_eur: -8.28, total_eur: 29.43 }, { operating_euro: -15.4, continuation_euro: 7.12, end_hour: 72 })
    expect(cells(plan)).toEqual([['balance_eur', '+21,15 €'], ['tail_operating', '+15,40 €'], ['tail_continuation', '−7,12 €'], ['total_eur', '29,43 €']])
  })

  it('shows one line with the sign the credit has in the sum where there is no outlook (a fixed price)', () => {
    const fixed = { balance_eur: 1.25, terminal_value_eur: 0.87, heat_terminal_eur: 0.05, total_eur: 0.43 }
    for (const tail of [null, undefined, { operating_euro: 0, continuation_euro: 0, end_hour: 48 }]) {
      const list = rows({ ...(tail === undefined ? {} : { tail }), objective: fixed })
      expect(list.map(row => row.id)).toEqual(['balance_eur', 'terminal_value_eur', 'heat_terminal_eur', 'total_eur'])
      expect(list.map(row => row.label)[1]).toBe('Wert der Restladung im Akku')
      expect(list.map(row => money(row.text))).toEqual(['+1,25 €', '−0,87 €', '+0,05 €', '0,43 €'])
    }
  })

  it('does not split what the two parts do not explain', () => {
    const plan = objective({ balance_eur: 8.3, terminal_value_eur: -3.2, total_eur: 11.5 }, { operating_euro: -6, continuation_euro: 2, end_hour: 72 })
    expect(cells(plan)).toEqual([['balance_eur', '+8,30 €'], ['terminal_value_eur', '+3,20 €'], ['total_eur', '11,50 €']])
    expect(cells(objective({ balance_eur: 8.3, terminal_value_eur: -3.2, total_eur: 11.5 }, { operating_euro: Number.NaN, continuation_euro: 2.8, end_hour: 72 })).map(row => row[0])).toEqual(['balance_eur', 'terminal_value_eur', 'total_eur'])
  })

  it('carries the sign each part has in the sum, so that the lines add up to the total: surcharges plus, credits minus', () => {
    const parts = {
      balance_eur: 1, terminal_value_eur: 0.5, vehicle_value_eur: 0.4, heat_terminal_eur: 0.3, vehicle_target_penalty_eur: 0.2,
      full_charge_penalty_eur: 0.1, reserve_penalty_eur: 0.05, ac_break_even_penalty_eur: 0.06, import_limit_penalty_eur: 0.07,
      comfort_penalty_eur: 0.08, protection_penalty_eur: 0.09, total_eur: 1.05,
    }
    const list = rows(objective(parts))
    const plain = list.filter(row => !row.total)
    expect(plain.map(row => row.id)).toEqual(Object.keys(parts).filter(key => key !== 'total_eur'))
    const signs = Object.fromEntries(plain.map(row => [row.id, Math.sign(amount(row.text))]))
    expect(signs).toEqual({
      balance_eur: 1, terminal_value_eur: -1, vehicle_value_eur: -1, heat_terminal_eur: 1, vehicle_target_penalty_eur: 1,
      full_charge_penalty_eur: 1, reserve_penalty_eur: 1, ac_break_even_penalty_eur: 1, import_limit_penalty_eur: 1,
      comfort_penalty_eur: 1, protection_penalty_eur: 1,
    })
    expect(plain.reduce((sum, row) => sum + amount(row.text), 0)).toBeCloseTo(amount(list[list.length - 1]!.text), 10)
  })

  it('hides parts that are zero or round to zero', () => {
    const list = rows(objective({ balance_eur: 2, comfort_penalty_eur: 0.004, protection_penalty_eur: 0, total_eur: 2.004 }))
    expect(list.map(row => row.id)).toEqual(['balance_eur', 'total_eur'])
  })

  it('sums up what the panel has no words for, so that the rows add up', () => {
    expect(cells(objective({ balance_eur: 1, future_penalty_eur: 0.5, total_eur: 1.5 }))).toEqual([['balance_eur', '+1,00 €'], ['other', '+0,50 €'], ['total_eur', '1,50 €']])
    // Also next to the split of the credit.
    const plan = objective({ balance_eur: 8.3, terminal_value_eur: -3.2, future_penalty_eur: 0.5, total_eur: 12 }, { operating_euro: -6, continuation_euro: 2.8, end_hour: 72 })
    expect(cells(plan).map(row => row[1])).toEqual(['+8,30 €', '+6,00 €', '−2,80 €', '+0,50 €', '12,00 €'])
  })

  it('shows a credit of a part the panel knows with the sign it has in the sum', () => {
    expect(cells(objective({ balance_eur: 0.2, vehicle_value_eur: 0.5, total_eur: -0.3 }))).toEqual([['balance_eur', '+0,20 €'], ['vehicle_value_eur', '−0,50 €'], ['total_eur', '−0,30 €']])
  })

  it('has nothing without parts or when all are zero', () => {
    expect(rows(null)).toEqual([])
    expect(rows(undefined)).toEqual([])
    expect(rows({})).toEqual([])
    expect(rows(objective({}))).toEqual([])
    expect(rows(objective({ balance_eur: 0, terminal_value_eur: 0, total_eur: 0 }, { operating_euro: 0, continuation_euro: 0, end_hour: 48 }))).toEqual([])
  })

  it('names the parts in English and has every text in all three languages', () => {
    expect(rows(planValue(), 'en').map(row => row.label)).toEqual([
      'Electricity costs until the end of the plan',
      'Electricity in the outlook after the plan end (until 72 h after the plan start)',
      'Value of the battery charge at the end of the outlook',
      'Sum the plan keeps small',
    ])
    const keys = ['title', 'intro', 'balance', 'terminal', 'tail_operating', 'tail_continuation', 'vehicle_value', 'heat_terminal', 'vehicle_target', 'full_charge', 'reserve', 'break_even', 'import_limit', 'comfort', 'protection', 'other', 'total'].map(key => `plan.cost_${key}`)
    for (const code of ['de', 'en', 'es'] as const) for (const key of keys) expect(languagePack(code).messages[key], `${code} ${key}`).toBeTruthy()
    for (const code of ['de', 'en', 'es'] as const) expect(languagePack(code).messages['plan.cost_tail_operating'], code).toContain('{hours}')
  })
})
