/**
 * What the battery charge at the end of the plan is worth afterwards, and what the objective of the plan is made of.
 * EOS prepares the figures; this only words them and lays them out: the savings of the charge against an empty
 * battery over the charge (a card of the Forecasts page) and as a figure of the overview, and the parts of the
 * objective in plain words (under the plan). Everything is absent when EOS has no such figures.
 *
 * The value curve of EOS includes the cost of the power in the outlook after the plan end, so its level means
 * nothing on its own: only the difference between a charge and an empty battery is a worth. The credit of the
 * objective (`terminal_value_eur`) is that level and is therefore never shown as a worth.
 */
import type { ObjectiveParts, PlanTail, PlanValue, TerminalValue } from '@/types/forecasts'
import { axisOf } from '@/utils/forecastGeometry'
import type { Kpi, Labels } from '@/utils/forecastTabs'

/** The worth of a charge: what it saves against an empty battery. */
export interface ValuePoint {
  readonly kwh: number
  readonly euro: number
}

export interface ValueMarker {
  /** Charge at the end of the plan [kWh]. */
  readonly kwh: number
  /** What that charge saves against an empty battery [EUR]. */
  readonly euro: number
  readonly text: string
}

export interface ValueCardSpec {
  readonly title: string
  /** The average worth per kWh of the charge at the end of the plan, as the chip of the card. */
  readonly chip: string
  readonly sentence: string
  /** Why every further kWh is worth less; null where the worth does not clearly flatten. */
  readonly note: string | null
  /** The worth over the charge, one point per breakpoint of the curve. */
  readonly points: readonly ValuePoint[]
  readonly marker: ValueMarker
  /** What the charge at the end of the plan saves against an empty battery [EUR]. */
  readonly worth: number
  /** The charge at the end of the plan [kWh]. */
  readonly kwh: number
  /** The worth per kWh, averaged over the charge [ct/kWh]. */
  readonly average: number
}

const KWH = 1000
const clean = (value: number, digits: number): number => Math.round(value * 10 ** digits) / 10 ** digits || 0

/** The slope of the worth is read over at least this many kWh: the curve of EOS steps from grid point to grid point. */
const SMOOTH_KWH = 1
/** The slope has to fall by more than this [ct/kWh] before the card says that every further kWh is worth less. */
const FALL_CT = 2
/** A charge that saves less than this is no card. */
const MIN_WORTH_EUR = 0.005

/** The worth over the charge: the curve relative to its first point (the empty battery); null for one that does not hold together. */
function pointsOf(terminal: TerminalValue): ValuePoint[] | null {
  const { energy_wh: energy, value_euro: value } = terminal.curve
  if (energy.length < 2 || value.length !== energy.length) return null
  const base = value[0]
  const points: ValuePoint[] = []
  for (let index = 0; index < energy.length; index++) {
    const wh = energy[index]
    const euro = value[index]
    const before = points[points.length - 1]
    if (base === undefined || wh === undefined || euro === undefined || ![wh, euro, base].every(Number.isFinite)) return null
    if (before && wh / KWH < before.kwh) return null
    points.push({ kwh: wh / KWH, euro: euro - base })
  }
  return points
}

/** The worth at a charge, interpolated between the breakpoints; a charge beyond the ends of the curve takes the nearest end. */
function worthAt(points: readonly ValuePoint[], kwh: number): number {
  const first = points[0]
  const last = points[points.length - 1]
  if (!first || !last) return 0
  if (kwh <= first.kwh) return first.euro
  if (kwh >= last.kwh) return last.euro
  for (let index = 1; index < points.length; index++) {
    const from = points[index - 1]
    const to = points[index]
    if (!from || !to || kwh > to.kwh) continue
    const width = to.kwh - from.kwh
    return width > 0 ? from.euro + ((to.euro - from.euro) * (kwh - from.kwh)) / width : to.euro
  }
  return last.euro
}

/** The worth per kWh between two charges [ct/kWh]. */
const slope = (points: readonly ValuePoint[], from: number, to: number): number => ((worthAt(points, to) - worthAt(points, from)) / (to - from)) * 100

