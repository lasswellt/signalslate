<template>
  <DialogShell
    :model-value="modelValue"
    :title="profile?.company.name ?? 'Company profile'"
    width="640px"
    @update:model-value="(value: boolean) => emit('update:modelValue', value)"
  >
    <div data-testid="company-profile-dialog">
      <AsyncState :loading="loading" :error="loadError" @retry="load">
        <template v-if="profile">
          <div class="q-mb-md">
            <a
              v-if="domainUrl"
              :href="domainUrl"
              target="_blank"
              rel="noopener noreferrer"
              class="company-link"
              data-testid="company-domain"
            >{{ profile.company.domain }}</a>
            <div v-else-if="profile.company.domain">{{ profile.company.domain }}</div>
            <div v-if="description" data-testid="company-description">{{ description }}</div>
            <div class="text-caption text-grey-7" data-testid="company-refreshed">
              {{ refreshedText }}
            </div>
          </div>

          <q-banner v-if="profile.match.method === 'name'" dense class="bg-warning text-white q-mb-md" data-testid="company-name-warning">
            <template #avatar><q-icon name="warning" /></template>
            Matched by name only. Check that this is the right company.
            <template #action>
              <q-btn
                flat
                no-caps
                label="Not this company"
                :loading="busy === 'remove'"
                :disable="busy !== null"
                data-testid="company-not-this"
                @click="removeMatch"
              />
            </template>
          </q-banner>

          <q-banner v-if="actionError" dense class="bg-negative text-white q-mb-md" data-testid="company-action-error">
            {{ actionError }}
          </q-banner>

          <EmptyState v-if="isEmpty" icon="domain" title="No profile data yet. Refresh to look this company up." />
          <template v-else>
            <section v-if="factRows.length" class="q-mb-md" data-testid="company-facts">
              <div class="text-subtitle1">Facts</div>
              <div v-for="row in factRows" :key="row.label" class="q-mb-sm">
                <div>{{ row.label }}: {{ row.text }}</div>
                <div class="text-caption text-grey-7">
                  <a v-if="row.url" :href="row.url" target="_blank" rel="noopener noreferrer" class="company-link">{{ row.source }}</a>
                  <span v-else>{{ row.source }}</span>
                </div>
                <details v-if="row.alternatives.length" class="text-caption text-grey-7">
                  <summary>Other reported values</summary>
                  <div v-for="(other, index) in row.alternatives" :key="index">
                    {{ other.text }} ·
                    <a v-if="other.url" :href="other.url" target="_blank" rel="noopener noreferrer" class="company-link">{{ other.source }}</a>
                    <span v-else>{{ other.source }}</span>
                  </div>
                </details>
              </div>
            </section>

            <section v-if="hiringRows.length" class="q-mb-md" data-testid="company-hiring">
              <div class="text-subtitle1">Hiring</div>
              <div v-for="row in hiringRows" :key="row.label">{{ row.label }}: {{ row.text }}</div>
            </section>

            <section v-if="skills.length" class="q-mb-md" data-testid="company-skills">
              <div class="text-subtitle1">Top skills</div>
              <q-chip v-for="skill in skills" :key="skill.name" dense :label="skill.name" />
            </section>

            <section v-for="list in nameLists" :key="list.title" class="q-mb-md">
              <div class="text-subtitle1">{{ list.title }}</div>
              <div v-for="item in list.items" :key="item.name">{{ item.name }} ({{ formatNumber(item.count) }})</div>
            </section>

            <section v-if="news.length" class="q-mb-md" data-testid="company-news">
              <div class="text-subtitle1">News</div>
              <div v-for="(item, index) in news" :key="index" class="q-mb-sm">
                <a v-if="item.href" :href="item.href" target="_blank" rel="noopener noreferrer" class="company-link">{{ item.title }}</a>
                <span v-else>{{ item.title }}</span>
                <div class="text-caption text-grey-7">
                  {{ item.meta }}
                  <a v-if="item.discussion" :href="item.discussion" target="_blank" rel="noopener noreferrer" class="company-link">discussion</a>
                </div>
              </div>
            </section>
          </template>

          <q-form class="row items-start no-wrap q-gutter-sm q-mb-md" @submit="setMatch">
            <q-input
              v-model="wikidataId"
              class="col"
              dense
              label="Wikidata id"
              hint="For example Q95"
              :error="idError !== null"
              :error-message="idError ?? undefined"
              data-testid="company-wikidata-id"
            />
            <q-btn
              outline
              no-caps
              type="submit"
              label="Set match"
              :loading="busy === 'set'"
              :disable="busy !== null"
              data-testid="company-set-match"
            />
            <q-btn
              v-if="profile.match.wikidata_id && profile.match.method !== 'name'"
              flat
              no-caps
              label="Remove match"
              :loading="busy === 'remove'"
              :disable="busy !== null"
              data-testid="company-remove-match"
              @click="removeMatch"
            />
          </q-form>

          <div class="text-caption text-grey-7">
            Company facts from Wikidata (CC0) and the Y Combinator directory (yc-oss). News from Hacker News.
          </div>
        </template>
      </AsyncState>
    </div>

    <template #actions>
      <q-btn
        unelevated
        no-caps
        color="primary"
        label="Refresh"
        :loading="busy === 'refresh'"
        :disable="!profile || busy !== null"
        data-testid="company-refresh"
        @click="refresh"
      />
    </template>
  </DialogShell>
