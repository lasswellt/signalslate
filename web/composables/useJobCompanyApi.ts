// Mirrors the response models in api/routers/job_companies.py. Split from useJobsApi.ts to keep
// that file from growing; the request plumbing lives in utils/api/request.ts.
import { request, seg } from '~/utils/api/request'

export interface JobCompanyProfileClaim {
  value: unknown // shape depends on the field name, so readers narrow it
  source: string
  source_url: string | null
  as_of: string | null
  fetched_at: string | null
}

export interface JobCompanyProfileField extends JobCompanyProfileClaim {
  alternatives: JobCompanyProfileClaim[]
}

export interface JobCompanyNewsItem {
  title: string
  url: string
  discussion_url: string | null
  source: string
  published_at: string | null
  points: number | null
}

export interface JobCompanyStatPoint {
  week_start: string
  open_postings: number
}

export interface JobCompanyProfile {
  company: { id: number; name: string; domain: string | null; source: string; status: string }
  match: { method: string | null; wikidata_id: string | null }
  refreshed_at: string | null // newest looked-up fact
  looked_up?: boolean // the sources were asked at least once
  fields: Record<string, JobCompanyProfileField>
  news: JobCompanyNewsItem[]
  stats: JobCompanyStatPoint[]
}

/**
 * Typed client for the company profile routes. Holds no state.
 * @returns The API methods.
 * @throws ApiError from any method when the request fails.
 */
export function useJobCompanyApi() {
  const { public: { apiBase } } = useRuntimeConfig()
  const url = (id: number, tail: string) => `${apiBase}/api/jobs/companies/${seg(id)}/${tail}`

  return {
    getCompanyProfile: (id: number) => request<JobCompanyProfile>(url(id, 'profile')),
    refreshCompanyProfile: (id: number) =>
      request<JobCompanyProfile>(url(id, 'profile/refresh'), { method: 'POST' }),
    // null records that the company has no Wikidata entity; the key must always be sent.
    setCompanyMatch: (id: number, wikidataId: string | null) =>
      request<JobCompanyProfile>(url(id, 'profile/match'), { method: 'PUT', body: { wikidata_id: wikidataId } }),
  }
}
