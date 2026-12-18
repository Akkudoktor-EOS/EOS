/**
 * State of the characteristic map editor: the devices with a map, the document of the selected device, the
 * draft the person edits and the save. Reading never changes anything; every write is a button the person
 * pressed. A late answer of a request that was replaced meanwhile is ignored.
 */
import { computed, getCurrentScope, onScopeDispose, ref, shallowRef, type ComputedRef, type Ref, type ShallowRef } from 'vue'
import type { Host } from '@/types/host'
import type {
  DeleteRequest, DeviceRef, DeviceRow, DeviceType, DocumentAnswer, Doc, Estimates, EstimateAnswer, OverrideKey, Overview, Problem, ProfileEntry,
  ProfileKind, SaveAnswer, SaveRequest, SingleKey, SingleValues,
} from '@/types/profiles'
import type { Curve, Grid } from '@/utils/profileCurves'
import {
  COP_GRID, copGrid, curveDefs, documentIssues, editGridValues, editLimitGrid, newHeatPumpProfile, singleKey, startGrid, withStandbyPower,
  writeCop, writeCurve, type CurveDef, type DocumentIssues, type GridDef, type GridEdit,
} from '@/utils/profileDocs'

export type Status = 'loading' | 'available' | 'unsupported' | 'unavailable'
export interface Message {
  readonly tone: 'ok' | 'warn' | 'error'
  /** Text key without the `profiles.` prefix. */
  readonly key: string
  readonly values?: Readonly<Record<string, string | number>>
  /** What EOS said with a refusal, plain text; shown below the fixed text. */
  readonly detail?: string
  /** A second sentence after the first one (text key without the `profiles.` prefix). */
  readonly extra?: string
}

/** Wait this long after the last change before the backend is asked for the curve of a known efficiency. */
const ESTIMATE_DELAY_MS = 300
const EPSILON = 1e-9

const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/
const KIND: Readonly<Record<DeviceType, ProfileKind | null>> = { battery: 'battery', electric_vehicle: 'battery', inverter: 'inverter', heat_pump: null }
const sameDevice = (left: DeviceRef | null | undefined, right: DeviceRef | null | undefined) => left?.type === right?.type && left?.id === right?.id
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T
const json = (value: unknown) => JSON.stringify(value ?? null)
/** The same as `json`, but independent of the order of the keys: two curves are equal if they hold the same values. */
const canonical = (value: unknown): string => JSON.stringify(value ?? null, (_key, item: unknown) => (item && typeof item === 'object' && !Array.isArray(item)
  ? Object.fromEntries(Object.entries(item as Record<string, unknown>).sort(([left], [right]) => (left < right ? -1 : left > right ? 1 : 0)))
  : item))