/**
 * Whether the worth per kWh clearly falls from the empty to the full battery. It is read over windows of at least
 * one kWh (a quarter of the curve for a large battery), so the steps of the grid do not decide it.
 */
function flattens(points: readonly ValuePoint[]): boolean {
  const first = points[0]
  const last = points[points.length - 1]
  if (!first || !last) return false
  const span = last.kwh - first.kwh
  if (span <= 0) return false
  const window = Math.min(Math.max(SMOOTH_KWH, span / 4), span / 2)
  return slope(points, first.kwh, first.kwh + window) - slope(points, last.kwh - window, last.kwh) > FALL_CT
}

/** The card of the Forecasts page for the battery at the end of the plan; null without a battery, a usable curve or a worth. */
export function valueCard(l: Labels, plan: PlanValue | null | undefined): ValueCardSpec | null {
  const terminal = plan?.terminal
  if (!terminal || !Number.isFinite(terminal.battery_energy_wh)) return null
  const points = pointsOf(terminal)
  const first = points?.[0]
  const last = points?.[points.length - 1]
  if (!points || !first || !last || last.kwh <= first.kwh) return null
  const kwh = terminal.battery_energy_wh / KWH
  const at = Math.min(Math.max(kwh, first.kwh), last.kwh)
  const worth = worthAt(points, at)
  if (!(worth >= MIN_WORTH_EUR) || at <= first.kwh) return null
  const average = (worth * 100) / (at - first.kwh)
  const { t, decimal, format } = l
  const charge = `${decimal(clean(kwh, 1), 1)} kWh`
  const euro = format.euro(worth)
  return {
    title: t('forecasts.card_value'),
    chip: t('forecasts.value_chip', { ct: averageText(l, average) }),
    sentence: t('forecasts.sentence_value', { kwh: charge, euro }),
    note: flattens(points) ? t('forecasts.value_note') : null,
    points,
    marker: { kwh, euro: worth, text: t('forecasts.value_mark', { euro, kwh: charge }) },
    worth,
    kwh,
    average,
  }
}

/** The average worth per kWh in ct/kWh; whole cents from 10 ct on, one decimal below. */
function averageText(l: Labels, average: number): string {
  const digits = average >= 10 ? 0 : 1
  return `${l.decimal(clean(average, digits), digits)} ct/kWh`
}

/** What the charge at the end of the plan saves against an empty battery, as a figure of the overview; null where there is no card. */
export function valueKpi(l: Labels, plan: PlanValue | null | undefined): Kpi | null {
  const card = valueCard(l, plan)
  if (!card) return null
  const { t, decimal, format } = l
  return {
    id: 'terminal-value',
    label: t('forecasts.value_kpi'),
    value: format.euro(card.worth),
    note: t('forecasts.value_kpi_note', { kwh: `${decimal(clean(card.kwh, 1), 1)} kWh`, ct: averageText(l, card.average) }),
  }
}

export interface ValueChart {
  /** Labelled lines of the value axis, 0 at the bottom of the plot and 100 at the top. */
  readonly yTicks: readonly { readonly value: number; readonly y: number; readonly label: string }[]
  readonly xTicks: readonly { readonly value: number; readonly x: number; readonly label: string }[]
  /** The worth over the charge as one line, and the area below it. */
  readonly line: string
  readonly area: string
  /** The marker in percent of the plot. */
  readonly marker: { readonly x: number; readonly y: number }
}

