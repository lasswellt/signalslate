import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { mountSuspended } from '@nuxt/test-utils/runtime'
import JobSearchFilterForm from '~/components/JobSearchFilterForm.vue'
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
    ...overrides,
  }
}

let previews: JobSearchFilters[]
let wrapper: VueWrapper | undefined

beforeEach(() => {
  previews = []
  vi.stubGlobal('$fetch', async (url: string, options: { body?: string | object } = {}) => {
    const path = new URL(url).pathname
    if (path === '/api/jobs/skills') return [{ name: 'Python', category: 'language' }]
    if (path === '/api/jobs/places') {
      return [{ city: 'Berlin', region: null, country: 'DE', lat: 52.5, lon: 13.4, geoname_id: 1 }]
    }
    if (path === '/api/jobs/searches/preview') {
      const body = (typeof options.body === 'string' ? JSON.parse(options.body) : options.body) as JobSearchFilters
      previews.push(body)
      return { items: [], total: body.title_any.length ? 3 : 12 }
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
})
