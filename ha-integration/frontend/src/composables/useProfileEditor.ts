/**
 * State of the characteristic map editor: the devices with a map, the document of the selected device, the
 * draft the person edits and the save. Reading never changes anything; every write is a button the person
 * pressed. A late answer of a request that was replaced meanwhile is ignored.
 */
import { computed, ref, shallowRef, type ComputedRef, type Ref, type ShallowRef } from 'vue'
import type { Host } from '@/types/host'
import type {
  DeviceRef, DeviceRow, DeviceType, DocumentAnswer, Doc, OverrideKey, Overview, Problem, ProfileEntry, ProfileKind, SaveAnswer, SaveRequest,
} from '@/types/profiles'
import type { Curve, Grid } from '@/utils/profileCurves'
import {
  COP_GRID, copGrid, documentIssues, editGridValues, editLimitGrid, newHeatPumpProfile, startGrid, writeCop, writeCurve,
  type CurveDef, type DocumentIssues, type GridDef, type GridEdit,
} from '@/utils/profileDocs'

export type Status = 'loading' | 'available' | 'unsupported' | 'unavailable'
export interface Message {
  readonly tone: 'ok' | 'warn' | 'error'
  /** Text key without the `profiles.` prefix. */
  readonly key: string
  readonly values?: Readonly<Record<string, string | number>>
}

const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/
const KIND: Readonly<Record<DeviceType, ProfileKind | null>> = { battery: 'battery', electric_vehicle: 'battery', inverter: 'inverter', heat_pump: null }
const sameDevice = (left: DeviceRef | null | undefined, right: DeviceRef | null | undefined) => left?.type === right?.type && left?.id === right?.id
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T
const json = (value: unknown) => JSON.stringify(value ?? null)

/** A name for the copy a device gets: its own id and the profile it was copied from. */
export function suggestName(device: string, profile: string, taken: ReadonlySet<string>): string {
  const base = `${device}-${profile}`.replace(/[^A-Za-z0-9._-]/g, '-').replace(/^[^A-Za-z0-9]+/, '').slice(0, 90) || 'profile'
  let name = base
  for (let number = 2; taken.has(name); number++) name = `${base}-${number}`
  return name
}

export interface ProfileEditor {
  readonly status: Ref<Status>
  readonly overview: ShallowRef<Overview | null>
  readonly devices: ComputedRef<readonly DeviceRow[]>
  readonly writable: ComputedRef<boolean>
  readonly selected: ShallowRef<DeviceRef | null>
  readonly row: ComputedRef<DeviceRow | undefined>
  readonly answer: ShallowRef<DocumentAnswer | null>
  readonly loading: Ref<boolean>
  readonly failed: Ref<boolean>
  readonly draft: ShallowRef<Doc | null>
  readonly heatGrid: ShallowRef<Grid | null>
  readonly dirty: ComputedRef<boolean>
  readonly issues: ComputedRef<DocumentIssues | null>
  /** Constant values the person removes with the next save. */
  readonly clearing: Ref<readonly OverrideKey[]>
  readonly entry: ComputedRef<ProfileEntry | null>
  /** Other devices that use the profile of the selected device. */
  readonly sharedWith: ComputedRef<readonly DeviceRef[]>
  /** The edited map is stored under a new name: the profile is a standard one or belongs to other devices. */
  readonly copyNeeded: ComputedRef<boolean>
  readonly name: Ref<string>
  readonly overwrite: Ref<boolean>
  readonly nameProblem: ComputedRef<string | null>
  /** The profile the draft equals after "restore standard": saving assigns it instead of writing a document. */
  readonly standard: Ref<string | null>
  readonly canSave: ComputedRef<boolean>
  readonly saving: Ref<boolean>
  readonly message: Ref<Message | null>
  readonly problems: Ref<readonly Problem[]>
  /** A device switch waits for the answer to "discard the changes?". */
  readonly switching: Ref<DeviceRef | null>
  load(): Promise<void>
  select(device: DeviceRef): Promise<void>
  confirmSwitch(): Promise<void>
  cancelSwitch(): void
  setCurve(def: CurveDef, curve: Curve): void
  editGrid(def: GridDef, edit: GridEdit): number | null
  clearOverride(key: OverrideKey, clear: boolean): void
  restoreStandard(): void
  discard(): void
  save(): Promise<void>
  /** A heat pump on a catalog preset starts an own map; the values of the preset are not available. */
  startCustom(input: { heatPumpType: string; thermalMaxW: number }): void
  usePreset(preset: string): Promise<void>
}

