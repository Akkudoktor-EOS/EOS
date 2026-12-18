import { inject, ref, type InjectionKey, type Ref, type ShallowRef } from 'vue'
import type { Host } from '@/types/host'
import type { OverviewSnapshot } from '@/types/overview'
import { useForecastOverview, type ForecastLoader } from '@/composables/useForecastOverview'
import { createFlowNodes, type FlowNodes } from '@/utils/energyFlow'
import { createFormat, type Format } from '@/utils/format'
import { createStateLabels, type StateLabels } from '@/utils/modes'
import { createPlanOverview, PLAN_RANGES, type PlanOverview, type PlanRange } from '@/utils/planOverview'

/** State of the overview page: the current snapshot and its presentation helpers. */
export interface OverviewStore {
  readonly host: Host
  readonly snapshot: ShallowRef<OverviewSnapshot>
  /** Time of the shown snapshot. */
  readonly now: ShallowRef<number>
  /** Versioned logo of the panel build for the hub of the flow. */
  readonly logo: string
  readonly format: Format
  readonly states: StateLabels
  readonly flow: FlowNodes
  readonly plan: PlanOverview
  /** The forecast overview of EOS; the plan panel takes the heat pump plan and the outlook beyond 24 h from it. */
  readonly forecast: ForecastLoader
  /** Hours the plan panel shows; a range the plan does not reach falls back to the next shorter one. */
  readonly planRange: Ref<PlanRange>
}

export const OVERVIEW_STORE: InjectionKey<OverviewStore> = Symbol('eos-overview')

/** `forecast` is the loader the Forecasts page uses as well, so both pages share one read of EOS. */
export function createOverviewStore(host: Host, snapshot: ShallowRef<OverviewSnapshot>, now: ShallowRef<number>, logo: string, forecast: ForecastLoader = useForecastOverview(host)): OverviewStore {
  const format = createFormat(host, () => snapshot.value.zone)
  const states = createStateLabels(host)
  return {
    host,
    snapshot,
    now,
    logo,
    format,
    states,
    flow: createFlowNodes(host, format),
    plan: createPlanOverview(host, format, states),
    forecast,
    planRange: ref<PlanRange>(PLAN_RANGES[0]),
  }
}

export function useOverviewStore(): OverviewStore {
  const store = inject(OVERVIEW_STORE)
  if (!store) throw new Error('Overview store is not provided')
  return store
}
