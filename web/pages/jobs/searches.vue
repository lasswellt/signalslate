<template>
  <div data-testid="panel-searches">
    <AsyncState :loading="loading" :error="loadError" :empty="searches.length === 0" @retry="loadSearches()">
      <template #empty>
        <EmptyState icon="saved_search" title="No saved searches yet" :message="SOURCE_NOTE" data-testid="searches-empty">
          <template #action>
            <q-btn color="primary" no-caps label="New search" data-testid="search-new-empty" @click="openCreate" />
          </template>
        </EmptyState>
      </template>

      <div class="row justify-end q-mb-sm">
        <q-btn color="primary" no-caps unelevated icon="add" label="New search" data-testid="search-new" @click="openCreate" />
      </div>
      <q-banner v-if="actionError" dense class="bg-negative text-white q-mb-sm" data-testid="search-action-error">
        {{ actionError }}
      </q-banner>
      <div aria-live="polite" class="text-grey-8" data-testid="search-status">{{ statusText }}</div>

      <div class="row q-col-gutter-md">
        <div class="col-12 col-md-4">
          <q-list bordered separator>
            <q-item
              v-for="search in searches"
              :key="search.id"
              clickable
              :active="search.id === selectedId"
              :aria-current="search.id === selectedId ? 'true' : undefined"
              :data-testid="`search-item-${search.id}`"
              @click="select(search.id)"
            >
              <q-item-section>
                <q-item-label>{{ search.name }}</q-item-label>
                <q-item-label caption>
                  {{ formatNumber(search.match_count) }} {{ search.match_count === 1 ? 'match' : 'matches' }}
                  <template v-if="!search.enabled"> · Paused</template>
                </q-item-label>
                <q-item-label v-if="search.unseen_count > 0" :data-testid="`search-unseen-${search.id}`">
                  <q-badge color="primary" :label="`${formatNumber(search.unseen_count)} new`" />
                </q-item-label>
              </q-item-section>
              <q-item-section side>
                <div class="row no-wrap">
                  <q-btn
                    v-for="action in ITEM_ACTIONS"
                    :key="action.name"
                    flat
                    round
                    :icon="action.icon"
                    :aria-label="`${action.label} ${search.name}`"
                    :loading="action.name === 'run' && runningId === search.id"
                    :data-testid="`search-${action.name}-${search.id}`"
                    @click.stop="action.run(search)"
                    @keyup.stop
                  >
                    <q-tooltip>{{ action.label }}</q-tooltip>
                  </q-btn>
                </div>
              </q-item-section>
            </q-item>
          </q-list>
        </div>

        <div class="col-12 col-md-8">
          <div class="row items-center q-col-gutter-sm q-mb-sm">
            <div class="col-12 col-sm-5">
              <q-select
                v-model="sort"
                :options="SORT_OPTIONS"
                emit-value
                map-options
                dense
                outlined
                label="Sort by"
                data-testid="results-sort"
              />
            </div>
            <div class="col-12 col-sm">
              <div class="row justify-end">
                <q-btn
                  flat
                  no-caps
                  color="primary"
                  icon="done_all"
                  label="Mark all seen"
                  :disable="!selected || selected.unseen_count === 0"
                  data-testid="results-mark-all"
                  @click="markSeen()"
                />
              </div>
            </div>
          </div>

          <AsyncState
            :loading="resultsLoading"
            :error="resultsError"
            :empty="results.length === 0"
            skeleton="table"
            @retry="loadResults()"
          >
            <template #empty>
              <EmptyState icon="work_off" title="No matching openings yet" :message="SOURCE_NOTE" data-testid="results-empty" />
            </template>

            <div style="overflow-x: auto">
              <q-table
                :rows="results"
                :columns="COLUMNS"
                row-key="id"
                :pagination="{ rowsPerPage: 0 }"
                dense
                flat
                bordered
                hide-bottom
                data-testid="results-table"
              >
                <template #body="rowProps">
                  <q-tr
                    :props="rowProps"
                    tabindex="0"
                    class="cursor-pointer"
                    :data-testid="`result-row-${rowProps.row.id}`"
                    @click="openDetail(rowProps.row.id)"
                    @keyup.enter="openDetail(rowProps.row.id)"
                  >
                    <q-td key="title" :props="rowProps">
                      {{ rowProps.row.title }}
                      <q-badge v-if="!rowProps.row.seen_at" color="primary" label="New" class="q-ml-xs" />
                    </q-td>
                    <q-td key="company_name" :props="rowProps">{{ rowProps.row.company_name }}</q-td>
                    <q-td key="fit_score" :props="rowProps">
                      <StatusChip kind="fit" :value="rowProps.row.fit_score" />
                    </q-td>
                    <q-td key="location" :props="rowProps">{{ rowProps.row.location ?? 'Unknown' }}</q-td>
                    <q-td key="comp_text" :props="rowProps">{{ rowProps.row.comp_text ?? '—' }}</q-td>
                    <q-td key="posted_at" :props="rowProps">{{ formatDate(rowProps.row.posted_at) }}</q-td>
                    <q-td key="seen" :props="rowProps">
                      <q-btn
                        v-if="!rowProps.row.seen_at"
                        flat
                        round
                        icon="done"
                        :aria-label="`Mark ${rowProps.row.title} seen`"
                        :data-testid="`result-seen-${rowProps.row.id}`"
                        @click.stop="markSeen([rowProps.row.id])"
                        @keyup.stop
                      >
                        <q-tooltip>Mark seen</q-tooltip>
                      </q-btn>
                    </q-td>
                  </q-tr>
                </template>
              </q-table>
            </div>

            <div class="row items-center justify-end q-gutter-sm q-mt-sm">
              <span class="text-grey-8" data-testid="results-page-label">
                Page {{ page }} of {{ pageCount }} · {{ formatNumber(total) }} results
              </span>
              <q-btn
                flat
                round
                icon="chevron_left"
                aria-label="Previous page"
                :disable="page <= 1"
                data-testid="results-page-prev"
                @click="goToPage(page - 1)"
              />
              <q-btn
                flat
                round
                icon="chevron_right"
                aria-label="Next page"
                :disable="page >= pageCount"
                data-testid="results-page-next"
                @click="goToPage(page + 1)"
              />
            </div>
          </AsyncState>
        </div>
      </div>
    </AsyncState>

    <JobCatalogCard />

    <DialogShell
      ref="editorShell"
      :model-value="editorOpen"
      :title="editingId === null ? 'New search' : 'Edit search'"
      :busy="saving"
      :dirty="dirty"
      width="640px"
      @update:model-value="editorOpen = $event"
    >
      <div class="q-gutter-md" data-testid="search-editor">
        <q-input v-model="draft.name" dense outlined label="Search name" data-testid="search-name" />
        <q-toggle v-model="draft.enabled" label="Enabled" data-testid="search-enabled" />
        <q-toggle v-model="draft.notify" label="Include new matches in the daily digest" data-testid="search-notify" />
        <JobSearchFilterForm v-model="draft.filters" />
        <q-banner v-if="saveError" dense class="bg-negative text-white" data-testid="search-save-error">
          {{ saveError }}
        </q-banner>
      </div>
      <template #actions>
        <q-btn flat no-caps label="Cancel" :disable="saving" data-testid="search-cancel" @click="editorShell?.requestClose()" />
        <q-btn
          unelevated
          no-caps
          color="primary"
          label="Save"
          :loading="saving"
          :disable="saving || !draft.name.trim()"
          data-testid="search-save"
          @click="save"
        />
      </template>
    </DialogShell>

    <DialogShell
      :model-value="deleting !== null"
      title="Delete search?"
      :subtitle="deleting?.name"
      width="400px"
      @update:model-value="deleting = null"
    >
      Its matches are removed. Collected postings are kept.
      <template #actions>
        <q-btn flat no-caps label="Cancel" data-testid="search-delete-cancel" @click="deleting = null" />
        <q-btn flat no-caps color="negative" label="Delete" data-testid="search-delete-confirm" @click="confirmDelete" />
      </template>
    </DialogShell>

    <JobDetailDialog
      :open="detailOpen"
      :posting="detailPosting"
      @update:open="detailOpen = $event"
      @closed="detailOpen = false"
      @application-created="onApplicationCreated"
    />

    <JobApplyDialog
      v-if="applyApplicationId !== null"
      :open="applyOpen"
      :application-id="applyApplicationId"
      @update:open="applyOpen = $event"
      @closed="applyOpen = false"
    />
  </div>