/** A value of 0 for the AC to DC direction switches AC charging off; no curve edit takes it away. */
const isSwitch = (key: SingleKey, value: number | null) => key === 'ac_to_dc_efficiency' && value === 0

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
  /** Known efficiencies the person set and the next save stores. */
  readonly setting: ShallowRef<SingleValues>
  /** What the known efficiencies lead to, as the backend derived it. */
  readonly estimates: ShallowRef<Estimates>
  /** The map document was edited (not only a known efficiency). */
  readonly docDirty: ComputedRef<boolean>
  /** The profiles of the store the selected device can use. */
  readonly known: ComputedRef<readonly ProfileEntry[]>
  readonly entry: ComputedRef<ProfileEntry | null>
  /** Other devices that use the profile of the selected device. */
  readonly sharedWith: ComputedRef<readonly DeviceRef[]>
  /** The edited map is stored under a new name: the profile is a standard one or belongs to other devices. */
  readonly copyNeeded: ComputedRef<boolean>
  /** The profile may be saved in place under its own name, for every device that uses it (a user profile others share, or one that replaces a packaged one). */
  readonly canPlace: ComputedRef<boolean>
  readonly saveMode: Ref<'copy' | 'place'>
  /** The person confirmed that the change affects every device that uses the profile. */
  readonly placeConfirmed: Ref<boolean>
  /** Every device that uses the profile of the selected device, itself included. */
  readonly affected: ComputedRef<readonly DeviceRef[]>
  /** The user file replaces a packaged profile of the same name; it can be deleted. */
  readonly isOverride: ComputedRef<boolean>
  readonly canDelete: ComputedRef<boolean>
  /** The deletion of the user file waits for the confirmation. */
  readonly deleting: Ref<boolean>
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
  /** The effective known efficiency of a key while editing: staged value, else the stored one, null if removed, none or not applicable. */
  valueOf(key: SingleKey): number | null
  /** The person drew this direction's curve: it applies as drawn, so the known efficiency of the device for it goes at the next save. */
  measured(key: SingleKey): boolean
  /** Set a known efficiency (fraction), or null to remove it so the curve of the profile applies again. */
  setValue(key: SingleKey, fraction: number | null): void
  /** The standby power of an inverter profile (W). */
  setStandby(watt: number): void
  /** Look at another profile of the store; saving assigns it to the device. */
  choose(profile: string): Promise<void>
  /** Remove the user file that replaces a packaged profile; asks for the confirmation first. */
  askDelete(): void
  cancelDelete(): void
  deleteOverride(): Promise<void>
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
  // The document the draft started from, to tell which efficiency curves the person drew.
  const baseDoc = shallowRef<Doc | null>(null)
  const heatGrid = shallowRef<Grid | null>(null)
  const clearing = ref<readonly OverrideKey[]>([])
  const setting = shallowRef<SingleValues>({})
  const estimates = shallowRef<Estimates>({})
  const saveMode = ref<'copy' | 'place'>('copy')
  const placeConfirmed = ref(false)
  const deleting = ref(false)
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
  let estimateGeneration = 0
  let timer: ReturnType<typeof setTimeout> | null = null
  if (getCurrentScope()) onScopeDispose(() => { if (timer) clearTimeout(timer) })

  const devices = computed(() => overview.value?.devices ?? [])
  const writable = computed(() => overview.value?.writable === true)
  const row = computed(() => devices.value.find(device => sameDevice(device, selected.value)))
  const type = computed(() => selected.value?.type ?? null)
  const entry = computed(() => answer.value?.entry ?? null)
  const sharedWith = computed(() => (entry.value?.users ?? []).filter(user => !sameDevice(user, selected.value)))
  // The directions whose efficiency curve differs from the profile the device uses (not while another profile of the store is only looked at).
  const drawn = computed<readonly SingleKey[]>(() => {
    const base = baseDoc.value
    const doc = draft.value
    if (!base || !doc || standard.value || !type.value) return []
    return curveDefs(type.value).map(singleKey).filter((key): key is SingleKey => key !== null && canonical(doc[key]) !== canonical(base[key]))
  })
  const docDirty = computed(() => answer.value !== null && (json(draft.value) !== original.doc || json(heatGrid.value) !== original.grid))
  const dirty = computed(() => (answer.value !== null
    && (docDirty.value || clearing.value.length > 0 || Object.keys(setting.value).length > 0)))
  const issues = computed(() => (type.value && draft.value ? documentIssues(type.value, draft.value, heatGrid.value ?? undefined) : null))
  const copyNeeded = computed(() => {
    const current = entry.value
    if (!current || type.value === 'heat_pump') return false
    return current.source !== 'user' || current.packaged || sharedWith.value.length > 0
  })
  const affected = computed(() => entry.value?.users ?? [])
  const isOverride = computed(() => entry.value !== null && entry.value.source === 'user' && entry.value.packaged && type.value !== 'heat_pump')
  const canPlace = computed(() => {
    const current = entry.value
    return !!current && type.value !== 'heat_pump' && current.source === 'user' && (current.packaged || sharedWith.value.length > 0)
  })
  const canDelete = computed(() => writable.value && isOverride.value && !saving.value && !docDirty.value && !standard.value
    && Object.keys(setting.value).length === 0)
  const kind = computed(() => (type.value ? KIND[type.value] : null))
  const known = computed(() => (kind.value ? overview.value?.profiles?.[kind.value] ?? [] : []))
  const taken = computed(() => new Set(known.value.map(profile => profile.name)))
  const nameProblem = computed<string | null>(() => {
    if (type.value === 'heat_pump' || standard.value || !docDirty.value || (saveMode.value === 'place' && canPlace.value)) return null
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
  const placing = computed(() => saveMode.value === 'place' && canPlace.value && docDirty.value && !standard.value)
  const canSave = computed(() => writable.value && dirty.value && !saving.value && !loading.value && issues.value?.count === 0 && nameProblem.value === null
    && (!placing.value || placeConfirmed.value))

  function adopt(result: DocumentAnswer) {
    answer.value = result
    baseDoc.value = result.document ? clone(result.document) : null
    draft.value = result.document ? clone(result.document) : null
    heatGrid.value = result.device.type === 'heat_pump' && result.document ? copGrid(result.document) : null
    original = { doc: json(draft.value), grid: json(heatGrid.value) }
    clearing.value = []
    setting.value = {}
    estimates.value = {}
    saveMode.value = 'copy'
    placeConfirmed.value = false
    deleting.value = false
    standard.value = null
    overwrite.value = false
    name.value = result.entry && result.profile && (result.entry.source !== 'user' || result.entry.packaged || result.entry.users.some(user => !sameDevice(user, result.device)))
      ? suggestName(result.device.id, result.profile, taken.value) : ''
    scheduleEstimate(true)
  }

  /** The known efficiencies in force while editing: staged values over stored ones, removed ones gone. */
  function rawValueOf(key: SingleKey): number | null {
    if (clearing.value.includes(key)) return null
    const staged = setting.value[key]
    if (staged !== undefined) return staged
    const stored = row.value?.overrides?.[key]
    return typeof stored === 'number' ? stored : null
  }

  function measured(key: SingleKey): boolean {
    return drawn.value.includes(key) && !isSwitch(key, rawValueOf(key))
  }

  function valueOf(key: SingleKey): number | null {
    return measured(key) ? null : rawValueOf(key)
  }

  async function fetchEstimates(): Promise<void> {
    const device = selected.value
    const document = draft.value
    const token = ++estimateGeneration
    const values: Partial<Record<SingleKey, number>> = {}
    for (const key of ['charge_efficiency', 'discharge_efficiency', 'dc_to_ac_efficiency', 'ac_to_dc_efficiency'] as const) {
      const value = valueOf(key)
      if (value !== null) values[key] = value
    }
    if (!device || device.type === 'heat_pump' || !document || Object.keys(values).length === 0) {
      estimates.value = {}
      return
    }
    try {
      const result = await host.request<EstimateAnswer>('profiles', {
        op: 'estimate', device_type: device.type, device_id: device.id, document: clone(document), values, cleared: [...clearing.value],
      })
      if (token !== estimateGeneration) return
      estimates.value = result.status === 'available' && result.estimates ? result.estimates : {}
    } catch {
      if (token === estimateGeneration) estimates.value = {}
    }
  }

  /** Ask the backend for the curve a known efficiency leads to; after a pause while the person is still typing. */
  function scheduleEstimate(immediate = false): void {
    if (timer) clearTimeout(timer)
    timer = null
    if (immediate) void fetchEstimates()
    else timer = setTimeout(() => { timer = null; void fetchEstimates() }, ESTIMATE_DELAY_MS)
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
    scheduleEstimate()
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
  async function finish(result: SaveAnswer | null, device: DeviceRef, label = '', done = 'saved') {
    if (!result) {
      message.value = { tone: 'error', key: 'reason_eos_unreachable' }
      return
    }
    const names = { profile: result.profile ?? label }
    const detail = typeof result.detail === 'string' && result.detail ? { detail: result.detail } : {}
    if (result.status === 'rejected' || result.status === 'failed') {
      // The inputs stay as the person typed them; only EOS' own message is added.
      message.value = { tone: 'error', key: `reason_${result.reason ?? 'failed'}`, ...detail }
      problems.value = result.problems ?? []
      // A change somebody else made meanwhile: show the current state again.
      if (result.reason === 'profile_changed' || result.reason === 'device_changed' || result.reason === 'device_missing') await reload()
      return
    }
    problems.value = []
    // A known efficiency that went because the curve of its direction was drawn: say so in one more sentence.
    const extra = result.removed?.length ? { extra: 'saved_values_removed' } : {}
    message.value = result.status === 'saved'
      ? { tone: 'ok', key: result.created ? 'saved_copy' : done, values: names, ...extra }
      : { tone: 'warn', key: result.status === 'partial' ? 'saved_partial' : 'saved_unpersisted', values: names, ...detail, ...extra }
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
    const values = Object.keys(setting.value).length ? { set: setting.value } : {}
    let body: SaveRequest
    if (standard.value) body = { ...request, profile: standard.value, clear: clearing.value, ...values }
    // Only a known efficiency changed: the profile stays as it is, the adjustment of this device is written.
    else if (!docDirty.value && current.profile) body = { ...request, profile: current.profile, clear: clearing.value, ...values }
    else if (placing.value && current.profile) body = { ...request, document: draft.value, clear: clearing.value, ...values, name: current.profile, overwrite: true }
    else body = { ...request, document: draft.value, clear: clearing.value, ...values, ...(target ? { name: target } : {}), ...(overwrite.value ? { overwrite: true } : {}) }
    await finish(await send(body), device)
  }

  async function deleteOverride(): Promise<void> {
    const device = selected.value
    const current = answer.value
    if (!canDelete.value || !device || !current?.profile) return
    saving.value = true
    let result: SaveAnswer | null
    try {
      const body: DeleteRequest = { device_type: device.type, device_id: device.id, profile: current.profile, confirm: true, clear: [...clearing.value] }
      result = await host.request<SaveAnswer>('profiles', { op: 'delete', ...clone(body) })
    } catch {
      result = null
    } finally {
      saving.value = false
    }
    deleting.value = false
    await finish(result, device, current.profile, 'deleted')
  }

  return {
    status, overview, devices, writable, selected, row, answer, loading, failed, draft, heatGrid, dirty, docDirty, issues, clearing, setting, estimates,
    known, entry, sharedWith, copyNeeded, canPlace, saveMode, placeConfirmed, affected, isOverride, canDelete, deleting,
    name, overwrite, nameProblem, standard, canSave, saving, message, problems, switching,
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
      if (!draft.value) return
      edited(writeCurve(draft.value, def, curve))
      // A value typed for a direction that is now drawn would scale the points a second time: it is not kept.
      const stale = Object.keys(setting.value).filter(key => measured(key as SingleKey))
      if (stale.length) setting.value = Object.fromEntries(Object.entries(setting.value).filter(([key]) => !stale.includes(key))) as SingleValues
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
      if (clear && key in setting.value) {
        const { [key as SingleKey]: _removed, ...rest } = setting.value
        setting.value = rest
      }
      message.value = null
      scheduleEstimate()
    },
    valueOf,
    measured,
    setValue(key, fraction) {
      // The curve of this direction was drawn: a known efficiency would scale it a second time (or replace it).
      if (fraction !== null && measured(key) && !isSwitch(key, fraction)) return
      const stored = row.value?.overrides?.[key]
      const { [key]: _old, ...rest } = setting.value
      if (fraction === null) {
        // A value that was never stored just disappears; a stored one is removed with the next save.
        if (typeof stored === 'number') clearing.value = [...new Set([...clearing.value, key])]
        setting.value = rest
      } else {
        clearing.value = clearing.value.filter(item => item !== key)
        setting.value = typeof stored === 'number' && Math.abs(stored - fraction) < EPSILON ? rest : { ...rest, [key]: fraction }
      }
      message.value = null
      problems.value = []
      scheduleEstimate()
    },
    setStandby(watt) {
      if (draft.value) edited(withStandbyPower(draft.value, watt))
    },
    async choose(profile) {
      const device = selected.value
      const current = answer.value
      if (!device || !current || device.type === 'heat_pump' || saving.value) return
      if (profile === current.profile) {
        draft.value = clone(current.document ?? {})
        standard.value = null
        message.value = null
        problems.value = []
        scheduleEstimate()
        return
      }
      const token = ++generation
      loading.value = true
      try {
        const result = await host.request<DocumentAnswer>('profiles', { op: 'document', device_type: device.type, device_id: device.id, profile })
        if (token !== generation) return
        if (result.status === 'available' && result.document) {
          edited(clone(result.document))
          standard.value = profile
        } else {
          message.value = { tone: 'error', key: `reason_${result.reason ?? 'profile_unknown'}` }
        }
      } catch {
        if (token === generation) message.value = { tone: 'error', key: 'reason_eos_unreachable' }
      } finally {
        if (token === generation) loading.value = false
      }
    },
    askDelete() {
      if (canDelete.value) deleting.value = true
    },
    cancelDelete() {
      deleting.value = false
    },
    deleteOverride,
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
