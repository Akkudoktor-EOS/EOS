<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import EnergyFlow from '@/components/overview/EnergyFlow.vue'
import PlanPanel from '@/components/overview/PlanPanel.vue'
import TilePicker from '@/components/overview/TilePicker.vue'
import { useLayoutDraft } from '@/composables/useLayoutDraft'
import { useOverviewStore } from '@/stores/overview'
import type { OverviewItem, OverviewLayoutData, TileValue } from '@/types/overview'
import type { Card } from '@/utils/devicePage'
import { createOverviewTiles, DEFAULT_LAYOUT, isBlock, needsReports, tileHidden, tileKey } from '@/utils/overviewTiles'

/**
 * Start page in the stored order: tiles of one fixed size fill the key-figure grid, energy flow
 * and EOS plan keep their full width. In arrangement mode (#overview/edit) the same page is edited
 * in place: elements move with their buttons or by dragging, and new tiles show real values.
 */
const props = withDefaults(defineProps<{ edit?: boolean }>(), { edit: false })
const { host, snapshot, format, plan } = useOverviewStore()
const { t } = host
const tiles = createOverviewTiles(host, format, plan)
// Month and year values are reloaded at most every five minutes; the backend caches its reports.
const RELOAD_MS = 300_000
// After a failed request (e.g. while the browser was away and HA had closed its connection), the
// next snapshot that arrives at least this long after the failure loads the values again.
const RETRY_MS = 15_000

const saved = computed<readonly OverviewItem[]>(() => snapshot.value.overview?.layout ?? DEFAULT_LAYOUT)
const consumers = computed(() => snapshot.value.overview?.consumers ?? [{ key: 'total' }, { key: 'house' }])
const draft = useLayoutDraft(host, () => saved.value, () => snapshot.value.overview?.default ?? DEFAULT_LAYOUT, () => props.edit)
const layout = computed(() => (props.edit ? draft.items.value : saved.value))

const savedKey = computed(() => saved.value.map(tileKey).join('|'))
const needsRequest = computed(() => saved.value.some(needsReports))
const fetched = shallowRef<Readonly<Record<string, TileValue>>>({})
const loading = shallowRef(false)
let timer: ReturnType<typeof setInterval> | undefined
let failedAt: number | null = null

async function load() {
  if (!needsRequest.value || loading.value) return
  loading.value = true
  try {
    const data = await host.request<OverviewLayoutData>('overview', {})
    fetched.value = data.values ?? {}
    failedAt = null
  } catch {
    // The tiles show that no values are available; control and the other tiles are unaffected.
    fetched.value = {}
    failedAt = Date.now()
  } finally {
    loading.value = false
  }
}

watch(savedKey, () => {
  if (timer) clearInterval(timer)
  timer = needsRequest.value ? setInterval(() => void load(), RELOAD_MS) : undefined
  void load()
}, { immediate: true })
// A new snapshot shows that the backend answers again; without it the retry would wait for the
// five-minute reload. While the connection stays down no snapshot arrives, so nothing is retried.
watch(snapshot, () => {
  if (failedAt !== null && Date.now() - failedAt >= RETRY_MS) void load()
})
onBeforeUnmount(() => { if (timer) clearInterval(timer) })

/** Today's values come with every snapshot and are fresher than the last request. */
const values = computed(() => {
  const current = { ...fetched.value, ...(snapshot.value.overview?.values ?? {}) }
  return props.edit ? { ...current, ...draft.values.value } : current
})
const waiting = computed(() => (props.edit ? draft.previewing.value : loading.value))

