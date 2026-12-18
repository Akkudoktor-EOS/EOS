<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, watch } from 'vue'
import DayTable from '@/components/forecasts/DayTable.vue'
import ForecastCard from '@/components/forecasts/ForecastCard.vue'
import ForecastChart from '@/components/forecasts/ForecastChart.vue'
import PriceHeatmap from '@/components/forecasts/PriceHeatmap.vue'
import ValueCard from '@/components/forecasts/ValueCard.vue'
import { useHost, useSnapshot } from '@/composables/useHost'
import { BACK_CHOICES, useForecastsStore } from '@/stores/forecasts'
import { cardsOf } from '@/utils/forecastCards'
import { buildTab, tabsOf, windowOf, type TabEntry, type TabKey } from '@/utils/forecastTabs'
import { valueCard, valueKpi } from '@/utils/planValue'

/**
 * Forecasts, measurements and plans side by side: what EOS expects for PV, load, price, weather,
 * battery and heating, and how far the earlier forecasts were off. EOS prepares every value; this
 * page only arranges and draws them.
 */
const host = useHost()
const snapshot = useSnapshot()
const { loader, tab, back, format, labels } = useForecastsStore()

// Each visit loads the overview; panel refreshes reload it once it is stale, and leaving the
// page discards answers of running requests.
onMounted(() => void loader.load())
watch(snapshot, () => loader.refreshIfStale())
onBeforeUnmount(() => loader.cancel())

const status = loader.status
const overview = computed(() => loader.data.value?.overview ?? null)
const tabs = computed<TabEntry[]>(() => (overview.value ? tabsOf(overview.value) : []))
const active = computed<TabKey>(() => (tabs.value.some(entry => entry.key === tab.value) ? tab.value : 'overview'))
// What the backend decided about the price for the window of past days that is shown.
const facts = computed(() => loader.data.value?.price_facts?.[String(back.value)] ?? null)
const model = computed(() => (overview.value ? buildTab(active.value, labels, overview.value, back.value, facts.value) : null))
// The overview shows a card per section: price, PV, consumption, battery, weather and heating.
const cards = computed(() => (overview.value && active.value === 'overview' ? cardsOf(labels, overview.value, back.value, facts.value) : []))
const range = computed(() => (overview.value ? windowOf(overview.value, back.value) : null))
// What the battery left at the plan end saves against an empty one: a card and a figure on the overview and the
// battery tab, only with a battery and a value curve of EOS.
const plan = computed(() => loader.data.value?.plan_value ?? null)
const worth = computed(() => (overview.value && (active.value === 'overview' || active.value === 'battery') ? valueCard(labels, plan.value) : null))
const kpis = computed(() => {
  const figure = worth.value ? valueKpi(labels, plan.value) : null
  return [...(model.value?.kpis ?? []), ...(figure ? [figure] : [])]
})
// On the overview the card follows the battery card; without one it comes last.
const split = computed(() => {
  let index = cards.value.length
  cards.value.forEach((card, position) => { if (card.id.startsWith('battery')) index = position + 1 })
  return index
})
// The panel replaces its snapshot on every refresh, which moves the "now" line along.
const now = computed(() => {
  void snapshot.value
  return host.now()
})
const updated = computed(() => {
  const fetched = loader.data.value?.fetched_at
  return fetched ? host.t('forecasts.updated', { time: format.clock(fetched) }) : ''
})

const select = (key: TabKey) => { tab.value = key }
const choose = (days: number) => { back.value = days }
</script>

<template>
  <div class="pv-head">
    <p class="eyebrow">{{ host.t('forecasts.eyebrow') }}</p>
    <h1>{{ host.t('forecasts.title') }}</h1>
    <p class="dim">{{ host.t('forecasts.lead') }}<template v-if="updated"> · {{ updated }}</template></p>
  </div>
  <p v-if="status !== 'available'" class="footnote" role="status">{{ host.t(`forecasts.status_${status}`) }}</p>
  <template v-if="overview && model && range">
    <div class="fc-toolbar">
      <div class="fc-choice" role="group" :aria-label="host.t('forecasts.tabs')">
        <button v-for="entry in tabs" :key="entry.key" type="button" :data-tab="entry.key" :class="{ 'is-empty': entry.empty }" :aria-pressed="entry.key === active" @click="select(entry.key)">{{ host.t(`forecasts.tab_${entry.key}`) }}</button>
      </div>
      <div class="fc-choice" role="group" :aria-label="host.t('forecasts.range')">
        <button v-for="days in BACK_CHOICES" :key="days" type="button" :aria-pressed="days === back" @click="choose(days)">{{ host.t(`forecasts.range_${days}`) }}</button>
      </div>
    </div>
    <p v-for="(hint, index) in model.hints" :key="index" class="footnote fc-hint" data-hint>{{ hint }}</p>
    <div v-if="kpis.length" class="kpis">
      <div v-for="item in kpis" :key="item.id">
        <small>{{ item.label }}</small><strong>{{ item.value }}</strong><small>{{ item.note }}</small>
      </div>
    </div>
    <div v-if="cards.length" class="fc-cards">
      <ForecastCard v-for="card in cards.slice(0, split)" :key="card.id" :card="card" :start="range.start" :end="range.end" :now="now" />
      <ValueCard v-if="worth && active === 'overview'" :spec="worth" />
      <ForecastCard v-for="card in cards.slice(split)" :key="card.id" :card="card" :start="range.start" :end="range.end" :now="now" />
    </div>
    <div v-if="worth && active === 'battery'" class="fc-cards"><ValueCard :spec="worth" /></div>
    <section v-for="chart in model.charts" :key="chart.id" class="plan-panel">
      <ForecastChart :spec="chart" :start="range.start" :end="range.end" :now="now" />
    </section>
    <PriceHeatmap v-if="model.heat" :heat="model.heat" />
    <DayTable v-for="table in model.tables" :key="table.id" :table="table" />
    <p v-if="!kpis.length && !cards.length && !model.charts.length && !model.tables.length && !model.hints.length" class="footnote">{{ host.t('chart.no_data') }}</p>
  </template>
</template>
