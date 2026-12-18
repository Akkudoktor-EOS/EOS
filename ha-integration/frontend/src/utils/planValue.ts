/**
 * What EOS credits for the energy that stays in the battery at the end of the plan, and what the objective of the
 * plan is made of. EOS prepares the figures; this only words them and lays them out: the worth of the next kWh
 * over the charge (a card of the Forecasts page), the credit as a figure of the overview, and the parts of the
 * objective in plain words (under the plan). Everything is absent when EOS has no such figures.
 */
import type { ObjectiveParts, PlanValue, TerminalValue } from '@/types/forecasts'
import { axisOf } from '@/utils/forecastGeometry'
import type { Kpi, Labels } from '@/utils/forecastTabs'

/** One interval of the curve: the next kWh between `from` and `to` kWh of charge is worth `ct` ct. */
export interface ValueStep {
  readonly from: number
  readonly to: number
  readonly ct: number
}

export interface ValueMarker {
  /** Charge at the end of the plan [kWh]. */
  readonly kwh: number
  /** Worth of the next kWh at that charge [ct/kWh]. */
  readonly ct: number
  readonly text: string
}

export interface ValueCardSpec {
  readonly title: string
  /** The worth of the next kWh at the end of the plan, as the chip of the card. */
  readonly chip: string
  readonly sentence: string
  /** Why a full battery is worth less per kWh; null where the curve does not fall. */
  readonly note: string | null
  readonly steps: readonly ValueStep[]
  readonly marker: ValueMarker
}

const KWH = 1000
const clean = (value: number, digits: number): number => Math.round(value * 10 ** digits) / 10 ** digits || 0

/** The curve of a report as steps in kWh and ct/kWh; null for a curve that does not hold together. */
function stepsOf(terminal: TerminalValue): ValueStep[] | null {
  const { energy_wh: energy, marginal_euro_per_kwh: marginal } = terminal.curve
  if (energy.length < 2 || marginal.length !== energy.length - 1) return null
  const steps: ValueStep[] = []
  for (let index = 0; index < marginal.length; index++) {
    const from = energy[index]
    const to = energy[index + 1]
    const euro = marginal[index]
    if (from === undefined || to === undefined || euro === undefined || ![from, to, euro].every(Number.isFinite) || to < from) return null
    steps.push({ from: from / KWH, to: to / KWH, ct: euro * 100 })
  }
  return steps
}

/** The step the charge lies in; a charge beyond the ends of the curve takes the nearest step. */
function stepAt(steps: readonly ValueStep[], kwh: number): ValueStep | null {
  return steps.find(step => kwh >= step.from && kwh < step.to) ?? (kwh < (steps[0]?.from ?? 0) ? steps[0] : steps[steps.length - 1]) ?? null
}

/** Whether the next kWh is worth less in the last step than in the first: only then "fuller means less" is true. */
const falls = (steps: readonly ValueStep[]): boolean => (steps[0]?.ct ?? 0) > (steps[steps.length - 1]?.ct ?? 0)

/** The card of the Forecasts page for the battery at the end of the plan; null without a battery or a usable curve. */
export function valueCard(l: Labels, plan: PlanValue | null | undefined): ValueCardSpec | null {
  const terminal = plan?.terminal
  if (!terminal || !Number.isFinite(terminal.battery_energy_wh)) return null
  const steps = stepsOf(terminal)
  if (!steps) return null
  const kwh = terminal.battery_energy_wh / KWH
  const step = stepAt(steps, kwh)
  if (!step) return null
  const { t, decimal } = l
  const worth = `${decimal(clean(step.ct, 1), 1)} ct`
  const charge = `${decimal(clean(kwh, 1), 1)} kWh`
  return {
    title: t('forecasts.card_value'),
    chip: `${worth}/kWh`,
    sentence: t('forecasts.sentence_value', { kwh: charge, ct: worth }),
    note: falls(steps) ? t('forecasts.value_note') : null,
    steps,
    marker: { kwh, ct: step.ct, text: t('forecasts.value_mark', { ct: worth, kwh: charge }) },
  }
}

/** The credit for the charge at the end of the plan as a figure of the overview; null where there is no card. */
export function valueKpi(l: Labels, plan: PlanValue | null | undefined): Kpi | null {
  const card = valueCard(l, plan)
  const terminal = plan?.terminal
  if (!card || !terminal) return null
  const { t, decimal, format } = l
  return {
    id: 'terminal-value',
    label: t('forecasts.value_kpi'),
    value: format.euro(terminal.credited_euro),
    note: t('forecasts.value_kpi_note', { kwh: `${decimal(clean(card.marker.kwh, 1), 1)} kWh`, ct: `${decimal(clean(card.marker.ct, 1), 1)} ct` }),
  }
}

