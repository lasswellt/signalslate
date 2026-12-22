import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { mountSuspended } from '@nuxt/test-utils/runtime'
import JobCompanyProfileDialog from '~/components/JobCompanyProfileDialog.vue'
import type { JobCompanyProfile } from '~/composables/useJobCompanyApi'

function profile(overrides: Partial<JobCompanyProfile> = {}): JobCompanyProfile {
  const claim = { source_url: null, as_of: null, fetched_at: '2026-09-20T00:00:00Z' }
  return {
    company: { id: 5, name: 'Acme Corp', domain: 'acme.example', source: 'manual', status: 'active' },
    match: { method: 'domain', wikidata_id: 'Q1' },
    refreshed_at: '2026-09-20T00:00:00Z',
    fields: {
      headcount: {
        ...claim,
        value: 1200,
        source: 'wikidata',
        source_url: 'https://www.wikidata.org/wiki/Q1',
        as_of: '2024-01-01T00:00:00Z',
        alternatives: [{ ...claim, value: 900, source: 'yc' }],
      },
      is_public: { ...claim, value: true, source: 'wikidata', alternatives: [] },
      ticker: { ...claim, value: 'ACME', source: 'wikidata', alternatives: [] },
      open_postings: { ...claim, value: 7, source: 'postings', alternatives: [] },
      hiring_trend: {
        ...claim,
        value: { current: 7, previous: 4, previous_week: '2026-08-31', delta: 3 },
        source: 'postings',
        alternatives: [],
      },
      stale_share: { ...claim, value: 0.25, source: 'postings', alternatives: [] },
      top_skills: { ...claim, value: [{ name: 'Python', count: 3 }], source: 'postings', alternatives: [] },
    },
    news: [],
    stats: [],
    ...overrides,
  }
}

let current: JobCompanyProfile
let failure: Error | null
let calls: Array<{ method: string; path: string; body?: unknown }>
let mounted: Array<VueWrapper<unknown>> = []

const $ = <T extends Element = HTMLElement>(testid: string) =>
  document.body.querySelector<T>(`[data-testid="${testid}"]`)

async function click(testid: string) {
  const el = $(testid)
  if (!el) throw new Error(`no element ${testid}`)
  el.click()
  await flushPromises()
}

async function type(testid: string, value: string) {
  const input = $<HTMLInputElement>(testid)!
  input.value = value
  input.dispatchEvent(new Event('input'))
  await flushPromises()
}

async function mountDialog() {
  const wrapper = await mountSuspended(JobCompanyProfileDialog, { props: { companyId: 5, modelValue: true } })
  mounted.push(wrapper as VueWrapper<unknown>)
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  current = profile()
  failure = null
  calls = []
  vi.stubGlobal('$fetch', async (url: string, options: { method?: string; body?: string } = {}) => {
    calls.push({
      method: options.method ?? 'GET',
      path: new URL(url).pathname,
      body: options.body ? JSON.parse(options.body) : undefined,
    })
    if (failure) throw failure
    return current
  })
})

afterEach(() => {
  for (const wrapper of mounted) wrapper.unmount()
  mounted = []
  vi.unstubAllGlobals()
})

describe('company profile', () => {
  it('shows facts with sources, alternatives and hiring stats', async () => {
    await mountDialog()
    const facts = $('company-facts')?.textContent
    expect(facts).toContain('Employees: 1,200 (as of 2024)')
    expect(facts).toContain('Wikidata')
    expect(facts).toContain('900')
    expect(facts).toContain('YC directory')
    expect(facts).toContain('Public: Yes (ACME)')
    expect($('company-hiring')?.textContent).toContain('+3 since the week of')
    expect($('company-hiring')?.textContent).toContain('25%')
    expect($('company-skills')?.textContent).toContain('Python')
    expect($('company-name-warning')).toBeNull()
  })

  it('shows the empty state and when it was never looked up', async () => {
    current = profile({ fields: {}, refreshed_at: null })
    await mountDialog()
    expect($('empty-state')?.textContent).toContain('No profile data yet. Refresh to look this company up.')
    expect($('company-refreshed')?.textContent).toContain('Not looked up yet')
  })

  it('shows a load error and retries', async () => {
    failure = new Error('down')
    await mountDialog()
    expect($('load-error')).not.toBeNull()
    failure = null
    await click('retry')
    expect($('company-facts')).not.toBeNull()
  })

  it('refreshes and emits changed', async () => {
    const wrapper = await mountDialog()
    await click('company-refresh')
    expect(calls.at(-1)).toMatchObject({ method: 'POST', path: '/api/jobs/companies/5/profile/refresh' })
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it('shows the name-match warning', async () => {
    current = profile({ match: { method: 'name', wikidata_id: 'Q1' } })
    await mountDialog()
    expect($('company-name-warning')?.textContent).toContain('Matched by name only.')
  })

  it('says so when a lookup found nothing', async () => {
    current = profile({ fields: {}, refreshed_at: null, looked_up: true, match: { method: null, wikidata_id: null } })
    await mountDialog()
    expect($('company-refreshed')?.textContent).toContain('No matching company record was found')
    expect($('company-remove-match')).toBeNull()
  })

  it('removes a match that was not made by name', async () => {
    await mountDialog()
    current = profile({ match: { method: 'none', wikidata_id: null } })
    await click('company-remove-match')
    expect(calls.at(-1)?.body).toEqual({ wikidata_id: null })
    expect($('company-remove-match')).toBeNull()
  })

  it('removes the match', async () => {
    current = profile({ match: { method: 'name', wikidata_id: 'Q1' } })
    const wrapper = await mountDialog()
    current = profile({ match: { method: 'none', wikidata_id: null } })
    await click('company-not-this')
    expect(calls.at(-1)).toEqual({
      method: 'PUT',
      path: '/api/jobs/companies/5/profile/match',
      body: { wikidata_id: null },
    })
    expect($('company-name-warning')).toBeNull()
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it('sets a wikidata id', async () => {
    await mountDialog()
    await type('company-wikidata-id', 'acme')
    await click('company-set-match')
    expect(calls).toHaveLength(1)

    await type('company-wikidata-id', ' Q95 ')
    await click('company-set-match')
    expect(calls.at(-1)).toMatchObject({ method: 'PUT', body: { wikidata_id: 'Q95' } })
  })

  it('renders only http links', async () => {
    const item = { source: 'hn', published_at: null, points: null }
    current = profile({
      company: { ...profile().company, domain: 'javascript://alert(1)' },
      news: [
        { ...item, title: 'Good', url: 'https://news.example/a', discussion_url: 'javascript:alert(2)' },
        { ...item, title: '<b>Bad</b>', url: 'data:text/html,x', discussion_url: null },
      ],
    })
    await mountDialog()

    const links = [...$('company-profile-dialog')!.querySelectorAll('a')]
    expect(links.map((a) => a.getAttribute('href')).sort()).toEqual([
      'https://news.example/a',
      'https://www.wikidata.org/wiki/Q1',
    ])
    for (const link of links) {
      expect(link.getAttribute('target')).toBe('_blank')
      expect(link.getAttribute('rel')).toBe('noopener noreferrer')
    }
    expect($('company-news')?.textContent).toContain('<b>Bad</b>')
  })
})
