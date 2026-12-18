/**
 * What the battery charge at the end of the plan is worth afterwards, and what the cost of the plan is made of.
 * The backend works out every figure and every decision (what the charge saves against an empty battery, the average
 * per kWh, whether every further kWh is worth less, the lines of the cost split with their signs and their sum); this
 * only words and formats them and lays out the diagram: a card of the Forecasts page, a figure of the overview and the
 * parts of the cost under the plan. Everything is absent when the backend delivers no such facts.
 */
import type { CostFacts, PlanValue } from '@/types/forecasts'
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
  /** Why every further kWh is worth less; null where the backend does not say that the worth clearly flattens. */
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

const clean = (value: number, digits: number): number => Math.round(value * 10 ** digits) / 10 ** digits || 0

/** The average worth per kWh in ct/kWh; whole cents from 10 ct on, one decimal below. */
function averageText(l: Labels, average: number): string {
  const digits = average >= 10 ? 0 : 1
  return `${l.decimal(clean(average, digits), digits)} ct/kWh`
}

/** The card of the Forecasts page for the battery at the end of the plan; null where the backend has no saving. */
export function valueCard(l: Labels, plan: PlanValue | null | undefined): ValueCardSpec | null {
  const saving = plan?.saving
  if (!saving) return null
  const { t, decimal, format } = l
  const charge = `${decimal(clean(saving.kwh, 1), 1)} kWh`
  const euro = format.euro(saving.worth_euro)
  return {
    title: t('forecasts.card_value'),
    chip: t('forecasts.value_chip', { ct: averageText(l, saving.average_ct_per_kwh) }),
    sentence: t('forecasts.sentence_value', { kwh: charge, euro }),
    note: saving.falls ? t('forecasts.value_note') : null,
    points: saving.curve.map(([kwh, worth]) => ({ kwh, euro: worth })),
    marker: { kwh: saving.kwh, euro: saving.worth_euro, text: t('forecasts.value_mark', { euro, kwh: charge }) },
    worth: saving.worth_euro,
    kwh: saving.kwh,
    average: saving.average_ct_per_kwh,
  }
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
 * The cost split of the plan in plain words: one row per line the backend delivers, with its sign, and the sum.
 * Empty when the backend delivers no lines.
 */
export function costRows(l: Labels, plan: PlanValue | null | undefined): CostRow[] {
  const cost: CostFacts | null | undefined = plan?.cost
  if (!cost?.lines.length) return []
  const { t, decimal, format } = l
  const money = (amount: number, signed: boolean): string => {
    const text = format.euro(Math.abs(amount))
    return amount < 0 ? `−${text}` : signed ? `+${text}` : text
  }
  const rows: CostRow[] = cost.lines.map(line => ({
    id: line.id,
    label: t(`plan.cost_${line.id}`, { hours: decimal(clean(line.hours ?? 0, 1), 1) }),
    text: money(line.amount_euro, true),
    total: false,
  }))
  if (cost.total_euro !== null) rows.push({ id: 'total', label: t('plan.cost_total'), text: money(cost.total_euro, false), total: true })
  return rows
}
