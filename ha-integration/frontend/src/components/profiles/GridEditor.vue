<script setup lang="ts">
import { computed } from 'vue'
import { useSettingsStore } from '@/stores/settings'
import { cell, gridProblems, gridRange, gridValueAt, roundTo, type Grid, type GridProblem, type GridRules } from '@/utils/profileCurves'
import type { GridEdit } from '@/utils/profileDocs'

/**
 * A map over two axes as a heatmap you can edit: every cell is a field, shaded by its value. Breakpoints of
 * both axes are fields too, and rows and columns can be added and removed. A cell that differs from the
 * standard is outlined and says what the standard has there.
 */
const props = defineProps<{
  id: string
  title: string
  grid: Grid
  rules: GridRules
  /** What the rows and the columns are, and the unit of their numbers. */
  rowLabel: string
  rowUnit: string
  colLabel: string
  colUnit: string
  valueLabel: string
  valueUnit: string
  /** The shown number is the stored number times this. */
  factor: number
  digits: number
  /** The packaged map to compare with, and its name. */
  reference?: Grid | null
  referenceLabel?: string
  tone: 'limit' | 'cop'
}>()
const emit = defineEmits<{ edit: [edit: GridEdit] }>()
const { host } = useSettingsStore()
const { t } = host

const range = computed(() => gridRange(props.grid))
const problems = computed<readonly GridProblem[]>(() => gridProblems(props.grid, props.rules))
const level = (value: number | null) => {
  const bounds = range.value
  if (value === null || !bounds) return 0
  return bounds[1] === bounds[0] ? 0.5 : (value - bounds[0]) / (bounds[1] - bounds[0])
}
const shown = (value: number | null) => (value === null ? '' : String(roundTo(value * props.factor, props.digits + 2)))
const flagged = (row: number, col: number) => problems.value.some(item => item.row === row && item.col === col)
const axisFlagged = (axis: 'row' | 'col', index: number) => problems.value.some(item => item.axis === axis && (axis === 'row' ? item.row : item.col) === index)
const standard = (row: number, col: number): number | null => {
  const base = props.reference
  const rowAt = props.grid.rows[row]
  const colAt = props.grid.cols[col]
  return base && rowAt !== undefined && colAt !== undefined ? gridValueAt(base, rowAt, colAt) : null
}
const changed = (row: number, col: number) => {
  const value = cell(props.grid, row, col)
  const base = standard(row, col)
  return base !== null && value !== null && Math.abs(value - base) > 1e-6
}
const note = (row: number, col: number) => {
  const base = standard(row, col)
  return changed(row, col) && base !== null ? t('profiles.cell_standard', { label: props.referenceLabel ?? '', value: host.decimal(base * props.factor, props.digits) }) : undefined
}
const differing = computed(() => props.grid.rows.reduce((sum, _, row) => sum + props.grid.cols.filter((__, col) => changed(row, col)).length, 0))

function number(event: Event): number | null {
  const input = event.target as HTMLInputElement
  const value = Number(input.value)
  return input.value.trim() === '' || !Number.isFinite(value) ? null : value
}
function cellChange(row: number, col: number, event: Event) {
  const value = number(event)
  if (value === null) {
    if (props.rules.allowEmpty) emit('edit', { kind: 'cell', row, col, value: null })
    else (event.target as HTMLInputElement).value = shown(cell(props.grid, row, col))
    return
  }
  emit('edit', { kind: 'cell', row, col, value: roundTo(value / props.factor, props.rules.valueDigits + 1) })
}
function axisChange(axis: 'row' | 'col', index: number, event: Event) {
  const value = number(event)
  if (value === null) {
    ;(event.target as HTMLInputElement).value = String((axis === 'row' ? props.grid.rows : props.grid.cols)[index] ?? '')
    return
  }
  emit('edit', { kind: 'breakpoint', axis, index, value })
}
const canRemove = (axis: 'row' | 'col') => (axis === 'row' ? props.grid.rows.length : props.grid.cols.length) > props.rules.minAxis
</script>

<template>
  <section class="pe-grid" :class="tone" :data-grid="id">
    <h3>{{ title }}</h3>
    <p class="footnote">{{ t('profiles.grid_axes', { rows: rowLabel, cols: colLabel, value: valueLabel, unit: valueUnit }) }}</p>
    <div class="series-legend">
      <span v-if="range"><i class="swatch low" />{{ host.decimal(range[0] * factor, digits) }} {{ valueUnit }}</span>
      <span v-if="range"><i class="swatch high" />{{ host.decimal(range[1] * factor, digits) }} {{ valueUnit }}</span>
      <span v-if="reference"><i class="swatch differs" />{{ t('profiles.grid_differs', { label: referenceLabel ?? '', count: differing }) }}</span>
    </div>
    <div class="fc-heat-scroll pe-grid-scroll">
      <table class="pe-grid-table">
        <thead>
          <tr>
            <th scope="col" class="corner">{{ rowLabel }} ↓ · {{ colLabel }} →</th>
            <th v-for="(col, c) in grid.cols" :key="c" scope="col">
              <input type="number" step="any" class="axis" :class="{ bad: axisFlagged('col', c) }" :value="col" :aria-label="`${colLabel} ${c + 1} (${colUnit})`" :data-col="c" @change="axisChange('col', c, $event)">
              <button v-if="canRemove('col')" type="button" class="btn ghost pe-remove" :aria-label="t('profiles.remove_col', { value: `${col} ${colUnit}` })" :data-remove-col="c" @click="emit('edit', { kind: 'remove', axis: 'col', index: c })">×</button>
            </th>
            <th scope="col"><button type="button" class="btn ghost" :data-add-col="id" @click="emit('edit', { kind: 'add', axis: 'col' })">{{ t('profiles.add_col') }}</button></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, r) in grid.rows" :key="r">
            <th scope="row">
              <input type="number" step="any" class="axis" :class="{ bad: axisFlagged('row', r) }" :value="row" :aria-label="`${rowLabel} ${r + 1} (${rowUnit})`" :data-row="r" @change="axisChange('row', r, $event)">
            </th>
            <td v-for="(col, c) in grid.cols" :key="c" :class="{ differs: changed(r, c), empty: cell(grid, r, c) === null }" :style="{ '--level': level(cell(grid, r, c)) }" :title="note(r, c)">
              <input
                type="number"
                step="any"
                :class="{ bad: flagged(r, c) }"
                :value="shown(cell(grid, r, c))"
                :aria-label="t('profiles.cell_aria', { row: `${row} ${rowUnit}`, col: `${col} ${colUnit}` })"
                :data-cell="`${r}-${c}`"
                @change="cellChange(r, c, $event)"
              >
            </td>
            <td class="row-tools"><button v-if="canRemove('row')" type="button" class="btn ghost pe-remove" :aria-label="t('profiles.remove_row', { value: `${row} ${rowUnit}` })" :data-remove-row="r" @click="emit('edit', { kind: 'remove', axis: 'row', index: r })">×</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p class="pe-tools"><button type="button" class="btn ghost" :data-add-row="id" @click="emit('edit', { kind: 'add', axis: 'row' })">{{ t('profiles.add_row') }}</button></p>
    <p v-for="code in [...new Set(problems.map(item => item.code))]" :key="code" class="field-error" role="alert">{{ t(`profiles.problem_grid_${code}`) }}</p>
  </section>
</template>
