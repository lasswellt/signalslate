<template>
  <div class="column q-gutter-md" data-testid="job-search-filter-form">
    <q-card v-for="section in TERM_SECTIONS" :key="section.title">
      <q-card-section class="q-gutter-sm">
        <div class="text-subtitle1">{{ section.title }}</div>
        <q-select
          v-for="field in section.fields"
          :key="field.key"
          :model-value="modelValue[field.key]"
          multiple
          use-chips
          use-input
          hide-dropdown-icon
          input-debounce="0"
          new-value-mode="add-unique"
          dense
          outlined
          :label="field.label"
          hint="Type and press Enter"
          :data-testid="`job-search-${field.testid}`"
          @new-value="createChipValue"
          @update:model-value="(value: string[] | null) => patch({ [field.key]: value ?? [] })"
        />
      </q-card-section>
    </q-card>

    <q-card>
      <q-card-section class="q-gutter-sm">
        <div class="text-subtitle1">Skills</div>
        <q-select
          v-for="field in SKILL_FIELDS"
          :key="field.key"
          :model-value="modelValue[field.key]"
          :options="skillOptions"
          multiple
          use-chips
          use-input
          input-debounce="0"
          new-value-mode="add-unique"
          dense
          outlined
          :label="field.label"
          hint="Pick a skill or type your own and press Enter"
          :loading="skillsLoading"
          :data-testid="`job-search-${field.testid}`"
          @filter="filterSkills"
          @new-value="createChipValue"
          @update:model-value="(value: string[] | null) => patch({ [field.key]: value ?? [] })"
        />
        <div v-if="skillsFailed" data-testid="job-search-skills-error">
          <span class="text-negative">Skill suggestions could not be loaded. You can still type skills.</span>
          <q-btn flat no-caps color="primary" label="Retry" data-testid="job-search-skills-retry" @click="loadSkills" />
        </div>
      </q-card-section>
    </q-card>

    <q-card>
      <q-card-section class="q-gutter-sm">
        <div class="text-subtitle1">Location</div>
        <q-select
          :model-value="null"
          :options="placeOptions"
          use-input
          hide-dropdown-icon
          input-debounce="300"
          dense
          outlined
          label="Add a place"
          hint="Type a city name"
          data-testid="job-search-place-picker"
          @filter="filterPlaces"
          @update:model-value="addPlace"
        >
          <template #no-option>
            <q-item>
              <q-item-section class="text-grey-8">No places found</q-item-section>
            </q-item>
          </template>
        </q-select>
        <div v-if="placesFailed" class="text-negative" data-testid="job-search-places-error">
          Places could not be loaded. Type again to retry.
        </div>
        <div
          v-for="(place, index) in modelValue.locations"
          :key="place.label"
          class="row items-start q-col-gutter-sm"
          data-testid="job-search-place"
        >
          <div class="col-12 col-sm ellipsis q-pt-md">{{ place.label }}</div>
          <q-input
            class="col col-sm-3"
            :model-value="place.radius_km"
            type="number"
            min="1"
            dense
            outlined
            label="Radius (km)"
            :aria-label="`Radius in km around ${place.label}`"
            :rules="[(value: unknown) => Number(value) > 0 || 'Enter a radius above 0']"
            :data-testid="`job-search-radius-${index}`"
            @update:model-value="(value: string | number | null) => setRadius(index, value)"
          />
          <div class="col-auto">
            <q-btn
              flat
              round
              icon="close"
              :aria-label="`Remove ${place.label}`"
              :data-testid="`job-search-place-remove-${index}`"
              @click="removePlace(index)"
            >
              <q-tooltip>Remove {{ place.label }}</q-tooltip>
            </q-btn>
          </div>
        </div>
        <q-toggle
          :model-value="modelValue.include_unknown_location"
          label="Include jobs with an unknown location"
          data-testid="job-search-include-unknown-location"
          @update:model-value="(value: boolean) => patch({ include_unknown_location: value })"
        />
        <q-select
          :model-value="modelValue.countries"
          multiple
          use-chips
          use-input
          hide-dropdown-icon
          input-debounce="0"
          new-value-mode="add-unique"
          dense
          outlined
          label="Countries"
          hint="Two-letter code such as US or DE, then press Enter"
          data-testid="filter-countries"
          @new-value="createCountryValue"
          @update:model-value="(value: string[] | null) => patch({ countries: value ?? [] })"
        />
        <div role="group" aria-label="Workplace types">
          <q-checkbox
            v-for="option in WORKPLACE_OPTIONS"
            :key="option.value"
            :model-value="modelValue.workplace"
            :val="option.value"
            :label="option.label"
            :data-testid="`job-search-workplace-${option.value}`"
            @update:model-value="(value: JobSearchWorkplace[]) => patch({ workplace: value })"
          />
        </div>
      </q-card-section>
    </q-card>

    <q-card>
      <q-card-section class="q-gutter-sm">
        <div class="text-subtitle1">Level, pay and age</div>
        <q-select
          :model-value="modelValue.seniority"
          :options="SENIORITY_OPTIONS"
          multiple
          use-chips
          emit-value
          map-options
          dense
          outlined
          label="Seniority"
          data-testid="job-search-seniority"
          @update:model-value="(value: JobSearchSeniority[] | null) => patch({ seniority: value ?? [] })"
        />
        <q-input
          :model-value="modelValue.salary_min"
          type="number"
          min="0"
          dense
          outlined
          clearable
          label="Minimum salary (per year)"
          :rules="[(value: unknown) => isBlank(value) || isWhole(value, 0) || 'Enter a whole number, 0 or more']"
          data-testid="job-search-salary-min"
          @update:model-value="(value: string | number | null) => setWhole('salary_min', value, 0)"
        />
        <q-input
          :model-value="modelValue.salary_currency"
          maxlength="3"
          dense
          outlined
          label="Salary currency"
          data-testid="job-search-salary-currency"
          @update:model-value="(value: string | number | null) => patch({ salary_currency: String(value ?? '').toUpperCase() })"
        />
        <q-toggle
          :model-value="modelValue.include_unknown_salary"
          label="Include jobs with no listed salary"
          data-testid="job-search-include-unknown-salary"
          @update:model-value="(value: boolean) => patch({ include_unknown_salary: value })"
        />
        <q-input
          :model-value="modelValue.posted_within_days"
          type="number"
          min="1"
          max="3650"
          dense
          outlined
          clearable
          label="Posted within (days)"
          :rules="[(value: unknown) => isBlank(value) || isWhole(value, 1, 3650) || 'Enter 1 to 3650 days']"
          data-testid="job-search-posted-within"
          @update:model-value="(value: string | number | null) => setWhole('posted_within_days', value, 1, 3650)"
        />
        <q-select
          :model-value="modelValue.employment_types"
          :options="EMPLOYMENT_OPTIONS"
          multiple
          use-chips
          dense
          outlined
          label="Employment type"
          data-testid="filter-employment"
          @update:model-value="(value: string[] | null) => patch({ employment_types: value ?? [] })"
        />
        <q-select
          :model-value="modelValue.ats_kinds"
          :options="ATS_OPTIONS"
          multiple
          use-chips
          emit-value
          map-options
          dense
          outlined
          label="Job board system"
          data-testid="filter-ats"
          @update:model-value="(value: string[] | null) => patch({ ats_kinds: value ?? [] })"
        />
        <q-input
          :model-value="modelValue.min_fit_score"
          type="number"
          min="0"
          max="100"
          dense
          outlined
          clearable
          label="Minimum fit score (0-100)"
          :rules="[(value: unknown) => isBlank(value) || isWhole(value, 0, 100) || 'Enter 0 to 100']"
          data-testid="filter-min-fit"
          @update:model-value="(value: string | number | null) => setWhole('min_fit_score', value, 0, 100)"
        />
      </q-card-section>
    </q-card>

    <q-card>
      <q-card-section class="q-gutter-sm">
        <div class="text-subtitle1">Company</div>
        <div class="text-grey-8">
          Boards in the catalog have no company details until one of their jobs matches; YC only never follows a new board.
        </div>
        <q-select
          :model-value="modelValue.industries_any"
          multiple
          use-chips
          use-input
          hide-dropdown-icon
          input-debounce="0"
          new-value-mode="add-unique"
          dense
          outlined
          label="Industry is any of"
          hint="Type and press Enter"
          data-testid="filter-industries"
          @new-value="createChipValue"
          @update:model-value="(value: string[] | null) => patch({ industries_any: value ?? [] })"
        />
        <div class="row q-col-gutter-sm">
          <q-input
            class="col-12 col-sm-6"
            :model-value="headcount.headcount_min"
            type="number"
            min="0"
            dense
            outlined
            clearable
            label="Employees (minimum)"
            :error="headcountError !== null"
            no-error-icon
            hide-bottom-space
            data-testid="filter-headcount-min"
            @update:model-value="(value: string | number | null) => setHeadcount('headcount_min', value)"
          />
          <q-input
            class="col-12 col-sm-6"
            :model-value="headcount.headcount_max"
            type="number"
            min="0"
            dense
            outlined
            clearable
            label="Employees (maximum)"
            :error="headcountError !== null"
            no-error-icon
            hide-bottom-space
            data-testid="filter-headcount-max"
            @update:model-value="(value: string | number | null) => setHeadcount('headcount_max', value)"
          />
        </div>
        <div v-if="headcountError" class="text-negative" role="alert" data-testid="filter-headcount-error">
          {{ headcountError }}
        </div>
        <q-select
          :model-value="ownership"
          :options="OWNERSHIP_OPTIONS"
          emit-value
          map-options
          dense
          outlined
          label="Ownership"
          data-testid="filter-public"
          @update:model-value="setOwnership"
        />
        <q-input
          :model-value="modelValue.founded_after"
          type="number"
          min="1800"
          max="2100"
          dense
          outlined
          clearable
          label="Founded in or after"
          :rules="[(value: unknown) => isBlank(value) || isWhole(value, 1800, 2100) || 'Enter a year from 1800 to 2100']"
          data-testid="filter-founded-after"
          @update:model-value="(value: string | number | null) => setWhole('founded_after', value, 1800, 2100)"
        />
        <q-toggle
          :model-value="modelValue.yc_only"
          label="YC companies only"
          data-testid="filter-yc"
          @update:model-value="(value: boolean) => patch({ yc_only: value })"
        />
        <q-toggle
          :model-value="modelValue.include_unknown_company"
          label="Include companies with unknown details"
          data-testid="filter-unknown-company"
          @update:model-value="(value: boolean) => patch({ include_unknown_company: value })"
        />
      </q-card-section>
    </q-card>

    <div aria-live="polite" data-testid="job-search-match-count">
      <q-skeleton v-if="previewLoading" type="text" width="160px" />
      <div v-else-if="previewFailed">
        <span class="text-negative">Matches could not be counted.</span>
        <q-btn flat no-caps color="primary" label="Retry" data-testid="job-search-preview-retry" @click="runPreview" />
      </div>
      <div v-else-if="total === 0">No matching jobs. Try removing or widening a filter.</div>
      <div v-else class="num">
        {{ total }} matching {{ total === 1 ? 'job' : 'jobs' }}
        <span v-if="capped" data-testid="job-search-match-capped">among the newest postings; older ones were not counted</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useJobSearchApi } from '~/composables/useJobSearchApi'
