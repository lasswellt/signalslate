import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import type { Component } from 'vue'
import { flushPromises } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { mountSuspended } from '@nuxt/test-utils/runtime'
import { QLayout, QPageContainer } from 'quasar'
import JobsPage from '~/pages/jobs.vue'
import SearchesPage from '~/pages/jobs/searches.vue'
import type { JobSearchResult, JobSearchSaved } from '~/composables/useJobSearchApi'

function saved(overrides: Partial<JobSearchSaved> = {}): JobSearchSaved {
  return {
    id: 1,
    name: 'Platform roles',
    filters: {} as JobSearchSaved['filters'],
    enabled: true,
    notify: false,
    created_at: null,
    updated_at: null,
    last_run_at: null,
    match_count: 60,
    unseen_count: 4,
    ...overrides,
  }
}

function result(overrides: Partial<JobSearchResult> = {}): JobSearchResult {
  return {
    id: 11,
    title: 'Staff Engineer',
    company_name: 'Acme Corp',
    ats_kind: 'greenhouse',
    location: 'Remote',
    remote: true,
    workplace_type: null,
    employment_type: null,
    seniority: null,
    department: null,
    country: null,
    city: null,
    comp_text: null,
    salary_min: null,
    salary_max: null,
    salary_currency: null,
    salary_period: null,
    skills: [],
    apply_url: 'https://boards.example.com/jobs/11',
    posted_at: null,
    first_seen: null,
    fit_score: 70,
    fit_reason: null,
    first_matched_at: null,
    seen_at: null,
    ...overrides,
  }
}

interface Call {
  method: string
  path: string
  params?: Record<string, unknown>
  body?: Record<string, unknown>
}

let calls: Call[]
let searches: JobSearchSaved[]
let results: JobSearchResult[]
let total: number
let mounted: VueWrapper<unknown>[]

beforeEach(() => {
  calls = []
  searches = []
  results = []
  total = 0
  mounted = []
  vi.stubGlobal(
    '$fetch',
    async (url: string, options: { method?: string; body?: string; params?: Record<string, unknown> } = {}) => {
      const path = new URL(url).pathname
      const method = options.method ?? 'GET'
      const body = options.body ? (JSON.parse(options.body) as Record<string, unknown>) : undefined
      calls.push({ method, path, params: options.params, body })
      if (path === '/api/jobs/skills') return []
      if (path === '/api/jobs/searches/preview') return { items: [], total: 0 }
      if (path === '/api/jobs/searches') {
        if (method === 'GET') return searches
        const created = saved({ id: 9, name: body?.name as string, match_count: 0, unseen_count: 0 })
        searches = [...searches, created]
        return created
      }
      if (/\/results$/.test(path)) return { items: results, total, page: options.params?.page, page_size: 25 }
      if (/\/seen$/.test(path)) {
        const ids = body?.posting_ids as number[] | undefined
        results = results.map((r) => (!ids || ids.includes(r.id) ? { ...r, seen_at: '2026-12-01T00:00:00Z' } : r))
        const unseen = results.filter((r) => !r.seen_at).length
        searches = searches.map((s) => ({ ...s, unseen_count: unseen }))
        return { marked: 1 }
      }
      if (path === '/api/jobs/postings/11') {
        return { ...result(), last_seen: '2026-12-01T00:00:00Z', closed_at: null, description_text: 'Build things.' }
      }
      throw new Error(`unexpected ${method} ${path}`)
    },
  )
})

afterEach(() => {
  for (const wrapper of mounted) wrapper.unmount()
  vi.unstubAllGlobals()
})

async function mount(component: Component) {
  const harness = defineComponent({
    render: () => h(QLayout, null, () => h(QPageContainer, null, () => h(component))),
  })
  const wrapper = await mountSuspended(harness, { attachTo: document.body })
  mounted.push(wrapper as VueWrapper<unknown>)
  await flushPromises()
}

const $ = <T extends Element = HTMLElement>(testid: string) => document.body.querySelector<T>(`[data-testid="${testid}"]`)

async function click(testid: string) {
  const el = $(testid)
  if (!el) throw new Error(`no element ${testid}`)
  el.click()
  await flushPromises()
}

const lastResults = () => calls.filter((c) => c.path.endsWith('/results')).at(-1)

describe('jobs searches page', () => {
  it('lists saved searches with unseen counts', async () => {
    searches = [saved(), saved({ id: 2, name: 'Quiet one', unseen_count: 0 })]
    results = [result()]
    total = 1
    await mount(SearchesPage)

    expect($('search-item-1')?.textContent).toContain('Platform roles')
    expect($('search-unseen-1')?.textContent).toContain('4 new')
    expect($('search-item-2')?.textContent).toContain('Quiet one')
    expect($('search-unseen-2')).toBeNull()
    expect($('result-row-11')?.textContent).toContain('Staff Engineer')
  })

  it('creates a search from the dialog', async () => {
    await mount(SearchesPage)
    await click('search-new-empty')

    const name = $<HTMLInputElement>('search-name')
    if (!name) throw new Error('no name input')
    name.value = '  Data jobs '
    name.dispatchEvent(new Event('input'))
    await flushPromises()
    await click('search-save')

    const post = calls.find((c) => c.method === 'POST' && c.path === '/api/jobs/searches')
    expect(post?.body).toMatchObject({ name: 'Data jobs', enabled: true, notify: false })
    expect(post?.body?.filters).toMatchObject({ include_unknown_salary: true, salary_currency: 'USD' })
    expect($('search-item-9')?.textContent).toContain('Data jobs')
    expect(lastResults()?.path).toBe('/api/jobs/searches/9/results')
  })

  it('pages through results', async () => {
    searches = [saved()]
    results = [result()]
    total = 60
    await mount(SearchesPage)

    expect($('results-page-label')?.textContent).toContain('Page 1 of 3')
    expect(lastResults()?.params).toMatchObject({ page: 1, page_size: 25, sort: 'posted' })

    await click('results-page-next')
    expect($('results-page-label')?.textContent).toContain('Page 2 of 3')
    expect(lastResults()?.params).toMatchObject({ page: 2 })
  })

  it('marks results seen', async () => {
    searches = [saved({ unseen_count: 2 })]
    results = [result(), result({ id: 12, title: 'Other' })]
    total = 2
    await mount(SearchesPage)

    await click('result-seen-11')
    const posts = () => calls.filter((c) => c.path === '/api/jobs/searches/1/seen')
    expect(posts()[0]?.body).toEqual({ posting_ids: [11] })
    expect($('result-seen-11')).toBeNull()
    expect($('search-unseen-1')?.textContent).toContain('1 new')

    await click('results-mark-all')
    expect(posts()[1]?.body).toBeUndefined()
    expect($('search-unseen-1')).toBeNull()
  })

  it('shows the empty state', async () => {
    await mount(SearchesPage)

    const text = $('searches-empty')?.textContent ?? ''
    expect(text).toContain('companies you follow')
    expect(text).toContain('catalog')
  })

  it('opens the posting detail from a result row', async () => {
    searches = [saved()]
    results = [result()]
    total = 1
    await mount(SearchesPage)

    await click('result-row-11')

    expect($('job-detail-dialog')?.textContent).toContain('Build things.')
    expect($('job-start-application')).not.toBeNull()
  })

  it('has a Searches tab after Postings', async () => {
    await mount(JobsPage)

    expect($<HTMLAnchorElement>('tab-searches')?.getAttribute('href')).toBe('/jobs/searches')
    expect($('tab-postings')?.nextElementSibling).toBe($('tab-searches'))
  })
})
