// Types mirror the read API schemas (roleradar/api/schemas.py). The frontend
// and backend contracts stay separate: this file is the frontend's copy of
// the JSON shapes, kept in sync by hand for the small M02B surface.

export type WorkMode = "remote" | "hybrid" | "onsite" | "unknown";
export type DenmarkEligibility = "eligible" | "ineligible" | "unknown";
export type View = "local" | "remote" | "all";

export interface ProviderCredit {
  key: string;
  name: string;
  url: string;
}

export interface Occurrence {
  source: ProviderCredit;
  external_id: string;
  title: string;
  employer_label: string | null;
  location_text: string | null;
  work_mode: WorkMode;
  employment_type: string | null;
  geography_text: string | null;
  candidate_locations: string[] | null;
  timezone_restrictions: string[] | null;
  upstream_source: string | null;
  upstream_external_id: string | null;
  listing_url: string | null;
  apply_url: string | null;
  published_at: string | null;
  published_at_precision: "second" | "day" | null;
  expires_at: string | null;
  first_observed_at: string;
  last_observed_at: string;
  last_verified_at: string | null;
}

export interface Job {
  id: number;
  title: string;
  employer_label: string | null;
  location_text: string | null;
  work_mode: WorkMode;
  employment_type: string | null;
  denmark_eligibility: DenmarkEligibility;
  eligibility_evidence: Record<string, unknown> | null;
  geography_text: string | null;
  published_at: string | null;
  expires_at: string | null;
  provider_expiry_elapsed: boolean | null;
  created_at: string;
  occurrences: Occurrence[];
}

export interface JobList {
  items: Job[];
  limit: number;
  offset: number;
  total: number;
}

export interface SourceCount {
  key: string;
  name: string;
  url: string;
  occurrences: number;
}

export interface CatalogSummary {
  total_vacancies: number;
  total_occurrences: number;
  by_work_mode: Record<string, number>;
  by_eligibility: Record<string, number>;
  by_source: SourceCount[];
  area_municipalities: string[];
  local_unresolved_area: number;
  local_outside_area: number;
}

export interface IngestionRun {
  id: number;
  source_key: string;
  scope: Record<string, unknown>;
  status: string;
  outcome: string | null;
  stop_reason: string | null;
  started_at: string;
  finished_at: string | null;
  elapsed_ms: number | null;
  max_pages: number;
  page_size: number;
  pages_committed: number;
  rows_seen: number;
  rows_rejected: number;
  rows_inserted: number;
  rows_updated: number;
  retry_count: number;
  failure_summary: string | null;
}

export interface IngestionRunList {
  items: IngestionRun[];
  limit: number;
  offset: number;
  total: number;
}