</template>

<script setup lang="ts">
import type { QTableColumn } from 'quasar'
import AsyncState from '~/components/ui/AsyncState.vue'
import DialogShell from '~/components/ui/DialogShell.vue'
import EmptyState from '~/components/ui/EmptyState.vue'
import StatusChip from '~/components/ui/StatusChip.vue'
import JobApplyDialog from '~/components/JobApplyDialog.vue'
import JobCatalogCard from '~/components/JobCatalogCard.vue'
import JobDetailDialog from '~/components/JobDetailDialog.vue'
import JobSearchFilterForm from '~/components/JobSearchFilterForm.vue'
import { useJobSearchApi } from '~/composables/useJobSearchApi'
import type {
  JobSearchFilters,
  JobSearchResult,
  JobSearchSaved,
  JobSearchSort,
} from '~/composables/useJobSearchApi'
import { useJobsApi } from '~/composables/useJobsApi'
import type { ApplicationOut, PostingOut } from '~/composables/useJobsApi'

const SOURCE_NOTE =
  'Results come from the companies you follow now, and from the wider job board catalog as the sweep reaches it.'
const PAGE_SIZE = 25
const SORT_OPTIONS: Array<{ label: string; value: JobSearchSort }> = [
  { label: 'Date posted', value: 'posted' },
  { label: 'First matched', value: 'first_matched' },
  { label: 'Fit score', value: 'fit' },
  { label: 'Salary', value: 'salary' },
]
const COLUMNS: QTableColumn[] = [
  { name: 'title', label: 'Title', field: 'title', align: 'left' },
  { name: 'company_name', label: 'Company', field: 'company_name', align: 'left' },
  { name: 'fit_score', label: 'Fit', field: 'fit_score', align: 'left' },
  { name: 'location', label: 'Location', field: 'location', align: 'left' },
  { name: 'comp_text', label: 'Comp', field: 'comp_text', align: 'left' },
  { name: 'posted_at', label: 'Posted', field: 'posted_at', align: 'left' },
  { name: 'seen', label: 'Seen', field: 'seen_at', align: 'right' },
]