interface Entry { readonly item: OverviewItem; readonly index: number; readonly key: string; readonly label: string }
interface TileEntry extends Entry { readonly card: Card }
type Group = { readonly kind: 'tiles'; readonly key: string; readonly entries: readonly TileEntry[] } | { readonly kind: 'blocks'; readonly key: string; readonly entries: readonly Entry[] }
const groups = computed<readonly Group[]>(() => {
  const result: Group[] = []
  layout.value.forEach((item, index) => {
    const key = tileKey(item)
    const entry = { item, index, key, label: tiles.title(item, consumers.value, values.value[key]?.name) }
    const last = result.at(-1)
    if (isBlock(item)) {
      if (last?.kind === 'blocks') result[result.length - 1] = { ...last, entries: [...last.entries, entry] }
      else result.push({ kind: 'blocks', key: `blocks-${result.length}`, entries: [entry] })
      return
    }
    if (!props.edit && tileHidden(item, snapshot.value)) return
    const card = tiles.card(item, snapshot.value, values.value, waiting.value && !(entry.key in values.value))
    if (last?.kind === 'tiles') result[result.length - 1] = { ...last, entries: [...last.entries, { ...entry, card }] }
    else result.push({ kind: 'tiles', key: `tiles-${result.length}`, entries: [{ ...entry, card }] })
  })
  return result
})
const firstTiles = computed(() => groups.value.find(group => group.kind === 'tiles')?.key)
const lastGroup = computed(() => groups.value.at(-1))

// Arrangement mode: picker for new elements, dragging and leaving the mode.
const picking = ref(false)
const dragFrom = ref<number | null>(null)
const root = ref<HTMLElement | null>(null)

function leave() {
  picking.value = false
  location.hash = '#overview'
}
async function save() {
  if (await draft.save()) leave()
}
function cancel() {
  draft.discard()
  leave()
}
/** The element of an item in arrangement mode (keys may contain any character of a vehicle id). */
const element = (key: string) => [...(root.value?.querySelectorAll<HTMLElement>('[data-item]') ?? [])].find(item => item.dataset['item'] === key)
async function add(item: OverviewItem) {
  draft.add(item)
  picking.value = false
  await nextTick()
  element(tileKey(item))?.scrollIntoView?.({ block: 'nearest' })
}
async function move(from: number, to: number) {
  draft.move(from, to)
  await nextTick()
  // Keep the keyboard on the moved element's button.
  const moved = draft.items.value[to]
  if (moved) element(tileKey(moved))?.querySelector<HTMLButtonElement>(`[data-layout-action="${to < from ? 'up' : 'down'}"]:not(:disabled)`)?.focus()
}
function dragStart(event: DragEvent, index: number) {
  dragFrom.value = index
  event.dataTransfer?.setData('text/plain', String(index))
  if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move'
}
function drop(index: number) {
  if (dragFrom.value !== null) draft.move(dragFrom.value, index)
  dragFrom.value = null
}
const editStatus = computed(() => draft.status.value || (draft.dirty.value ? t('overview.unsaved') : t('overview.edit_hint')))
</script>

