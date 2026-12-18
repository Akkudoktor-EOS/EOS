<script setup lang="ts">
import type { TableSpec } from '@/utils/forecastTabs'

/** A small table with a title; the first column names the row. */
defineProps<{ table: TableSpec }>()
</script>

<template>
  <section class="plan-panel fc-table">
    <h3>{{ table.title }}</h3>
    <div class="fc-table-scroll">
      <table>
        <thead>
          <tr><th v-for="(label, index) in table.head" :key="index" scope="col">{{ label }}</th></tr>
        </thead>
        <tbody>
          <tr v-for="(row, index) in table.rows" :key="index">
            <th scope="row">{{ row[0] }}</th>
            <td v-for="(cell, column) in row.slice(1)" :key="column">{{ cell }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="table.note" class="footnote">{{ table.note }}</p>
  </section>
</template>