const api = useJobSearchApi()
const jobsApi = useJobsApi()

const searches = ref<JobSearchSaved[]>([])
const loading = ref(true)
const loadError = ref<string | null>(null)
const actionError = ref<string | null>(null)
const statusText = ref('')
const selectedId = ref<number | null>(null)
const selected = computed(() => searches.value.find((search) => search.id === selectedId.value) ?? null)

const results = ref<JobSearchResult[]>([])
const resultsLoading = ref(false)
const resultsError = ref<string | null>(null)
const sort = ref<JobSearchSort>('posted')
const page = ref(1)
const total = ref(0)
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))

// Only the newest request may write, so quick selection, sort or page changes cannot show stale rows.
let latestResults = 0

async function loadResults(silent = false) {
  const id = selectedId.value
  const current = ++latestResults
  if (id === null) return
  if (!silent) resultsLoading.value = true
  resultsError.value = null
  try {
    const answer = await api.listResults(id, { page: page.value, pageSize: PAGE_SIZE, sort: sort.value })
    if (current !== latestResults) return
    total.value = answer.total
    // A rematch can shrink the results and leave the current page past the end.
    if (page.value > pageCount.value) return await goToPage(pageCount.value)
    results.value = answer.items
  } catch (error) {
    if (current === latestResults) resultsError.value = errorText(error, 'Could not load results')
  } finally {
    if (current === latestResults) resultsLoading.value = false
  }
}

async function goToPage(next: number) {
  page.value = next
  await loadResults(true)
}

async function select(id: number) {
  selectedId.value = id
  page.value = 1
  results.value = []
  total.value = 0
  await loadResults()
}

watch(sort, () => void goToPage(1))

// A silent reload keeps the page on screen; its failure is reported above the list instead.
async function loadSearches(silent = false) {
  if (!silent) loading.value = true
  loadError.value = null
  try {
    searches.value = await api.listSearches()
    const first = searches.value[0]
    if (!selected.value) {
      if (first) await select(first.id)
      else selectedId.value = null
    }
  } catch (error) {
    const message = errorText(error, 'Could not load saved searches')
    if (silent) actionError.value = message
    else loadError.value = message
  } finally {
    loading.value = false
  }
}

async function markSeen(postingIds?: number[]) {
  const id = selectedId.value
  if (id === null) return
  actionError.value = null
  try {
    await api.markSeen(id, postingIds)
    await Promise.all([loadSearches(true), loadResults(true)])
  } catch (error) {
    actionError.value = errorText(error, 'Could not mark results seen')
  }
}