</template>

<script setup lang="ts">
import { parseUtc } from '~/composables/useApi'
import { useJobCompanyApi } from '~/composables/useJobCompanyApi'
import type { JobCompanyProfile, JobCompanyProfileClaim } from '~/composables/useJobCompanyApi'
import AsyncState from '~/components/ui/AsyncState.vue'
import DialogShell from '~/components/ui/DialogShell.vue'
import EmptyState from '~/components/ui/EmptyState.vue'

const props = defineProps<{
  companyId: number | null
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  changed: []
}>()

const api = useJobCompanyApi()

const profile = ref<JobCompanyProfile | null>(null)
const loading = ref(false)
const loadError = ref<string | null>(null)
const busy = ref<'refresh' | 'remove' | 'set' | null>(null)
const actionError = ref<string | null>(null)
const wikidataId = ref('')
const idError = ref<string | null>(null)
// Bumped on every (re)load so a slow response for another company cannot overwrite this one.
let generation = 0

async function load() {
  const current = ++generation
  profile.value = null
  loadError.value = null
  actionError.value = null
  idError.value = null
  wikidataId.value = ''
  busy.value = null
  loading.value = false
  if (!props.modelValue || props.companyId === null) return
  loading.value = true
  try {
    const result = await api.getCompanyProfile(props.companyId)
    if (current === generation) profile.value = result
  } catch (err) {
    if (current === generation) loadError.value = errorText(err, 'Could not load the company profile')
  } finally {
    if (current === generation) loading.value = false
  }
}

watch([() => props.modelValue, () => props.companyId], () => void load(), { immediate: true })

async function mutate(kind: 'refresh' | 'remove' | 'set', send: (id: number) => Promise<JobCompanyProfile>) {
  const id = props.companyId
  if (id === null || busy.value !== null) return
  const current = generation
  busy.value = kind
  actionError.value = null
  try {
    const result = await send(id)
    // The server changed even if the dialog has moved on, so the parent is always told.
    emit('changed')
    if (current !== generation) return
    profile.value = result
    if (kind === 'set') wikidataId.value = ''
  } catch (err) {
    if (current === generation) actionError.value = errorText(err)
  } finally {
    if (current === generation) busy.value = null
  }
}

const refresh = () => mutate('refresh', (id) => api.refreshCompanyProfile(id))
const removeMatch = () => mutate('remove', (id) => api.setCompanyMatch(id, null))

function setMatch() {
  const value = wikidataId.value.trim()
  // Same pattern the API enforces.
  idError.value = /^Q[1-9][0-9]{0,11}$/.test(value) ? null : 'Enter Q followed by digits'
  if (idError.value === null) void mutate('set', (id) => api.setCompanyMatch(id, value))
}

/** Third-party URLs are linked only when they are plain web addresses. */
function webUrl(value: string | null | undefined): string | null {
  return value && /^https?:\/\//i.test(value) ? value : null
}

// The stored domain is usually a bare host; anything carrying its own scheme must pass webUrl.
const domainUrl = computed(() => {
  const domain = profile.value?.company.domain
  if (!domain) return null
  return /^[a-z0-9.-]+(\/\S*)?$/i.test(domain) ? `https://${domain}` : webUrl(domain)
})

