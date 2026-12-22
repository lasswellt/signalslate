import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { mountSuspended } from '@nuxt/test-utils/runtime'
import JobSearchFilterForm from '~/components/JobSearchFilterForm.vue'
import SearchesPage from '~/pages/jobs/searches.vue'
import type { JobSearchFilters } from '~/composables/useJobSearchApi'

function filters(overrides: Partial<JobSearchFilters> = {}): JobSearchFilters {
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
    ...overrides,
  }
}

let previews: JobSearchFilters[]
let wrapper: VueWrapper | undefined

beforeEach(() => {
  previews = []
  vi.stubGlobal('$fetch', async (url: string, options: { body?: string | object } = {}) => {
    const path = new URL(url).pathname
    if (path === '/api/jobs/searches') {
      // Saved before the company filters existed, so its filters carry none of them.
      return [{ id: 1, name: 'Old search', filters: { title_any: ['engineer'] }, enabled: true, notify: false,
        match_count: 0, unseen_count: 0 }]
    }
    if (path.endsWith('/results')) return { items: [], total: 0, page: 1, page_size: 25 }
    if (path === '/api/jobs/catalog') return { kinds: [], last_imported_at: null }
    if (path === '/api/jobs/skills') return [{ name: 'Python', category: 'language' }]
    if (path === '/api/jobs/places') {
      return [{ city: 'Berlin', region: null, country: 'DE', lat: 52.5, lon: 13.4, geoname_id: 1 }]
    }
    if (path === '/api/jobs/searches/preview') {
      const body = (typeof options.body === 'string' ? JSON.parse(options.body) : options.body) as JobSearchFilters
      previews.push(body)
      return { items: [], total: body.title_any.length ? 3 : 12, capped: body.yc_only === true }
    }
    throw new Error(`unexpected request: ${path}`)
  })
})

afterEach(() => {
  wrapper?.unmount()
  vi.unstubAllGlobals()
})

// Stands in for the parent's v-model so the component sees its own updates.
async function mountForm(initial = filters()) {
  const updates: JobSearchFilters[] = []
  const mounted = await mountSuspended(JobSearchFilterForm, {
    props: {
      modelValue: initial,
      'onUpdate:modelValue': (value: JobSearchFilters) => {
        updates.push(value)
        void mounted.setProps({ modelValue: value })
      },
    },
  })
  wrapper = mounted
  await flushPromises()
  return { mounted, updates }
}

function select(mounted: VueWrapper, testid: string) {
  const found = mounted
    .findAllComponents({ name: 'QSelect' })
    .find((c) => c.attributes('data-testid') === testid || c.find(`[data-testid="${testid}"]`).exists())
  if (!found) throw new Error(`no select ${testid}`)
  return found
}