export function useProfileEditor(host: Host): ProfileEditor {
  const status = ref<Status>('loading')
  const overview = shallowRef<Overview | null>(null)
  const selected = shallowRef<DeviceRef | null>(null)
  const answer = shallowRef<DocumentAnswer | null>(null)
  const loading = ref(false)
  const failed = ref(false)
  const draft = shallowRef<Doc | null>(null)
  const heatGrid = shallowRef<Grid | null>(null)
  const clearing = ref<readonly OverrideKey[]>([])
  const name = ref('')
  const overwrite = ref(false)
  const standard = ref<string | null>(null)
  const saving = ref(false)
  const message = ref<Message | null>(null)
  const problems = ref<readonly Problem[]>([])
  const switching = ref<DeviceRef | null>(null)
  // The loaded state, to tell edits from the original.
  let original = { doc: 'null', grid: 'null' }
  let generation = 0

  const devices = computed(() => overview.value?.devices ?? [])
  const writable = computed(() => overview.value?.writable === true)
  const row = computed(() => devices.value.find(device => sameDevice(device, selected.value)))
  const type = computed(() => selected.value?.type ?? null)
  const entry = computed(() => answer.value?.entry ?? null)
  const sharedWith = computed(() => (entry.value?.users ?? []).filter(user => !sameDevice(user, selected.value)))
  const dirty = computed(() => (answer.value !== null
    && (json(draft.value) !== original.doc || json(heatGrid.value) !== original.grid || clearing.value.length > 0)))
  const issues = computed(() => (type.value && draft.value ? documentIssues(type.value, draft.value, heatGrid.value ?? undefined) : null))
  const copyNeeded = computed(() => {
    const current = entry.value
    if (!current || type.value === 'heat_pump') return false
    return current.source !== 'user' || current.packaged || sharedWith.value.length > 0
  })
  const kind = computed(() => (type.value ? KIND[type.value] : null))
  const known = computed(() => (kind.value ? overview.value?.profiles?.[kind.value] ?? [] : []))
  const taken = computed(() => new Set(known.value.map(profile => profile.name)))
  const nameProblem = computed<string | null>(() => {
    if (type.value === 'heat_pump' || standard.value || !dirty.value) return null
    const text = name.value.trim()
    if (!text) return copyNeeded.value ? 'name_missing' : null
    if (!NAME.test(text) || text === 'schema') return 'name_invalid'
    const existing = known.value.find(profile => profile.name === text)
    if (existing && text !== answer.value?.profile) {
      if (existing.source === 'package' || existing.packaged) return 'name_packaged'
      if (!overwrite.value) return 'name_exists'
    }
    return null
  })
  const canSave = computed(() => writable.value && dirty.value && !saving.value && !loading.value && issues.value?.count === 0 && nameProblem.value === null)

  function adopt(result: DocumentAnswer) {
    answer.value = result
    draft.value = result.document ? clone(result.document) : null
    heatGrid.value = result.device.type === 'heat_pump' && result.document ? copGrid(result.document) : null
    original = { doc: json(draft.value), grid: json(heatGrid.value) }
    clearing.value = []
    standard.value = null
    overwrite.value = false
    name.value = result.entry && result.profile && (result.entry.source !== 'user' || result.entry.packaged || result.entry.users.some(user => !sameDevice(user, result.device)))
      ? suggestName(result.device.id, result.profile, taken.value) : ''
  }

  async function fetchOverview(): Promise<void> {
    try {
      const result = await host.request<Overview>('profiles', { op: 'overview' })
      overview.value = result
      status.value = result.status === 'available' || result.status === 'unsupported' ? result.status : 'unavailable'
    } catch {
      if (!overview.value) status.value = 'unavailable'
    }
  }

  async function fetchDocument(device: DeviceRef): Promise<void> {
    const token = ++generation
    loading.value = true
    failed.value = false
    try {
      const result = await host.request<DocumentAnswer>('profiles', { op: 'document', device_type: device.type, device_id: device.id })
      if (token !== generation) return
      if (result.status === 'available') {
        adopt(result)
      } else {
        answer.value = null
        draft.value = null
        failed.value = true
        message.value = { tone: 'error', key: result.status === 'rejected' ? `reason_${result.reason ?? 'failed'}` : 'reason_eos_unreachable' }
      }
    } catch {
      if (token !== generation) return
      answer.value = null
      draft.value = null
      failed.value = true
    } finally {
      if (token === generation) loading.value = false
    }
  }

  async function load(): Promise<void> {
    await fetchOverview()
    const first = devices.value.find(device => sameDevice(device, selected.value)) ?? devices.value[0]
    if (first && status.value === 'available') {
      selected.value = { type: first.type, id: first.id }
      await fetchDocument(selected.value)
    }
  }

  async function open(device: DeviceRef) {
    selected.value = { type: device.type, id: device.id }
    switching.value = null
    message.value = null
    problems.value = []
    await fetchDocument(selected.value)
  }

  function edited(next: Doc) {
    draft.value = next
    standard.value = null
    message.value = null
    problems.value = []
  }

  async function reload() {
    await fetchOverview()
    if (selected.value) await fetchDocument(selected.value)
  }

  async function send(request: SaveRequest): Promise<SaveAnswer | null> {
    saving.value = true
    try {
      return await host.request<SaveAnswer>('profiles', { op: 'save', ...clone(request) })
    } catch {
      return null
    } finally {
      saving.value = false
    }
  }

  /** What the person is told; the profile changes are reloaded in every case that wrote something. */
  async function finish(result: SaveAnswer | null, device: DeviceRef, label = '') {
    if (!result) {
      message.value = { tone: 'error', key: 'reason_eos_unreachable' }
      return
    }
    const names = { profile: result.profile ?? label }
    if (result.status === 'rejected' || result.status === 'failed') {
      message.value = { tone: 'error', key: `reason_${result.reason ?? 'failed'}` }
      problems.value = result.problems ?? []
      // A change somebody else made meanwhile: show the current state again.
      if (result.reason === 'profile_changed' || result.reason === 'device_changed' || result.reason === 'device_missing') await reload()
      return
    }
    problems.value = []
    message.value = result.status === 'saved'
      ? { tone: 'ok', key: result.created ? 'saved_copy' : 'saved', values: names }
      : { tone: 'warn', key: result.status === 'partial' ? 'saved_partial' : 'saved_unpersisted', values: names }
    selected.value = device
    await reload()
    void host.refresh()
  }

  async function save(): Promise<void> {
    const current = answer.value
    const device = selected.value
    if (!canSave.value || !current || !device || !draft.value) return
    const base = { profile: current.profile, revision: current.revision }
    const request: SaveRequest = { device_type: device.type, device_id: device.id, base }
    if (device.type === 'heat_pump') {
      const document = heatGrid.value ? writeCop(draft.value, heatGrid.value) : draft.value
      const profileId = typeof draft.value['profile_id'] === 'string' ? draft.value['profile_id'] : ''
      await finish(await send({ ...request, document }), device, profileId)
      return
    }
    const target = name.value.trim()
    const body: SaveRequest = standard.value
      ? { ...request, profile: standard.value, clear: clearing.value }
      : { ...request, document: draft.value, clear: clearing.value, ...(target ? { name: target } : {}), ...(overwrite.value ? { overwrite: true } : {}) }
    await finish(await send(body), device)
  }

  return {
    status, overview, devices, writable, selected, row, answer, loading, failed, draft, heatGrid, dirty, issues, clearing, entry, sharedWith,
    copyNeeded, name, overwrite, nameProblem, standard, canSave, saving, message, problems, switching,
    load,
    async select(device) {
      if (sameDevice(device, selected.value)) return
      if (dirty.value) {
        switching.value = device
        return
      }
      await open(device)
    },
    async confirmSwitch() {
      if (switching.value) await open(switching.value)
    },
    cancelSwitch() {
      switching.value = null
    },
    setCurve(def, curve) {
      if (draft.value) edited(writeCurve(draft.value, def, curve))
    },
    editGrid(def, edit) {
      const current = draft.value
      if (!current) return null
      if (def.key === 'cop') {
        const grid = heatGrid.value
        if (!grid) return null
        const result = editGridValues(grid, edit, COP_GRID.rules)
        heatGrid.value = result.grid
        edited(current)
        return result.index
      }
      edited(editLimitGrid(current, def, edit))
      return null
    },
    clearOverride(key, clear) {
      clearing.value = clear ? [...new Set([...clearing.value, key])] : clearing.value.filter(item => item !== key)
      message.value = null
    },
    restoreStandard() {
      const reference = answer.value?.reference
      if (!reference) return
      edited(clone(reference.document))
      // With the standard under the same name as the profile, nothing but the original document is restored.
      standard.value = reference.name
    },
    discard() {
      const current = answer.value
      if (!current) return
      adopt(current)
      message.value = null
      problems.value = []
    },
    save,
    startCustom({ heatPumpType, thermalMaxW }) {
      const device = selected.value
      if (!device || device.type !== 'heat_pump') return
      // Two outdoor and two delivery temperatures to start from; the person adds and changes them.
      const grid = startGrid([-7, 7], [35, 45])
      draft.value = newHeatPumpProfile({ profileId: `${device.id}-custom`, heatPumpType, thermalMaxW, outdoor: 7, delivery: 35, grid })
      heatGrid.value = grid
      message.value = null
    },
    async usePreset(preset) {
      const current = answer.value
      const device = selected.value
      if (!current || !device || device.type !== 'heat_pump' || !writable.value || saving.value) return
      await finish(await send({ device_type: device.type, device_id: device.id, base: { profile: null, revision: current.revision }, preset }), device, preset)
    },
  }
}