const SOURCE_LABELS: Record<string, string> = {
  wikidata: 'Wikidata',
  yc: 'YC directory',
  postings: 'From postings',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

const valueOf = (name: string): unknown => profile.value?.fields[name]?.value

function textOf(value: unknown): string {
  if (Array.isArray(value)) return value.filter((part) => typeof part === 'string').join(', ')
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  return typeof value === 'string' || typeof value === 'number' ? String(value) : ''
}

const description = computed(() => textOf(valueOf('description')))

/** A date without a time of day, shown in UTC so it does not slip a day west of Greenwich. */
function formatDay(iso: string): string {
  const date = parseUtc(iso)
  if (Number.isNaN(date.getTime())) return iso
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' }).format(date)
}

interface Claim {
  text: string
  source: string
  url: string | null
}

function claimView(claim: JobCompanyProfileClaim, text: string): Claim {
  return { text, source: SOURCE_LABELS[claim.source] ?? claim.source, url: webUrl(claim.source_url) }
}

function employeesText(claim: JobCompanyProfileClaim): string {
  const count = typeof claim.value === 'number' ? formatNumber(claim.value) : textOf(claim.value)
  return claim.as_of ? `${count} (as of ${claim.as_of.slice(0, 4)})` : count
}

const factRows = computed(() => {
  const fields = profile.value?.fields ?? {}
  const rows: Array<Claim & { label: string; alternatives: Claim[] }> = []
  const add = (label: string, name: string, format = (claim: JobCompanyProfileClaim) => textOf(claim.value)) => {
    const field = fields[name]
    if (!field) return
    rows.push({
      label,
      ...claimView(field, format(field)),
      alternatives: field.alternatives.map((other) => claimView(other, format(other))),
    })
  }
  add('Industry', 'industry')
  add('Headquarters', 'hq')
  add('Founded', 'founded_year')
  add('Employees', 'headcount', employeesText)
  add('Public', 'is_public', (claim) => {
    const listing = [textOf(valueOf('ticker')), textOf(valueOf('exchange'))].filter(Boolean).join(', ')
    return listing ? `${textOf(claim.value)} (${listing})` : textOf(claim.value)
  })
  add('YC batch', 'yc_batch')
  add('YC stage', 'yc_stage')
  return rows
})

function payText(value: unknown): string {
  if (!isRecord(value) || typeof value.min !== 'number' || typeof value.max !== 'number') return ''
  const range = `${formatNumber(value.min)} - ${formatNumber(value.max)}`
  return typeof value.currency === 'string' ? `${value.currency} ${range}` : range
}

function trendText(value: unknown): string {
  if (!isRecord(value) || typeof value.delta !== 'number' || typeof value.previous_week !== 'string') return ''
  const delta = value.delta > 0 ? `+${formatNumber(value.delta)}` : formatNumber(value.delta)
  return `${delta} since the week of ${formatDay(value.previous_week)}`
}

const hiringRows = computed(() => {
  const stale = valueOf('stale_share')
  return [
    { label: 'Open jobs', text: textOf(valueOf('open_postings')) },
    { label: 'Trend', text: trendText(valueOf('hiring_trend')) },
    { label: 'Remote policy', text: textOf(valueOf('remote_policy')) },
    { label: 'Pay range', text: payText(valueOf('salary_range')) },
    { label: 'Open more than 90 days', text: typeof stale === 'number' ? `${Math.round(stale * 100)}%` : '' },
  ].filter((row) => row.text !== '')
})

function counts(name: string): Array<{ name: string; count: number }> {
  const value = valueOf(name)
  if (!Array.isArray(value)) return []
  return value.filter(
    (item): item is { name: string; count: number } =>
      isRecord(item) && typeof item.name === 'string' && typeof item.count === 'number',
  )
}

const skills = computed(() => counts('top_skills'))
const nameLists = computed(() =>
  [
    { title: 'Locations', items: counts('top_locations') },
    { title: 'Departments', items: counts('departments') },
  ].filter((list) => list.items.length > 0),
)

const news = computed(() =>
  (profile.value?.news ?? []).map((item) => ({
    title: item.title,
    href: webUrl(item.url),
    discussion: webUrl(item.discussion_url),
    meta: [
      item.published_at ? formatDay(item.published_at) : null,
      item.points === null ? null : `${formatNumber(item.points)} points`,
    ].filter(Boolean).join(' · '),
  })),
)

const refreshedText = computed(() => {
  if (profile.value?.refreshed_at) return `Refreshed ${formatDate(profile.value.refreshed_at)}`
  if (profile.value?.match.method === 'none') return 'No company record is linked.'
  return profile.value?.looked_up ? 'Looked up. No matching company record was found.' : 'Not looked up yet'
})

const isEmpty = computed(
  () => !!profile.value && Object.keys(profile.value.fields).length === 0 && profile.value.news.length === 0,
)
</script>

<style scoped lang="scss">
.company-link {
  color: var(--ss-link);
  text-decoration: underline;
  overflow-wrap: anywhere;
}
</style>
