import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { mountSuspended } from '@nuxt/test-utils/runtime'
import JobCatalogCard from '~/components/JobCatalogCard.vue'

let calls: string[]
let importStatus: number
let total: number
let wrapper: VueWrapper<unknown> | null

beforeEach(() => {
  calls = []
  importStatus = 200
  total = 1200
  wrapper = null
  vi.stubGlobal('$fetch', async (url: string, options: { method?: string } = {}) => {
    const call = `${options.method ?? 'GET'} ${new URL(url).pathname}`
    calls.push(call)
    if (call === 'GET /api/jobs/catalog') {
      return {
        kinds: [{ ats_kind: 'greenhouse', total, swept: 30, promoted: 7, dead: 2 }],
        last_imported_at: '2026-12-01T12:00:00Z',
      }
    }
    if (call === 'POST /api/jobs/catalog/import') {
      total = 1500
      if (importStatus === 504) {
        throw { status: 504, data: { detail: { code: 'catalog_import_timeout', message: 'Import is still running' } } }
      }
      return { added: 300, updated: 4, skipped: 1, failed_kinds: ['lever'] }
    }
    throw new Error(`unexpected ${call}`)
  })
})

afterEach(() => {
  wrapper?.unmount()
  vi.unstubAllGlobals()
})

async function mount() {
  const mounted = await mountSuspended(JobCatalogCard)
  wrapper = mounted as VueWrapper<unknown>
  await flushPromises()
  return mounted
}

describe('JobCatalogCard', () => {
  it('shows catalog counts per ATS', async () => {
    const card = await mount()

    const cells = card.findAll('[data-testid="catalog-kind-greenhouse"] td').map((td) => td.text())
    expect(cells).toEqual(['greenhouse', '1,200', '30', '7', '2'])
    expect(card.find('[data-testid="catalog-last-import"]').text()).toContain('2026')
    expect(card.text()).toContain('kalil0321/ats-scrapers')
  })

  it('imports the catalog on click', async () => {
    const card = await mount()

    await card.find('[data-testid="catalog-import"]').trigger('click')
    await flushPromises()

    expect(calls).toContain('POST /api/jobs/catalog/import')
    expect(card.find('[data-testid="catalog-status"]').text()).toContain('300 added')
    expect(card.find('[data-testid="catalog-status"]').text()).toContain('Failed: lever')
    expect(card.find('[data-testid="catalog-kind-greenhouse"]').text()).toContain('1,500')
  })

  it('treats a 504 as still importing and re-reads the catalog', async () => {
    importStatus = 504
    const card = await mount()

    await card.find('[data-testid="catalog-import"]').trigger('click')
    await flushPromises()

    expect(card.find('[data-testid="catalog-status"]').text()).toContain('Still importing')
    expect(card.find('[data-testid="catalog-import-error"]').exists()).toBe(false)
    expect(calls.filter((c) => c === 'GET /api/jobs/catalog')).toHaveLength(2)
  })
})