export interface ValueChart {
  /** Labelled lines of the value axis, 0 at the bottom of the plot and 100 at the top. */
  readonly yTicks: readonly { readonly value: number; readonly y: number; readonly label: string }[]
  readonly xTicks: readonly { readonly value: number; readonly x: number; readonly label: string }[]
  /** The curve as steps over the charge, and the area below it. */
  readonly line: string
  readonly area: string
  /** The marker in percent of the plot. */
  readonly marker: { readonly x: number; readonly y: number }
}

/** The plot of the card in percent of its width and height: round axes, the steps as one path and the marker. */
export function valueChart(l: Labels, spec: ValueCardSpec): ValueChart | null {
  const first = spec.steps[0]
  const last = spec.steps[spec.steps.length - 1]
  if (!first || !last || last.to <= first.from) return null
  const values = spec.steps.map(step => step.ct)
  const axis = axisOf(Math.min(0, ...values), Math.max(0, ...values), 3)
  const width = last.to - first.from
  const x = (kwh: number) => ((Math.min(Math.max(kwh, first.from), last.to) - first.from) / width) * 100
  const y = (ct: number) => 98 - ((ct - axis.min) / (axis.max - axis.min)) * 96
  const base = y(Math.max(axis.min, 0))
  // Each step is a horizontal run; the move to the next level is the vertical line that starts the next one.
  let line = ''
  spec.steps.forEach((step, index) => {
    const level = y(step.ct).toFixed(1)
    line += index === 0 ? `M${x(step.from).toFixed(2)} ${level}` : `V${level}`
    line += `H${x(step.to).toFixed(2)}`
  })
  const area = `${line}V${base.toFixed(1)}H${x(first.from).toFixed(2)}Z`
  const digits = axis.ticks.every(tick => Number.isInteger(tick)) ? 0 : 1
  return {
    yTicks: axis.ticks.map(value => ({ value, y: y(value), label: `${l.decimal(value, digits)} ct` })),
    xTicks: axisOf(first.from, last.to, 4).ticks
      .filter(value => value >= first.from && value <= last.to)
      .map(value => ({ value, x: x(value), label: `${l.decimal(value, Number.isInteger(value) ? 0 : 1)}` })),
    line,
    area,
    marker: { x: x(spec.marker.kwh), y: y(spec.marker.ct) },
  }
}

export interface CostRow {
  readonly id: string
  readonly label: string
  /** Signed amount: a cost with a plus, a credit with a minus. */
  readonly text: string
  /** The sum the plan minimizes. */
  readonly total: boolean
}

/** The parts of the objective in the order they are shown, with the sign they carry in the sum (credits are subtracted). */
const COST_PARTS: readonly (readonly [key: string, sign: 1 | -1, label: string])[] = [
  ['balance_eur', 1, 'plan.cost_balance'],
  ['terminal_value_eur', -1, 'plan.cost_terminal'],
  ['vehicle_value_eur', -1, 'plan.cost_vehicle_value'],
  ['heat_terminal_eur', 1, 'plan.cost_heat_terminal'],
  ['vehicle_target_penalty_eur', 1, 'plan.cost_vehicle_target'],
  ['full_charge_penalty_eur', 1, 'plan.cost_full_charge'],
  ['reserve_penalty_eur', 1, 'plan.cost_reserve'],
  ['ac_break_even_penalty_eur', 1, 'plan.cost_break_even'],
  ['import_limit_penalty_eur', 1, 'plan.cost_import_limit'],
  ['comfort_penalty_eur', 1, 'plan.cost_comfort'],
  ['protection_penalty_eur', 1, 'plan.cost_protection'],
]
const TOTAL = 'total_eur'

/**
 * The cost split of the plan: every part that is not zero in plain words, a row for what EOS adds that the panel
 * does not name, and the sum. Empty when EOS delivers no parts or all of them are zero.
 */
export function costRows(l: Labels, parts: ObjectiveParts | null | undefined): CostRow[] {
  if (!parts) return []
  const { t, format } = l
  const money = (amount: number, signed: boolean): string => {
    const text = format.euro(Math.abs(amount))
    return amount < 0 ? `−${text}` : signed ? `+${text}` : text
  }
  const rows: CostRow[] = []
  let known = 0
  for (const [key, sign, label] of COST_PARTS) {
    const value = parts[key]
    if (typeof value !== 'number' || !Number.isFinite(value)) continue
    known += sign * value
    const amount = sign * value
    if (clean(amount, 2) !== 0) rows.push({ id: key, label: t(label), text: money(amount, true), total: false })
  }
  const total = parts[TOTAL]
  if (typeof total === 'number' && Number.isFinite(total)) {
    // Parts of a newer EOS that the panel has no words for stay visible as one row, so the rows add up to the sum.
    const rest = total - known
    if (clean(rest, 2) !== 0) rows.push({ id: 'other', label: t('plan.cost_other'), text: money(rest, true), total: false })
    if (rows.length) rows.push({ id: TOTAL, label: t('plan.cost_total'), text: money(total, false), total: true })
  }
  return rows
}