/** The plot of the card in percent of its width and height: round axes, the worth as one line and the marker. */
export function valueChart(l: Labels, spec: ValueCardSpec): ValueChart | null {
  const first = spec.points[0]
  const last = spec.points[spec.points.length - 1]
  if (!first || !last || last.kwh <= first.kwh) return null
  const values = spec.points.map(point => point.euro)
  const axis = axisOf(Math.min(0, ...values), Math.max(0, ...values), 3)
  const width = last.kwh - first.kwh
  const x = (kwh: number) => ((Math.min(Math.max(kwh, first.kwh), last.kwh) - first.kwh) / width) * 100
  const y = (euro: number) => 98 - ((euro - axis.min) / (axis.max - axis.min)) * 96
  const line = spec.points.map((point, index) => `${index === 0 ? 'M' : 'L'}${x(point.kwh).toFixed(2)} ${y(point.euro).toFixed(1)}`).join('')
  const area = `${line}V${y(Math.max(axis.min, 0)).toFixed(1)}H${x(first.kwh).toFixed(2)}Z`
  const digits = axis.ticks.every(tick => Number.isInteger(tick)) ? 0 : axis.ticks.every(tick => Number.isInteger(tick * 10)) ? 1 : 2
  return {
    yTicks: axis.ticks.map(value => ({ value, y: y(value), label: `${l.decimal(value, digits)} €` })),
    xTicks: axisOf(first.kwh, last.kwh, 4).ticks
      .filter(value => value >= first.kwh && value <= last.kwh)
      .map(value => ({ value, x: x(value), label: `${l.decimal(value, Number.isInteger(value) ? 0 : 1)}` })),
    line,
    area,
    marker: { x: x(spec.marker.kwh), y: y(spec.marker.euro) },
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

/**
 * The parts of the objective in the order they are shown, with the sign they carry in the sum: a credit is
 * subtracted, a surcharge added. The balance and the surcharges are costs, the value of the battery and of the
 * vehicle are credits (the value of the battery can be negative where the outlook costs more than the charge saves).
 */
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
const TERMINAL = 'terminal_value_eur'
/** The two parts of the credit must add up to it this closely [EUR] before the credit is shown as two lines. */
const TAIL_TOLERANCE_EUR = 0.005

/** The split of the credit when it explains the credit; null for a fixed price (both parts 0) or a figure that does not add up. */
function tailOf(tail: PlanTail | null | undefined, credit: number): PlanTail | null {
  if (!tail || ![tail.operating_euro, tail.continuation_euro, tail.end_hour].every(Number.isFinite)) return null
  return Math.abs(tail.operating_euro + tail.continuation_euro - credit) <= TAIL_TOLERANCE_EUR ? tail : null
}

/**
 * The cost split of the plan: every part that is not zero in plain words, a row for what EOS adds that the panel
 * does not name, and the sum. Where the planning looked ahead, the credit for the battery is split into the power of
 * the outlook after the plan end and the value of the charge at its end, so no credit appears as a cost; otherwise it
 * is one line with the sign it has in the sum. Empty when EOS delivers no parts or all of them are zero.
 */
export function costRows(l: Labels, plan: PlanValue | null | undefined): CostRow[] {
  const parts: ObjectiveParts | null | undefined = plan?.objective
  if (!parts) return []
  const { t, decimal, format } = l
  const money = (amount: number, signed: boolean): string => {
    const text = format.euro(Math.abs(amount))
    return amount < 0 ? `−${text}` : signed ? `+${text}` : text
  }
  const rows: CostRow[] = []
  const add = (id: string, label: string, amount: number): void => {
    if (clean(amount, 2) !== 0) rows.push({ id, label, text: money(amount, true), total: false })
  }
  let known = 0
  for (const [key, sign, label] of COST_PARTS) {
    const value = parts[key]
    if (typeof value !== 'number' || !Number.isFinite(value)) continue
    known += sign * value
    const tail = key === TERMINAL ? tailOf(plan?.tail, value) : null
    if (tail) {
      add('tail_operating', t('plan.cost_tail_operating', { hours: decimal(clean(tail.end_hour, 1), 1) }), -tail.operating_euro)
      add('tail_continuation', t('plan.cost_tail_continuation'), -tail.continuation_euro)
    } else {
      add(key, t(label), sign * value)
    }
  }
  const total = parts[TOTAL]
  if (typeof total === 'number' && Number.isFinite(total)) {
    // Parts of a newer EOS that the panel has no words for stay visible as one row, so the rows add up to the sum.
    add('other', t('plan.cost_other'), total - known)
    if (rows.length) rows.push({ id: TOTAL, label: t('plan.cost_total'), text: money(total, false), total: true })
  }
  return rows
}