const runningId = ref<number | null>(null)

async function run(search: JobSearchSaved) {
  runningId.value = search.id
  actionError.value = null
  statusText.value = ''
  try {
    const summary = await api.runSearch(search.id)
    statusText.value = `${search.name}: ${summary.added} added, ${summary.removed} removed, ${summary.failed} failed.`
    await loadSearches(true)
    if (search.id === selectedId.value) await loadResults(true)
  } catch (error) {
    actionError.value = errorText(error, 'Could not run the search')
  } finally {
    runningId.value = null
  }
}

function defaultFilters(): JobSearchFilters {
  return {
    title_any: [],
    title_all: [],
    title_none: [],
    keywords_any: [],
    keywords_all: [],
    keywords_none: [],
    skills_any: [],
    skills_all: [],
    locations: [],
    countries: [],
    workplace: [],
    include_unknown_location: true,
    seniority: [],
    salary_min: null,
    salary_currency: 'USD',
    include_unknown_salary: true,
    posted_within_days: null,
    employment_types: [],
    companies_none: [],
    ats_kinds: [],
    min_fit_score: null,
    industries_any: [],
    headcount_min: null,
    headcount_max: null,
    company_public: null,
    yc_only: false,
    founded_after: null,
    include_unknown_company: true,
  }
}

const editorShell = ref<InstanceType<typeof DialogShell> | null>(null)
const editorOpen = ref(false)
const editingId = ref<number | null>(null)
const draft = ref({ name: '', enabled: true, notify: false, filters: defaultFilters() })
const baseline = ref('')
const dirty = computed(() => JSON.stringify(draft.value) !== baseline.value)
const saving = ref(false)
const saveError = ref<string | null>(null)

function openEditor(search: JobSearchSaved | null) {
  editingId.value = search?.id ?? null
  draft.value = {
    name: search?.name ?? '',
    enabled: search?.enabled ?? true,
    notify: search?.notify ?? false,
    // Copied so that edits never reach the listed search before they are saved.
    filters: { ...defaultFilters(), ...(search ? (JSON.parse(JSON.stringify(search.filters)) as JobSearchFilters) : {}) },
  }
  baseline.value = JSON.stringify(draft.value)
  saveError.value = null
  editorOpen.value = true
}

const openCreate = () => openEditor(null)

async function save() {
  saving.value = true
  saveError.value = null
  try {
    const body = { ...draft.value, name: draft.value.name.trim() }
    const saved = editingId.value === null
      ? await api.createSearch(body)
      : await api.updateSearch(editingId.value, body)
    editorOpen.value = false
    searches.value = editingId.value === null
      ? [...searches.value, saved]
      : searches.value.map((search) => (search.id === saved.id ? saved : search))
    await select(saved.id)
  } catch (error) {
    saveError.value = errorText(error, 'Could not save the search')
  } finally {
    saving.value = false
  }
}

const deleting = ref<JobSearchSaved | null>(null)

async function confirmDelete() {
  const search = deleting.value
  if (!search) return
  deleting.value = null
  actionError.value = null
  try {
    await api.deleteSearch(search.id)
    await loadSearches(true)
  } catch (error) {
    actionError.value = errorText(error, 'Could not delete the search')
  }
}

const ITEM_ACTIONS = [
  { name: 'run', label: 'Run now', icon: 'play_arrow', run },
  { name: 'edit', label: 'Edit', icon: 'edit', run: openEditor },
  { name: 'delete', label: 'Delete', icon: 'delete', run: (search: JobSearchSaved) => { deleting.value = search } },
]

const detailOpen = ref(false)
const detailPosting = ref<PostingOut | null>(null)
let latestDetail = 0

// Result rows lack fields the detail dialog shows (closed_at, last_seen), so the posting is fetched.
async function openDetail(postingId: number) {
  const current = ++latestDetail
  actionError.value = null
  try {
    const posting = await jobsApi.getPosting(postingId)
    if (current !== latestDetail) return
    detailPosting.value = posting
    detailOpen.value = true
  } catch (error) {
    if (current === latestDetail) actionError.value = errorText(error, 'Could not open the posting')
  }
}

const applyOpen = ref(false)
const applyApplicationId = ref<number | null>(null)

function onApplicationCreated(application: ApplicationOut) {
  detailOpen.value = false
  applyApplicationId.value = application.id
  applyOpen.value = true
}

onMounted(() => loadSearches())
</script>