import type {
  JobSearchFilters,
  JobSearchPlace,
  JobSearchSeniority,
  JobSearchWorkplace,
} from '~/composables/useJobSearchApi'

interface Props {
  modelValue: JobSearchFilters
}

const props = defineProps<Props>()
const emit = defineEmits<{
  'update:modelValue': [value: JobSearchFilters]
}>()

type TermKey = 'title_any' | 'title_all' | 'title_none' | 'keywords_any' | 'keywords_all' | 'keywords_none' | 'companies_none'
type SkillKey = 'skills_any' | 'skills_all'
interface Field<K> { key: K; label: string; testid: string }
interface PlaceOption { label: string; value: JobSearchPlace }

const DEFAULT_RADIUS_KM = 50
const PREVIEW_DEBOUNCE_MS = 400

const TERM_SECTIONS: Array<{ title: string; fields: Field<TermKey>[] }> = [
  {
    title: 'Titles',
    fields: [
      { key: 'title_any', label: 'Title contains any of', testid: 'title-any' },
      { key: 'title_all', label: 'Title contains all of', testid: 'title-all' },
    ],
  },
  {
    title: 'Keywords',
    fields: [
      { key: 'keywords_any', label: 'Posting mentions any of', testid: 'keywords-any' },
      { key: 'keywords_all', label: 'Posting mentions all of', testid: 'keywords-all' },
    ],
  },
  {
    title: 'Exclusions',
    fields: [
      { key: 'title_none', label: 'Exclude titles with', testid: 'title-none' },
      { key: 'keywords_none', label: 'Exclude postings mentioning', testid: 'keywords-none' },
      { key: 'companies_none', label: 'Exclude companies', testid: 'companies-none' },
    ],
  },
]

