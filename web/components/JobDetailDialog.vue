<template>
  <DialogShell
    :model-value="open"
    :title="dialogTitle"
    :subtitle="dialogSubtitle"
    width="640px"
    @update:model-value="onModelUpdate"
    @close="onDialogClose"
  >
    <div data-testid="job-detail-dialog">
      <template v-if="posting">
        <q-banner v-if="isClosed" dense class="bg-grey-3 q-mb-md" data-testid="job-closed-banner">
          This posting has closed.
        </q-banner>

        <div class="row items-center q-gutter-sm q-mb-md" data-testid="job-fit">
          <div data-testid="job-fit-score">
            <StatusChip kind="fit" :value="posting.fit_score" />
          </div>
          <span class="text-grey-8" data-testid="job-fit-reason">{{ posting.fit_reason ?? '—' }}</span>
        </div>

        <div class="q-gutter-xs q-mb-md" data-testid="job-details">
          <div>
            Company:
            <q-btn
              v-if="posting.company_id > 0"
              flat
              dense
              no-caps
              color="primary"
              :label="posting.company_name || '—'"
              data-testid="posting-company"
              @click="profileOpen = true"
            />
            <span v-else>{{ posting.company_name || '—' }}</span>
          </div>
          <div>Job board: {{ humanize(posting.ats_kind) }}</div>
          <div>Compensation: {{ payText }}</div>
          <div>Seniority: {{ humanize(posting.seniority) }}</div>
          <div>Remote: {{ posting.remote === null ? '—' : posting.remote ? 'Yes' : 'No' }}</div>
          <div>Posted: {{ formatDate(posting.posted_at) }}</div>
          <div>First seen: {{ formatDate(posting.first_seen) }} · {{ relativeTime(posting.first_seen) }}</div>
        </div>

        <div v-if="posting.skills.length" class="q-mb-md" data-testid="job-skills">
          <q-chip v-for="skill in posting.skills" :key="skill" dense :label="skill" />
        </div>

        <div class="q-mb-md" data-testid="job-description">
          <q-skeleton v-if="descriptionLoading" type="text" data-testid="job-description-loading" />
          <q-banner v-else-if="descriptionError" dense class="bg-negative text-white" data-testid="job-description-error">
            {{ descriptionError }}
            <template #action>
              <q-btn flat no-caps label="Retry" data-testid="job-description-retry" @click="loadDescription" />
            </template>
          </q-banner>
          <!-- Interpolation only: the description comes from a third-party job board. -->
          <div v-else-if="description" style="white-space: pre-wrap; overflow-wrap: anywhere">{{ description }}</div>
          <div v-else class="text-grey-8">No description available.</div>
        </div>

        <q-banner v-if="createdApplication" dense class="bg-positive text-white q-mb-md" data-testid="job-application-created">
          Application created.
        </q-banner>

        <q-banner v-if="submitError" dense class="bg-negative text-white" data-testid="job-start-application-error">
          {{ submitError }}
        </q-banner>

        <JobCompanyProfileDialog
          v-model="profileOpen"
          :company-id="posting.company_id > 0 ? posting.company_id : null"
        />
      </template>
    </div>

    <template #actions>
      <q-btn
        v-if="posting"
        flat
        no-caps
        label="Open posting"
        :href="posting.apply_url"
        target="_blank"
        rel="noopener noreferrer"
        data-testid="job-apply-link"
      />
      <q-btn
        v-if="posting && !createdApplication"
        unelevated
        no-caps
        color="primary"
        :loading="submitting"
        :disable="submitting"
        label="Start application"
        data-testid="job-start-application"
        @click="startApplication"
      />
      <q-btn flat no-caps label="Close" data-testid="job-detail-close" @click="close" />
    </template>
  </DialogShell>
</template>

<script setup lang="ts">
import { useJobsApi } from '~/composables/useJobsApi'
import type { ApplicationOut, PostingOut } from '~/composables/useJobsApi'
import JobCompanyProfileDialog from '~/components/JobCompanyProfileDialog.vue'
import DialogShell from '~/components/ui/DialogShell.vue'
import StatusChip from '~/components/ui/StatusChip.vue'

const props = defineProps<{
  open: boolean
  posting: PostingOut | null
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  closed: []
  applicationCreated: [application: ApplicationOut]
}>()

const api = useJobsApi()

const profileOpen = ref(false)
// Another posting, or a closed detail dialog, must not leave a profile open over it.
watch([() => props.open, () => props.posting?.id], () => {
  profileOpen.value = false
})

const submitting = ref(false)
const submitError = ref<string | null>(null)
const createdApplication = ref<ApplicationOut | null>(null)

const description = ref<string | null>(null)
const descriptionLoading = ref(false)
const descriptionError = ref<string | null>(null)
let descriptionRequest = 0

// The source's own wording wins because it can carry the pay period; the parsed bounds are the fallback.
const payText = computed(() => {
  const posting = props.posting
  if (!posting) return '—'
  if (posting.comp_text) return posting.comp_text
  const bounds = [...new Set([posting.salary_min, posting.salary_max])].filter((n) => n !== null)
  if (bounds.length === 0) return '—'
  const range = bounds.map((n) => formatNumber(n)).join(' - ')
  const prefix = posting.salary_min === null ? 'Up to ' : posting.salary_max === null ? 'From ' : ''
  return `${prefix}${posting.salary_currency ? `${posting.salary_currency} ` : ''}${range}`
})

/**
 * Fetches the displayed posting's description, which list rows do not carry.
 * @returns Nothing; failures are surfaced in `descriptionError`.
 */
async function loadDescription() {
  const id = props.posting?.id
  // A slow response for a previously opened posting must not overwrite the current one.
  const current = ++descriptionRequest
  description.value = null
  descriptionError.value = null
  if (!props.open || id === undefined) return
  descriptionLoading.value = true
  try {
    const detail = await api.getPosting(id)
    if (current === descriptionRequest) description.value = detail.description_text
  } catch (err) {
    if (current === descriptionRequest) descriptionError.value = errorText(err, 'Could not load the description')
  } finally {
    if (current === descriptionRequest) descriptionLoading.value = false
  }
}

watch([() => props.open, () => props.posting?.id], () => void loadDescription(), { immediate: true })

const isClosed = computed(() => props.posting?.closed_at != null)

const dialogTitle = computed(() => props.posting?.title ?? 'Job posting')
const dialogSubtitle = computed(() => {
  const posting = props.posting
  if (!posting) return undefined
  return `${posting.company_name || '—'} · ${posting.location || '—'}`
})

/**
 * Creates an application for the currently displayed posting via POST /jobs/applications.
 * @returns Nothing; on success stores the created application and emits `applicationCreated`,
 *   on failure surfaces the message in `submitError`.
 */
async function startApplication() {
  if (!props.posting) return
  submitting.value = true
  submitError.value = null
  try {
    const application = await api.createApplication({ posting_id: props.posting.id })
    createdApplication.value = application
    emit('applicationCreated', application)
  } catch (err) {
    submitError.value = errorText(err)
  } finally {
    submitting.value = false
  }
}

function close() {
  emit('update:open', false)
  emit('closed')
}

function onModelUpdate(value: boolean) {
  emit('update:open', value)
}

function onDialogClose() {
  emit('closed')
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      submitError.value = null
      createdApplication.value = null
    }
  },
)
</script>
