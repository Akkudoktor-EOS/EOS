/**
 * The colour of a series of the operating-point chart: it encodes the outdoor temperature on a diverging scale. Cold is blue,
 * around 0 °C the scale is a neutral grey and warm is orange. The steps are fixed mid-tone colours that keep their contrast
 * against the dark and the light surface of the panel; each side of zero is stretched over the range the data has on that side,
 * so the coldest series is always the deepest blue and the warmest the deepest orange.
 */

/** Position -1 (coldest) to +1 (warmest) and the colour there. */
const STEPS: readonly (readonly [number, string])[] = [
  [-1, '#2f6fd6'],
  [-0.5, '#5d93d8'],
  [0, '#8791a1'],
  [0.5, '#e0a050'],
  [1, '#dd6b10'],
]

function channels(hex: string): [number, number, number] {
  return [1, 3, 5].map(at => Number.parseInt(hex.slice(at, at + 2), 16)) as [number, number, number]
}

function mix(from: string, to: string, share: number): string {
  const [a, b] = [channels(from), channels(to)]
  return `#${a.map((value, index) => Math.round(value + (b[index]! - value) * share).toString(16).padStart(2, '0')).join('')}`
}

/** Where a temperature lies on the scale (-1 to +1): 0 °C is the middle, the coldest and the warmest temperature of the data are the ends. */
export function scalePosition(temperature: number, low: number, high: number): number {
  if (temperature < 0) return low < 0 ? Math.max(-1, -(temperature / low)) : 0
  return temperature > 0 && high > 0 ? Math.min(1, temperature / high) : 0
}

/** The colour (`#rrggbb`) of a series with this outdoor temperature, for data between `low` and `high` °C. */
export function outdoorColor(temperature: number, low: number, high: number): string {
  const position = scalePosition(temperature, low, high)
  const upper = STEPS.findIndex(([at]) => at >= position)
  const [toAt, to] = STEPS[Math.max(upper, 0)]!
  if (upper <= 0) return to
  const [fromAt, from] = STEPS[upper - 1]!
  return mix(from, to, (position - fromAt) / (toAt - fromAt))
}

/** A CSS gradient from the lowest to the highest outdoor temperature of the data. */
export function legendGradient(low: number, high: number, stops = 7): string {
  const colors = Array.from({ length: stops }, (_, index) => {
    const share = index / (stops - 1)
    return `${outdoorColor(low + (high - low) * share, low, high)} ${(share * 100).toFixed(0)}%`
  })
  return `linear-gradient(90deg, ${colors.join(', ')})`
}
