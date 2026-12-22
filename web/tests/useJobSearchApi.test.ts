import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '~/composables/useApi'
import { useJobSearchApi } from '~/composables/useJobSearchApi'

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  fetchMock = vi.fn().mockResolvedValue({})
  vi.stubGlobal('$fetch', fetchMock)
})

function lastCall() {
  const [url, options] = fetchMock.mock.calls.at(-1)!
  return { url: url as string, ...(options as Record<string, unknown>) } as {
    url: string
    method: string
    params?: Record<string, unknown>
    headers?: Record<string, string>
    body?: string
  }
}

describe('useJobSearchApi', () => {
  const api = () => useJobSearchApi()

  it('lists saved searches', async () => {
    const rows = [{ id: 1, name: 'Remote Go' }]
    fetchMock.mockResolvedValue(rows)
    await expect(api().listSearches()).resolves.toEqual(rows)
    expect(lastCall().method).toBe('GET')
    expect(lastCall().url).toMatch(/\/api\/jobs\/searches$/)
  })

  it('creates a saved search', async () => {
    const payload = { name: 'Remote Go', filters: { title_any: ['go'] } }
    await api().createSearch(payload)
    expect(lastCall().method).toBe('POST')
    expect(lastCall().url).toMatch(/\/api\/jobs\/searches$/)
    expect(lastCall().headers?.['X-Requested-With']).toBe('signalslate')
    expect(JSON.parse(lastCall().body!)).toEqual(payload)
  })

  it('fetches a results page', async () => {
    await api().listResults(3, { page: 2, pageSize: 25, sort: 'salary', unseen: true })
    expect(lastCall().url).toMatch(/\/api\/jobs\/searches\/3\/results$/)
    expect(lastCall().params).toEqual({ page: 2, page_size: 25, sort: 'salary', unseen: true })

    await api().listResults(3)
    expect(lastCall().params).toEqual({})
  })

  it('previews filters without saving', async () => {
    await api().previewSearch({ workplace: ['remote'] })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(lastCall().method).toBe('POST')
    expect(lastCall().url).toMatch(/\/api\/jobs\/searches\/preview$/)
    expect(JSON.parse(lastCall().body!)).toEqual({ workplace: ['remote'] })
  })

  it('suggests places', async () => {
    await api().suggestPlaces('Aus')
    expect(lastCall().url).toMatch(/\/api\/jobs\/places$/)
    expect(lastCall().params).toEqual({ q: 'Aus' })
  })

  it('reads catalog status', async () => {
    const status = { kinds: [], last_imported_at: null }
    fetchMock.mockResolvedValue(status)
    await expect(api().getCatalog()).resolves.toEqual(status)
    expect(lastCall().method).toBe('GET')
    expect(lastCall().url).toMatch(/\/api\/jobs\/catalog$/)
  })

  it.each([
    ['getSearch', 'GET', '/api/jobs/searches/3', () => api().getSearch(3)],
    ['updateSearch', 'PUT', '/api/jobs/searches/3', () => api().updateSearch(3, { name: 'x' })],
    ['deleteSearch', 'DELETE', '/api/jobs/searches/3', () => api().deleteSearch(3)],
    ['runSearch', 'POST', '/api/jobs/searches/3/run', () => api().runSearch(3)],
    ['markSeen', 'POST', '/api/jobs/searches/3/seen', () => api().markSeen(3)],
    ['listSkills', 'GET', '/api/jobs/skills', () => api().listSkills()],
    ['importCatalog', 'POST', '/api/jobs/catalog/import', () => api().importCatalog()],
  ])('%s sends %s %s', async (_name, method, path, call) => {
    await call()
    expect(lastCall().method).toBe(method)
    expect(lastCall().url.endsWith(path)).toBe(true)
  })

  it('marks only the given postings seen, or all when none are given', async () => {
    await api().markSeen(3, [7, 8])
    expect(JSON.parse(lastCall().body!)).toEqual({ posting_ids: [7, 8] })
    await api().markSeen(3)
    expect(lastCall().body).toBeUndefined()
  })

  it('raises ApiError with the server code', async () => {
    fetchMock.mockRejectedValue({
      status: 404,
      data: { detail: { code: 'search_not_found', message: 'No such saved search' } },
    })
    const error = await api().getSearch(9).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 404, code: 'search_not_found' })
  })
})