describe('JobSearchFilterForm', () => {
  it('emits updated filters when a title term is added', async () => {
    const { mounted, updates } = await mountForm()
    const input = select(mounted, 'job-search-title-any').find('input')
    await input.setValue('  Platform Engineer  ')
    await input.trigger('keydown', { key: 'Enter', keyCode: 13 })
    await flushPromises()
    expect(updates.at(-1)?.title_any).toEqual(['Platform Engineer'])
  })

  it('adds a place with a radius', async () => {
    const { mounted, updates } = await mountForm()
    const picker = select(mounted, 'job-search-place-picker')
    picker.vm.$emit('filter', 'Ber', (apply: () => void) => apply(), () => {})
    await flushPromises()
    const options = picker.props('options') as unknown[]
    picker.vm.$emit('update:modelValue', options[0])
    await flushPromises()
    expect(updates.at(-1)?.locations).toEqual([
      { label: 'Berlin, DE', lat: 52.5, lon: 13.4, radius_km: 50, country: 'DE' },
    ])

    await mounted.find('[data-testid="job-search-radius-0"]').setValue('25')
    await flushPromises()
    expect(updates.at(-1)?.locations[0]?.radius_km).toBe(25)
  })

  it('toggles workplace types', async () => {
    const { mounted, updates } = await mountForm()
    await mounted.find('[data-testid="job-search-workplace-remote"]').trigger('click')
    await flushPromises()
    expect(updates.at(-1)?.workplace).toEqual(['remote'])
    await mounted.find('[data-testid="job-search-workplace-remote"]').trigger('click')
    await flushPromises()
    expect(updates.at(-1)?.workplace).toEqual([])
  })

  it('shows the live match count', async () => {
    const { mounted } = await mountForm()
    const count = () => mounted.find('[data-testid="job-search-match-count"]').text()
    await vi.waitFor(() => expect(count()).toContain('12 matching jobs'))

    await mounted.setProps({ modelValue: filters({ title_any: ['engineer'] }) })
    expect(previews).toHaveLength(1) // debounced, not sent per change
    await vi.waitFor(() => expect(count()).toContain('3 matching jobs'))
    expect(previews.at(-1)?.title_any).toEqual(['engineer'])
  })

  async function addChip(mounted: VueWrapper, testid: string, text: string) {
    const input = select(mounted, testid).find('input')
    await input.setValue(text)
    await input.trigger('keydown', { key: 'Enter', keyCode: 13 })
    await flushPromises()
  }

  async function choose(mounted: VueWrapper, testid: string, value: unknown) {
    select(mounted, testid).vm.$emit('update:modelValue', value)
    await flushPromises()
  }

  async function type(mounted: VueWrapper, testid: string, value: string) {
    await mounted.find(`[data-testid="${testid}"]`).setValue(value)
    await flushPromises()
  }

  it.each([
    ['filter-industries', 'industries_any', 'Fintech', ['Fintech']],
    ['filter-countries', 'countries', ' de ', ['DE']],
  ] as const)('round-trips the %s chips', async (testid, key, text, expected) => {
    const { mounted, updates } = await mountForm()
    await addChip(mounted, testid, text)
    expect(updates.at(-1)?.[key]).toEqual(expected)
  })

  it.each([
    ['filter-employment', 'employment_types', ['Full-time', 'Contract']],
    ['filter-ats', 'ats_kinds', ['greenhouse', 'workday']],
  ] as const)('round-trips the %s selection', async (testid, key, value) => {
    const { mounted, updates } = await mountForm()
    await choose(mounted, testid, value)
    expect(updates.at(-1)?.[key]).toEqual(value)
    await choose(mounted, testid, null)
    expect(updates.at(-1)?.[key]).toEqual([])
  })

  it('maps ownership to company_public', async () => {
    const { mounted, updates } = await mountForm()
    for (const [value, expected] of [['public', true], ['private', false], ['any', null]] as const) {
      await choose(mounted, 'filter-public', value)
      expect(updates.at(-1)?.company_public).toBe(expected)
    }
  })

  it.each([
    ['filter-headcount-min', 'headcount_min', '10'],
    ['filter-headcount-max', 'headcount_max', '500'],
    ['filter-founded-after', 'founded_after', '2015'],
    ['filter-min-fit', 'min_fit_score', '75'],
  ] as const)('round-trips the %s number', async (testid, key, text) => {
    const { mounted, updates } = await mountForm()
    await type(mounted, testid, text)
    expect(updates.at(-1)?.[key]).toBe(Number(text))
    await type(mounted, testid, '')
    expect(updates.at(-1)?.[key]).toBeNull()
  })

  it('holds back an inverted headcount range until it is fixed', async () => {
    const { mounted, updates } = await mountForm(filters({ headcount_min: 100 }))
    await type(mounted, 'filter-headcount-max', '50')
    expect(mounted.find('[data-testid="filter-headcount-error"]').exists()).toBe(true)
    expect(updates).toEqual([])

    await type(mounted, 'filter-headcount-min', '20')
    expect(mounted.find('[data-testid="filter-headcount-error"]').exists()).toBe(false)
    expect(updates.at(-1)).toMatchObject({ headcount_min: 20, headcount_max: 50 })
  })

  it('keeps an inverted headcount range on screen while another filter changes', async () => {
    const { mounted } = await mountForm(filters({ headcount_min: 100 }))
    await type(mounted, 'filter-headcount-max', '50')
    await mounted.setProps({ modelValue: filters({ headcount_min: 100, yc_only: true }) })
    await flushPromises()
    expect(mounted.find('[data-testid="filter-headcount-error"]').exists()).toBe(true)
  })

  it('says when only the newest postings were counted', async () => {
    const { mounted } = await mountForm(filters({ yc_only: true }))
    await vi.waitFor(() => expect(mounted.find('[data-testid="job-search-match-capped"]').exists()).toBe(true))
  })

  it('round-trips the company toggles', async () => {
    const { mounted, updates } = await mountForm()
    await mounted.find('[data-testid="filter-yc"]').trigger('click')
    await flushPromises()
    expect(updates.at(-1)?.yc_only).toBe(true)
    await mounted.find('[data-testid="filter-unknown-company"]').trigger('click')
    await flushPromises()
    expect(updates.at(-1)?.include_unknown_company).toBe(false)
  })

  it('shows the defaults when a saved search lacks the new keys', async () => {
    const mounted = await mountSuspended(SearchesPage, { attachTo: document.body })
    wrapper = mounted
    await flushPromises()
    document.body.querySelector<HTMLElement>('[data-testid="search-edit-1"]')?.click()
    await flushPromises()
    expect(mounted.findComponent(JobSearchFilterForm).props('modelValue')).toEqual(filters({ title_any: ['engineer'] }))
  })
})
