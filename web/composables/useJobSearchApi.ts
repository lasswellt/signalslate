// Mirrors api/routers/job_search.py and JobSearchFilters in pipeline/jobs/search.py. Split from
// useJobsApi.ts to keep that file from growing; the request plumbing lives in utils/api/request.ts.
import { request, seg } from '~/utils/api/request'

export type JobSearchWorkplace = 'remote' | 'hybrid' | 'onsite'

export type JobSearchSeniority =
  | 'intern'
  | 'junior'
  | 'mid'
  | 'senior'
  | 'staff'
  | 'principal'
  | 'manager'
  | 'director'
  | 'vp'
  | 'executive'

export type JobSearchSort = 'posted' | 'first_matched' | 'fit' | 'salary'

export interface JobSearchLocation {
  label: string
  lat: number
  lon: number
  radius_km: number
  country?: string | null
}

export interface JobSearchFilters {
  title_any: string[]
  title_all: string[]
  title_none: string[]
  keywords_any: string[]
  keywords_all: string[]
  keywords_none: string[]
  skills_any: string[]
  skills_all: string[]
  locations: JobSearchLocation[]
  countries: string[]
  workplace: JobSearchWorkplace[]
  include_unknown_location: boolean
  seniority: JobSearchSeniority[]
  salary_min: number | null
  salary_currency: string
  include_unknown_salary: boolean
  posted_within_days: number | null
  employment_types: string[]
  companies_none: string[]
  ats_kinds: string[]
  min_fit_score: number | null
  industries_any: string[]
  headcount_min: number | null
  headcount_max: number | null
  company_public: boolean | null
  yc_only: boolean
  founded_after: number | null
  include_unknown_company: boolean
}

// PUT replaces the whole search, so anything omitted (filters included) returns to its default.
export interface JobSearchSavedBody {
  name: string
  filters?: Partial<JobSearchFilters>
  enabled?: boolean
  notify?: boolean
}

export interface JobSearchSaved {
  id: number
  name: string
  filters: JobSearchFilters
  enabled: boolean
  notify: boolean
  created_at: string | null
  updated_at: string | null
  last_run_at: string | null
  match_count: number
  unseen_count: number
}

export interface JobSearchRunSummary {
  added: number
  removed: number
  failed: number
}

export interface JobSearchResult {
  id: number // the posting's id
  title: string
  company_name: string
  ats_kind: string
  location: string | null
  remote: boolean | null
  workplace_type: string | null
  employment_type: string | null
  seniority: string | null
  department: string | null
  country: string | null
  city: string | null
  comp_text: string | null
  salary_min: number | null
  salary_max: number | null
  salary_currency: string | null
  salary_period: string | null
  skills: string[]
  apply_url: string
  posted_at: string | null
  first_seen: string | null
  fit_score: number | null
  fit_reason: string | null
  first_matched_at: string | null
  seen_at: string | null
}

export interface JobSearchResultsPage {
  items: JobSearchResult[]
  total: number
  page: number
  page_size: number
}

export interface JobSearchMarkSeenOut {
  marked: number
}

export interface JobSearchPreview {
  items: JobSearchResult[] // newest first; first_matched_at and seen_at are always null
  total: number
  capped?: boolean // only the newest postings were checked, so total may be too low
}

export interface JobSearchPlace {
  city: string | null
  region: string | null
  country: string | null
  lat: number | null
  lon: number | null
  geoname_id: number | null
}

export interface JobSearchSkill {
  name: string
  category: string
}

export interface JobSearchCatalogKind {
  ats_kind: string
  total: number
  swept: number
  promoted: number
  dead: number
}

export interface JobSearchCatalog {
  kinds: JobSearchCatalogKind[]
  last_imported_at: string | null
}

export interface JobSearchCatalogImport {
  added: number
  updated: number
  skipped: number
  failed_kinds: string[]
}

/**
 * Typed client for the saved-search routes (api/routers/job_search.py). Holds no state.
 * @returns The API methods.
 * @throws ApiError from any method when the request fails.
 */
export function useJobSearchApi() {
  const { public: { apiBase } } = useRuntimeConfig()
  const url = (path: string) => `${apiBase}/api${path}`

  return {
    listSearches: () => request<JobSearchSaved[]>(url('/jobs/searches')),
    getSearch: (id: number) => request<JobSearchSaved>(url(`/jobs/searches/${seg(id)}`)),
    createSearch: (payload: JobSearchSavedBody) =>
      request<JobSearchSaved>(url('/jobs/searches'), { method: 'POST', body: payload }),
    updateSearch: (id: number, payload: JobSearchSavedBody) =>
      request<JobSearchSaved>(url(`/jobs/searches/${seg(id)}`), { method: 'PUT', body: payload }),
    deleteSearch: (id: number) => request<void>(url(`/jobs/searches/${seg(id)}`), { method: 'DELETE' }),
    runSearch: (id: number) =>
      request<JobSearchRunSummary>(url(`/jobs/searches/${seg(id)}/run`), { method: 'POST' }),
    listResults: (
      id: number,
      options: { page?: number; pageSize?: number; sort?: JobSearchSort; unseen?: boolean } = {},
    ) =>
      request<JobSearchResultsPage>(url(`/jobs/searches/${seg(id)}/results`), {
        params: {
          page: options.page,
          page_size: options.pageSize,
          sort: options.sort,
          unseen: options.unseen,
        },
      }),
    // Omitting postingIds marks every match of the search.
    markSeen: (id: number, postingIds?: number[]) =>
      request<JobSearchMarkSeenOut>(url(`/jobs/searches/${seg(id)}/seen`), {
        method: 'POST',
        body: postingIds ? { posting_ids: postingIds } : undefined,
      }),
    previewSearch: (filters: Partial<JobSearchFilters>) =>
      request<JobSearchPreview>(url('/jobs/searches/preview'), { method: 'POST', body: filters }),
    suggestPlaces: (q: string) => request<JobSearchPlace[]>(url('/jobs/places'), { params: { q } }),
    listSkills: () => request<JobSearchSkill[]>(url('/jobs/skills')),
    getCatalog: () => request<JobSearchCatalog>(url('/jobs/catalog')),
    importCatalog: () => request<JobSearchCatalogImport>(url('/jobs/catalog/import'), { method: 'POST' }),
  }
}
