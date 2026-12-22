import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useJobCompanyApi } from '~/composables/useJobCompanyApi'

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  fetchMock = vi.fn().mockResolvedValue({})
  vi.stubGlobal('$fetch', fetchMock)
})

function lastCall() {
  const [url, options] = fetchMock.mock.calls.at(-1)!
  return { url: url as string, ...(options as { method: string; headers?: Record<string, string>; body?: string }) }
}

describe('useJobCompanyApi', () => {
  const api = () => useJobCompanyApi()

  it('reads a profile', async () => {
    await api().getCompanyProfile(5)
    expect(lastCall().method).toBe('GET')
    expect(lastCall().url).toMatch(/\/api\/jobs\/companies\/5\/profile$/)
  })

  it('refreshes with the write header', async () => {
    await api().refreshCompanyProfile(5)
    expect(lastCall().method).toBe('POST')
    expect(lastCall().url).toMatch(/\/api\/jobs\/companies\/5\/profile\/refresh$/)
    expect(lastCall().headers?.['X-Requested-With']).toBe('signalslate')
  })

  it.each(['Q95', null])('puts the match %s with the key always present', async (id) => {
    await api().setCompanyMatch(5, id)
    expect(lastCall().method).toBe('PUT')
    expect(lastCall().url).toMatch(/\/api\/jobs\/companies\/5\/profile\/match$/)
    expect(JSON.parse(lastCall().body!)).toEqual({ wikidata_id: id })
    expect(lastCall().headers?.['X-Requested-With']).toBe('signalslate')
  })
})