<template>
  <div ref="root" class="overview-page" :class="{ 'overview-editing': edit }">
    <div class="page-top">
      <div><p class="eyebrow">{{ t('section.overview') }}</p><h1>{{ edit ? t('overview.layout_title') : t('nav.overview') }}</h1></div>
      <a v-if="!edit" class="icon-button" href="#overview/edit" data-layout-action="edit" :aria-label="t('overview.arrange')" :title="t('overview.arrange')">
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M4 20h4L19 9l-4-4L4 16v4M13.5 6.5l4 4" /></svg>
      </a>
    </div>
    <p v-if="edit" class="footnote">{{ t('overview.layout_info') }}</p>
    <template v-for="group in groups" :key="group.key">
      <div v-if="group.kind === 'tiles'" :id="group.key === firstTiles ? 'overview-kpis' : undefined" class="kpis overview-kpis">
        <div
          v-for="entry in group.entries"
          :key="entry.key"
          :data-item="edit ? entry.key : undefined"
          :class="{ 'edit-item': edit, dragging: dragFrom === entry.index }"
          :draggable="edit ? 'true' : undefined"
          @dragstart="edit && dragStart($event, entry.index)"
          @dragover="edit && $event.preventDefault()"
          @drop.prevent="edit && drop(entry.index)"
          @dragend="dragFrom = null"
        >
          <small>{{ entry.card.title }}</small><strong>{{ entry.card.value }}</strong><small>{{ entry.card.context }}</small>
          <span v-if="edit" class="edit-tools">
            <button type="button" class="btn ghost" data-layout-action="up" :aria-label="`${t('overview.move_earlier')}: ${entry.label}`" :title="t('overview.move_earlier')" :disabled="draft.busy.value || entry.index === 0" @click="move(entry.index, entry.index - 1)">←</button>
            <button type="button" class="btn ghost" data-layout-action="down" :aria-label="`${t('overview.move_later')}: ${entry.label}`" :title="t('overview.move_later')" :disabled="draft.busy.value || entry.index === layout.length - 1" @click="move(entry.index, entry.index + 1)">→</button>
            <button type="button" class="btn ghost" data-layout-action="remove" :aria-label="`${t('overview.remove')}: ${entry.label}`" :title="t('overview.remove')" :disabled="draft.busy.value" @click="draft.remove(entry.index)">✕</button>
          </span>
        </div>
        <button v-if="edit && group.key === lastGroup?.key" type="button" class="edit-add" data-layout-action="open-picker" :disabled="draft.full.value" @click="picking = true">+ {{ t('overview.add') }}</button>
      </div>
      <div v-else class="overview-grid">
        <template v-for="entry in group.entries" :key="entry.key">
          <div
            v-if="edit"
            class="edit-block"
            :class="{ dragging: dragFrom === entry.index }"
            :data-item="entry.key"
            draggable="true"
            @dragstart="dragStart($event, entry.index)"
            @dragover.prevent
            @drop.prevent="drop(entry.index)"
            @dragend="dragFrom = null"
          >
            <div class="edit-block-head">
              <b>{{ entry.label }}</b> <small class="tag">{{ t('overview.block_tag') }}</small>
              <span class="edit-tools">
                <button type="button" class="btn ghost" data-layout-action="up" :aria-label="`${t('overview.move_up')}: ${entry.label}`" :title="t('overview.move_up')" :disabled="draft.busy.value || entry.index === 0" @click="move(entry.index, entry.index - 1)">↑</button>
                <button type="button" class="btn ghost" data-layout-action="down" :aria-label="`${t('overview.move_down')}: ${entry.label}`" :title="t('overview.move_down')" :disabled="draft.busy.value || entry.index === layout.length - 1" @click="move(entry.index, entry.index + 1)">↓</button>
                <button type="button" class="btn ghost" data-layout-action="remove" :aria-label="`${t('overview.remove')}: ${entry.label}`" :title="t('overview.remove')" :disabled="draft.busy.value" @click="draft.remove(entry.index)">✕</button>
              </span>
            </div>
            <div class="edit-block-body" inert>
              <EnergyFlow v-if="entry.item.id === 'flow'" />
              <PlanPanel v-else />
            </div>
          </div>
          <template v-else>
            <EnergyFlow v-if="entry.item.id === 'flow'" />
            <PlanPanel v-else />
          </template>
        </template>
      </div>
    </template>
    <div v-if="edit && lastGroup?.kind !== 'tiles'" class="kpis overview-kpis">
      <button type="button" class="edit-add" data-layout-action="open-picker" :disabled="draft.full.value" @click="picking = true">+ {{ t('overview.add') }}</button>
    </div>
    <p v-if="edit && !layout.length" class="footnote">{{ t('overview.empty') }}</p>
    <TilePicker v-if="edit && picking" :host="host" :tiles="tiles" :consumers="consumers" :has="draft.has" :full="draft.full.value" @add="add" @cancel="picking = false" />
    <div v-if="edit" id="overview-editbar" class="savebar">
      <div>
        <span id="overview-layout-status" role="status">{{ editStatus }}</span>
        <span class="savebar-actions">
          <button type="button" class="btn ghost" data-layout-action="reset" :disabled="draft.busy.value || draft.isDefault.value" @click="draft.reset()">{{ t('overview.reset') }}</button>
          <button type="button" class="btn ghost" data-layout-action="cancel" :disabled="draft.busy.value" @click="cancel()">{{ t('overview.cancel') }}</button>
          <button type="button" class="btn primary" data-layout-action="save" :disabled="draft.busy.value || !draft.dirty.value" @click="save()">{{ t('overview.save') }}</button>
        </span>
      </div>
    </div>
  </div>
</template>