const SKILL_FIELDS: Field<SkillKey>[] = [
  { key: 'skills_any', label: 'Any of these skills', testid: 'skills-any' },
  { key: 'skills_all', label: 'All of these skills', testid: 'skills-all' },
]

const WORKPLACE_OPTIONS: Array<{ value: JobSearchWorkplace; label: string }> = [
  { value: 'remote', label: 'Remote' },
  { value: 'hybrid', label: 'Hybrid' },
  { value: 'onsite', label: 'On-site' },
]

const SENIORITY_OPTIONS: Array<{ value: JobSearchSeniority; label: string }> = [
  { value: 'intern', label: 'Intern' },
  { value: 'junior', label: 'Junior' },
  { value: 'mid', label: 'Mid' },
  { value: 'senior', label: 'Senior' },
  { value: 'staff', label: 'Staff' },
  { value: 'principal', label: 'Principal' },
  { value: 'manager', label: 'Manager' },
  { value: 'director', label: 'Director' },
  { value: 'vp', label: 'VP' },
  { value: 'executive', label: 'Executive' },
]

const EMPLOYMENT_OPTIONS = ['Full-time', 'Part-time', 'Contract', 'Internship', 'Temporary']

// The adapter kinds listed on the JobBoard model (pipeline/db.py).
const ATS_OPTIONS = [
  { value: 'greenhouse', label: 'Greenhouse' },
  { value: 'lever', label: 'Lever' },
  { value: 'ashby', label: 'Ashby' },
  { value: 'workday', label: 'Workday' },
  { value: 'smartrecruiters', label: 'SmartRecruiters' },
  { value: 'workable', label: 'Workable' },
  { value: 'rippling', label: 'Rippling' },
  { value: 'bamboohr', label: 'BambooHR' },
  { value: 'recruitee', label: 'Recruitee' },
  { value: 'personio', label: 'Personio' },
]

