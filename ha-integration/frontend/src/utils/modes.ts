import type { Host } from '@/types/host'

/** EOS operating modes: text key and the colour token of the panel (same table as app.js). */
export const MODES: Readonly<Record<string, readonly [string, string]>> = {
  IDLE: ['mode.idle', 'grid'],
  NON_EXPORT: ['mode.pv', 'battery'],
  SELF_CONSUMPTION: ['mode.own', 'house'],
  FORCED_CHARGE: ['mode.grid', 'car'],
  GRID_SUPPORT_IMPORT: ['mode.grid', 'car'],
  FORCED_DISCHARGE: ['mode.discharge', 'heat'],
  GRID_SUPPORT_EXPORT: ['mode.discharge', 'heat'],
  PEAK_SHAVING: ['mode.peak', 'solar'],
  CHARGING: ['mode.charging', 'car'],
  DISCONNECTED: ['mode.disconnected', 'edge'],
}

/** Labels for backend states; an unknown value is shown as sent instead of a missing text. */
export function createStateLabels(host: Host) {
  const mode = (value: string | null | undefined): string => {
    const entry = value ? MODES[value] : undefined
    return entry ? host.t(entry[0]) : (value ?? '—')
  }
  return {
    mode,
    /** Name and explanation of a mode interval; a planned battery interval is named by its forecast effect. */
    interval(row: { readonly mode: string | null; readonly effect?: string }): { readonly label: string; readonly mode: string; readonly detail: string } {
      const name = row.mode ? mode(row.mode) : host.t('timeline.no_data')
      if (!row.mode || !row.effect) return { label: name, mode: name, detail: name }
      return {
        label: host.t(`timeline.effect_${row.effect}`),
        mode: name,
        detail: host.t('timeline.effect_detail', { effect: host.t(`plan_event.effect_${row.effect}`), mode: name }),
      }
    },
    state(prefix: string, value: string | null | undefined): string {
      return value ? (host.lookup(`${prefix}.${value}`) ?? value) : ''
    },
  }
}

export type StateLabels = ReturnType<typeof createStateLabels>
