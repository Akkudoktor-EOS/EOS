import { inject, ref, type InjectionKey, type Ref, type ShallowRef } from 'vue'
import type { Host, PanelSnapshot } from '@/types/host'
import { createFormat, type Format } from '@/utils/format'
import type { Labels, TabKey } from '@/utils/forecastTabs'
import { useForecastOverview, type ForecastLoader } from '@/composables/useForecastOverview'

/** How many past days the charts show next to the forecast. */
export const BACK_CHOICES = [1, 3, 7] as const

/** Everything the Forecasts page shares between its components. */
export interface ForecastsStore {
  readonly host: Host
  readonly loader: ForecastLoader
  /** The open tab; falls back to the overview when EOS has no data for it. */
  readonly tab: Ref<TabKey>
  /** Past days shown in the charts. */
  readonly back: Ref<number>
  readonly format: Format
  readonly labels: Labels
}

export const FORECASTS_STORE: InjectionKey<ForecastsStore> = Symbol('eos-forecasts')

/** `loader` is shared with the overview page's plan panel, so both read EOS once. */
export function createForecastsStore(host: Host, snapshot: ShallowRef<PanelSnapshot>, loader: ForecastLoader = useForecastOverview(host)): ForecastsStore {
  // Days of the overview start at midnight of the location EOS plans for.
  const format = createFormat(host, () => loader.data.value?.overview?.timezone ?? snapshot.value.zone)
  return {
    host,
    loader,
    tab: ref<TabKey>('overview'),
    back: ref<number>(BACK_CHOICES[0]),
    format,
    labels: { t: host.t, decimal: host.decimal, format, lookup: host.lookup },
  }
}

export function useForecastsStore(): ForecastsStore {
  const state = inject(FORECASTS_STORE)
  if (!state) throw new Error('Forecasts state is not provided')
  return state
}
