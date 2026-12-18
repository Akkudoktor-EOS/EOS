import { ref, shallowRef, type Ref, type ShallowRef } from 'vue'
import type { Host } from '@/types/host'
import { OVERVIEW_STATUSES, type ForecastAnswer, type OverviewStatus, type ViewStatus } from '@/types/forecasts'

/** The overview refreshes at least this often; the backend keeps an answer for the same time. */
export const RELOAD_MS = 5 * 60_000

const known = (status: string): status is OverviewStatus => (OVERVIEW_STATUSES as readonly string[]).includes(status)

export interface ForecastLoader {
  readonly data: ShallowRef<ForecastAnswer | null>
  readonly status: Ref<ViewStatus>
  /** Load now; a reload keeps the data that is already visible and ignores late answers. */
  load(): Promise<void>
  /** Reload when the last load is older than RELOAD_MS. */
  refreshIfStale(): void
  /** Answers of running requests are discarded (page closed). */
  cancel(): void
}

export function useForecastOverview(host: Host): ForecastLoader {
  const data = shallowRef<ForecastAnswer | null>(null)
  const status = ref<ViewStatus>('loading')
  let generation = 0
  let loadedAt = 0

  async function load(): Promise<void> {
    const token = ++generation
    // A page that already shows an overview stays as it is when a reload does not bring a new one.
    const shown = data.value?.overview != null
    loadedAt = host.now()
    if (!shown) status.value = 'loading'
    try {
      const result = await host.request<ForecastAnswer>('forecast_overview')
      if (token !== generation) return
      // An answer that claims to be available without an overview is as good as a failure; so is a read error
      // of the backend, which answers 'unavailable' instead of failing the request.
      const usable = known(result?.status) && (result.status !== 'available' || result.overview != null)
      if (usable && !(shown && result.status === 'unavailable')) {
        data.value = result
        status.value = result.status as OverviewStatus
      } else if (!shown) status.value = 'unavailable'
    } catch {
      if (token !== generation) return
      if (!shown) {
        data.value = null
        status.value = 'unavailable'
      }
    }
  }

  function refreshIfStale(): void {
    if (status.value === 'loading') return
    if (host.now() - loadedAt >= RELOAD_MS) void load()
  }

  return { data, status, load, refreshIfStale, cancel: () => void ++generation }
}