type Ownership = 'any' | 'public' | 'private'

const OWNERSHIP_OPTIONS: Array<{ value: Ownership; label: string }> = [
  { value: 'any', label: 'Any' },
  { value: 'public', label: 'Publicly listed' },
  { value: 'private', label: 'Not listed' },
]

const MAX_HEADCOUNT = 10_000_000

const api = useJobSearchApi()

function patch(changes: Partial<JobSearchFilters>) {
  emit('update:modelValue', { ...props.modelValue, ...changes })
}

function createChipValue(val: string, done: (item?: string, mode?: 'add-unique') => void) {
  const trimmed = val.trim()
  if (trimmed) done(trimmed, 'add-unique')
  else done()
}

const isBlank = (value: unknown) => value === null || value === undefined || value === ''

function isWhole(value: unknown, min: number, max = Number.MAX_SAFE_INTEGER) {
  const number = Number(value)
  return Number.isInteger(number) && number >= min && number <= max
}

// The matcher compares country codes, so store them in their canonical upper case.
function createCountryValue(val: string, done: (item?: string, mode?: 'add-unique') => void) {
  createChipValue(val.toUpperCase(), done)
}

// Out-of-range input is held back rather than emitted, since the API would reject the whole search.
function setWhole(
  key: 'salary_min' | 'posted_within_days' | 'min_fit_score' | 'founded_after',
  value: string | number | null,
  min: number,
  max?: number,
) {
  if (isBlank(value)) patch({ [key]: null })
  else if (isWhole(value, min, max)) patch({ [key]: Number(value) })
}

const ownership = computed<Ownership>(() => {
  if (props.modelValue.company_public === null) return 'any'
  return props.modelValue.company_public ? 'public' : 'private'
})

function setOwnership(value: Ownership) {
  patch({ company_public: value === 'any' ? null : value === 'public' })
}

type HeadcountKey = 'headcount_min' | 'headcount_max'

// The typed values live here because the two bounds are only valid together: an inverted range
// is kept on screen with an error and reaches the filters once either side is fixed.
const headcount = reactive<Record<HeadcountKey, string | number | null>>({ headcount_min: null, headcount_max: null })

