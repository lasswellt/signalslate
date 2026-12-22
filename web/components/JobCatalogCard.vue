<template>
  <q-card flat bordered class="q-mt-md" data-testid="job-catalog-card">
    <q-card-section class="row items-center q-col-gutter-sm">
      <div class="col-12 col-sm">
        <h2 class="text-h6 q-my-none">Job board catalog</h2>
        <div class="text-grey-8">
          Board list from the
          <a href="https://github.com/kalil0321/ats-scrapers" target="_blank" rel="noopener noreferrer">kalil0321/ats-scrapers</a>
          dataset.
        </div>
      </div>
      <div class="col-auto">
        <q-btn
          outline
          no-caps
          color="primary"
          icon="download"
          label="Import"
          :loading="importing"
          :disable="importing"
          data-testid="catalog-import"
          @click="runImport"
        />
      </div>
    </q-card-section>

    <q-card-section class="q-pt-none">
      <div aria-live="polite" data-testid="catalog-status">{{ statusText }}</div>
      <q-banner v-if="importError" dense class="bg-negative text-white q-mb-sm" data-testid="catalog-import-error">
        {{ importError }}
      </q-banner>
      <q-btn
        v-if="stillImporting"
        flat
        no-caps
        color="primary"
        icon="refresh"
        label="Refresh counts"
        data-testid="catalog-refresh"
        @click="load(true)"
      />

      <AsyncState
        :loading="loading"
        :error="loadError"
        :empty="catalog === null || catalog.kinds.length === 0"
        empty-message="No boards imported yet. Import the catalog to widen your searches."
        skeleton="table"
        @retry="load()"
      >
        <q-markup-table flat bordered dense data-testid="catalog-table">
          <thead>
            <tr>
              <th class="text-left">ATS</th>
              <th class="text-right">Known</th>
              <th class="text-right">Swept</th>
              <th class="text-right">Promoted</th>
              <th class="text-right">Dead</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="kind in catalog?.kinds" :key="kind.ats_kind" :data-testid="`catalog-kind-${kind.ats_kind}`">
              <td class="text-left">{{ kind.ats_kind }}</td>
              <td class="text-right">{{ formatNumber(kind.total) }}</td>
              <td class="text-right">{{ formatNumber(kind.swept) }}</td>
              <td class="text-right">{{ formatNumber(kind.promoted) }}</td>
              <td class="text-right">{{ formatNumber(kind.dead) }}</td>
            </tr>
          </tbody>
        </q-markup-table>
        <div class="text-grey-8 q-mt-sm" data-testid="catalog-last-import">
          Last import: {{ formatDate(catalog?.last_imported_at, 'never') }}
        </div>
      </AsyncState>
    </q-card-section>
  </q-card>
</template>

<script setup lang="ts">
import AsyncState from '~/components/ui/AsyncState.vue'
import { useJobSearchApi } from '~/composables/useJobSearchApi'
import type { JobSearchCatalog } from '~/composables/useJobSearchApi'
import { ApiError } from '~/utils/api/request'

const api = useJobSearchApi()

const catalog = ref<JobSearchCatalog | null>(null)
const loading = ref(true)
const loadError = ref<string | null>(null)
const importing = ref(false)
const importError = ref<string | null>(null)
const statusText = ref('')
const stillImporting = ref(false)

// A silent reload keeps the counts already on screen.
async function load(silent = false) {
  if (!silent) loading.value = true
  loadError.value = null
  try {
    catalog.value = await api.getCatalog()
  } catch (error) {
    loadError.value = errorText(error, 'Could not load the board catalog')
  } finally {
    loading.value = false
  }
}

async function runImport() {
  importing.value = true
  importError.value = null
  stillImporting.value = false
  statusText.value = ''
  try {
    const summary = await api.importCatalog()
    const failed = summary.failed_kinds.length ? ` Failed: ${summary.failed_kinds.join(', ')}.` : ''
    statusText.value =
      `Imported: ${formatNumber(summary.added)} added, ${formatNumber(summary.updated)} updated, ` +
      `${formatNumber(summary.skipped)} skipped.${failed}`
    await load(true)
  } catch (error) {
    // The server stops waiting before a long import ends; the import itself carries on.
    if (error instanceof ApiError && error.status === 504) {
      stillImporting.value = true
      statusText.value = 'Still importing. The counts fill in as it finishes.'
      await load(true)
    } else {
      importError.value = errorText(error, 'Could not import the catalog')
    }
  } finally {
    importing.value = false
  }
}

onMounted(() => load())
</script>
