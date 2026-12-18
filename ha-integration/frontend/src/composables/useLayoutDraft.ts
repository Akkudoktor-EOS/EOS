/**
 * Arrangement mode of the start page: an unsaved copy of the layout that the page shows as it
 * will look. The backend validates every preview and save; nothing is stored in the browser.
 */
import { computed, ref, shallowRef, watch, type ComputedRef, type Ref, type ShallowRef } from 'vue'
import type { Host } from '@/types/host'
import type { OverviewItem, OverviewLayoutData, TileValue } from '@/types/overview'
import { isBlock, MAX_ITEMS, tileKey } from '@/utils/overviewTiles'

export interface LayoutDraft {
  readonly items: ShallowRef<readonly OverviewItem[]>
  readonly dirty: ComputedRef<boolean>
  readonly isDefault: ComputedRef<boolean>
  readonly full: ComputedRef<boolean>
  readonly busy: Ref<boolean>
  readonly status: Ref<string>
  /** Values of the shown draft, including tiles that are not saved yet. */
  readonly values: ShallowRef<Readonly<Record<string, TileValue>>>
  readonly previewing: Ref<boolean>
  readonly has: (item: OverviewItem) => boolean
  readonly move: (from: number, to: number) => void
  readonly remove: (index: number) => void
  readonly add: (item: OverviewItem) => void
  readonly reset: () => void
  readonly discard: () => void
  readonly save: () => Promise<boolean>
}

const keys = (items: readonly OverviewItem[]) => items.map(tileKey).join('|')

export function useLayoutDraft(host: Host, saved: () => readonly OverviewItem[], defaults: () => readonly OverviewItem[], active: () => boolean): LayoutDraft {
  const items = shallowRef<readonly OverviewItem[]>([...saved()])
  const busy = ref(false)
  const status = ref('')
  const values = shallowRef<Readonly<Record<string, TileValue>>>({})
  const previewing = ref(false)
  const dirty = computed(() => keys(items.value) !== keys(saved()))

  // Entering the mode, or a save elsewhere without local edits, starts from the stored layout.
  watch([active, () => keys(saved())], ([on]) => {
    if (on && (!dirty.value || busy.value)) items.value = [...saved()]
    if (!on) {
      items.value = [...saved()]
      status.value = ''
    }
  })

  // Real values for the draft, so an added tile shows what it will show after saving.
  let request = 0
  watch([active, () => keys(items.value)], async ([on]) => {
    if (!on || !items.value.some(item => !isBlock(item))) return
    const current = ++request
    previewing.value = true
    try {
      const data = await host.request<OverviewLayoutData>('overview', { preview: items.value })
      if (current === request) values.value = data.values ?? {}
    } catch {
      if (current === request) values.value = {}
    } finally {
      if (current === request) previewing.value = false
    }
  }, { immediate: true })

  const changed = (next: readonly OverviewItem[]) => {
    items.value = next
    status.value = ''
  }

  return {
    items,
    dirty,
    isDefault: computed(() => keys(items.value) === keys(defaults())),
    full: computed(() => items.value.length >= MAX_ITEMS),
    busy,
    status,
    values,
    previewing,
    has: item => items.value.some(entry => tileKey(entry) === tileKey(item)),
    move(from, to) {
      if (from === to || to < 0 || to >= items.value.length) return
      const next = [...items.value]
      const [item] = next.splice(from, 1)
      if (item) next.splice(to, 0, item)
      changed(next)
    },
    remove(index) {
      changed(items.value.filter((_, position) => position !== index))
    },
    add(item) {
      if (items.value.length >= MAX_ITEMS || items.value.some(entry => tileKey(entry) === tileKey(item))) return
      changed([...items.value, item])
    },
    reset() {
      changed([...defaults()])
    },
    discard() {
      changed([...saved()])
    },
    async save() {
      busy.value = true
      try {
        await host.request<OverviewLayoutData>('overview', { layout: items.value })
        status.value = host.t('overview.saved')
        await host.refresh()
        return true
      } catch (error) {
        status.value = error instanceof Error ? error.message : String(error)
        return false
      } finally {
        busy.value = false
      }
    },
  }
}