// Two getters, not one returning a fresh array: that would fire on every filter edit and wipe a
// range the owner is still correcting.
watch(
  [() => props.modelValue.headcount_min, () => props.modelValue.headcount_max],
  ([min, max]) => Object.assign(headcount, { headcount_min: min, headcount_max: max }),
  { immediate: true },
)

const headcountError = computed(() => {
  const { headcount_min: min, headcount_max: max } = headcount
  if ([min, max].some((value) => !isBlank(value) && !isWhole(value, 0, MAX_HEADCOUNT))) {
    return 'Enter whole numbers from 0 to 10,000,000'
  }
  if (!isBlank(min) && !isBlank(max) && Number(min) > Number(max)) {
    return 'Minimum employees must not be above the maximum'
  }
  return null
})

function setHeadcount(key: HeadcountKey, value: string | number | null) {
  headcount[key] = value
  if (headcountError.value) return
  const toCount = (raw: string | number | null) => (isBlank(raw) ? null : Number(raw))
  patch({ headcount_min: toCount(headcount.headcount_min), headcount_max: toCount(headcount.headcount_max) })
}

const skillNames = ref<string[]>([])
const skillOptions = ref<string[]>([])
const skillsLoading = ref(false)
const skillsFailed = ref(false)

async function loadSkills() {
  skillsLoading.value = true
  skillsFailed.value = false
  try {
    skillNames.value = (await api.listSkills()).map((skill) => skill.name)
    skillOptions.value = skillNames.value
  } catch {
    skillsFailed.value = true
  } finally {
    skillsLoading.value = false
  }
}

function filterSkills(input: string, update: (apply: () => void) => void) {
  const needle = input.trim().toLowerCase()
  update(() => {
    skillOptions.value = skillNames.value.filter((name) => name.toLowerCase().includes(needle))
  })
}

const placeOptions = ref<PlaceOption[]>([])
const placesFailed = ref(false)

async function filterPlaces(input: string, update: (apply: () => void) => void, abort: () => void) {
  const q = input.trim()
  if (!q) return abort()
  placesFailed.value = false
  try {
    const places = await api.suggestPlaces(q)
    update(() => {
      // A place without coordinates cannot anchor a radius.
      placeOptions.value = places
        .filter((place) => place.lat !== null && place.lon !== null)
        .map((place) => ({
          label: [place.city, place.region, place.country].filter(Boolean).join(', '),
          value: place,
        }))
    })
  } catch {
    placesFailed.value = true
    abort()
  }
}

function addPlace(option: PlaceOption | null) {
  if (!option) return
  const { lat, lon, country } = option.value
  if (lat === null || lon === null) return
  if (props.modelValue.locations.some((place) => place.label === option.label)) return
  patch({
    locations: [...props.modelValue.locations, { label: option.label, lat, lon, radius_km: DEFAULT_RADIUS_KM, country }],
  })
}

function setRadius(index: number, value: string | number | null) {
  const radius = Number(value)
  if (!(radius > 0)) return
  patch({
    locations: props.modelValue.locations.map((place, i) => (i === index ? { ...place, radius_km: radius } : place)),
  })
}

function removePlace(index: number) {
  patch({ locations: props.modelValue.locations.filter((_, i) => i !== index) })
}

const total = ref(0)
const previewLoading = ref(true)
const capped = ref(false)
const previewFailed = ref(false)
let previewTimer: ReturnType<typeof setTimeout> | undefined
let previewRequest = 0

async function runPreview() {
  const current = ++previewRequest
  previewLoading.value = true
  previewFailed.value = false
  try {
    const preview = await api.previewSearch(props.modelValue)
    // A slow response for older filters must not overwrite a newer count.
    if (current === previewRequest) {
      total.value = preview.total
      capped.value = preview.capped === true
    }
  } catch {
    if (current === previewRequest) previewFailed.value = true
  } finally {
    if (current === previewRequest) previewLoading.value = false
  }
}

watch(
  () => JSON.stringify(props.modelValue),
  () => {
    clearTimeout(previewTimer)
    previewTimer = setTimeout(runPreview, PREVIEW_DEBOUNCE_MS)
  },
)

onMounted(() => {
  loadSkills()
  runPreview()
})

onUnmounted(() => clearTimeout(previewTimer))
</script>
