// Types mirror the read API schemas (roleradar/api/schemas.py). The frontend
// and backend contracts stay separate: this file is the frontend's copy of
// the JSON shapes, kept in sync by hand for the small M02B surface.

export type WorkMode = "remote" | "hybrid" | "onsite" | "unknown";
export type DenmarkEligibility = "eligible" | "ineligible" | "unknown";
// M05B: `combined` is the union of the local and remote membership predicates.
export type View = "local" | "remote" | "all" | "combined";
export type AvailabilityMode = "discoverable" | "inspect";
// M06A: opt-in read ordering. "newest" (default) is the current newest-ID-first
// order; "relevance" is the deterministic read-time relevance order.
export type Order = "newest" | "relevance";
// M05B destinations. Browse is the bare URL (no `dest` param); the others are
// explicit `dest` query values on the same root. M07A adds Review
// (`dest=review`, with a bounded `tab` parameter). M07B task 07 adds the
// application workspace destinations (`dest=applications`, with the
// `application`/`prepare` root parameters, and `dest=profile`); the host
// only accepts them while the application workspace binding is present —
// unbound, they parse as Browse like any unknown value (no dead controls).
export type Destination =
  | "browse"
  | "foryou"
  | "review"
  | "live"
  | "ops"
  | "applications"
  | "profile";
// M05B appearance preference: the only value stored in the browser.
export type Appearance = "system" | "light" | "dark";

// M05C evidence filter values — the same shared classifier categories the
// backend derives (roleradar.catalog.ranking), exposed with explicit
// "unknown" choices. Unset preserves unknown entries; a selected value is a
// visible narrowing.
export type RoleFamily =
  | "software"
  | "ai_ml"
  | "data_engineering"
  | "adjacent"
  | "not_engineering"
  | "unknown";
export type SenioritySignal = "early" | "senior" | "unknown";
export type EmploymentSignal = "full_time" | "other_known" | "unknown";
// M05C discovery-age window in days (the only values the API accepts).
export type DiscoveryAge = "7" | "30";

/** Availability projection (ADR 0005): listing-level facts vs canonical closure. */
export interface Availability {
  state: string;
  reason: string;
  evidence_at: string | null;
  discoverable: boolean;
  recheck_due: boolean;
}

export interface ProviderCredit {
  key: string;
  name: string;
  url: string;
}

/**
 * M05A typed workplace verdict (roleradar.catalog.workplace) attached to every
 * list and detail row by the backend — the frontend no longer guesses area
 * membership from raw text.
 */
export interface WorkplaceVerdict {
  verdict: "in_area" | "outside_area" | "unresolved";
  municipality: string | null;
  field: string | null;
  source_key: string | null;
  evidence: string;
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
  // M03B occurrence-level availability (listing-level status vs discovery).
  availability: Availability | null;
}

/** M06A one classified dimension (read-time only, never persisted). */
export interface RelevanceDimension {
  dimension: string; // occupation | seniority | employment | geography | technical
  value: string;
  rank: number;
  evidence: string[];
  unknown: boolean;
}

/**
 * M06A read-time relevance explanation, attached only when the request used
 * order=relevance. `sort_key` is the transparent lexicographic ordering key
 * (per-dimension ranks, then -vacancy id) — an ordering, not a score and not
 * a probability of employment or interview success.
 */
export interface Relevance {
  rules_version: string;
  profile_version: number;
  profile_source: string;
  order: string;
  // "discoverable" (catalog discovery feed) | "inspect" (retention-visible
  // inspection) | "live" (a transient live result set).
  scope: string;
  sort_key: number[];
  // Occupational relevance label, separate from suitability evidence.
  role_match: string;
  suitability: "strong" | "plausible" | "uncertain" | "low";
  uncertainty: string;
  reasons: string[];
  unknowns: string[];
  dimensions: RelevanceDimension[];
}

export interface Job {
  id: number;
  // Null only on a content-free handle (no lawful content survives).
  title: string | null;
  employer_label: string | null;
  location_text: string | null;
  work_mode: WorkMode;
  employment_type: string | null;
  denmark_eligibility: DenmarkEligibility;
  eligibility_evidence: Record<string, unknown> | null;
  geography_text: string | null;
  // M05A: the typed workplace verdict of the presented projection (null only
  // on a content-free handle). Shared by list and detail rows.
  workplace: WorkplaceVerdict | null;
  published_at: string | null;
  // Precision of the canonical publication stamp: "day" means the source gave
  // a date without a time (not a precise midnight UTC instant).
  published_at_precision: "second" | "day" | null;
  expires_at: string | null;
  provider_expiry_elapsed: boolean | null;
  // Handle state (ADR 0004): "active", or "content_free" when no lawful
  // source content survives (explicit unavailable result, no invented title).
  state: string;
  // Canonical first discovery, separate from handle creation time.
  first_discovered_at: string | null;
  // Per-field provenance: which permitted occurrence won each resolved field.
  field_provenance: Record<string, unknown> | null;
  // Set when served through a resolvable absorbed-handle alias.
  resolved_from: number | null;
  created_at: string;
  occurrences: Occurrence[];
  // M03B canonical availability projection for this vacancy.
  availability: Availability | null;
  // M06A read-time relevance explanation (present only with order=relevance).
  relevance: Relevance | null;
  // M07A: personal review state of this row's resolved group, and the opaque
  // server-issued action basis on retained rows that can take a decision.
  personal_state: PersonalState | null;
  action_basis: string | null;
}

export interface JobList {
  items: Job[];
  limit: number;
  offset: number;
  total: number;
  // Availability mode the list was computed in ("discoverable" | "inspect").
  availability: AvailabilityMode;
  // Ordering the list was computed in ("newest" default | "relevance").
  order: Order;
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
  // M06A.1: local counts derive from the same discoverable population and read
  // clock as the local feed, via the shared workplace assessment (non-remote
  // vacancies: onsite/hybrid/unknown-mode).
  local_discoverable_in_area: number;
  local_discoverable_in_area_mode_unknown: number;
  local_discoverable_outside_area: number;
  local_discoverable_unresolved: number;
  // The totals/by_* counters above are raw inventory (not availability-filtered).
  inventory_scope: string;
  // M03B availability-aware counts (labelled, one clock at availability_now).
  by_availability: Record<string, number>;
  discoverable_vacancies: number;
  availability_now: string | null;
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
  // M03B lifecycle counters, separate from discovery-run denominators.
  status_batches: number;
  status_ids_checked: number;
  status_failures: number;
}

export interface IngestionRunList {
  items: IngestionRun[];
  limit: number;
  offset: number;
  total: number;
}

export interface SourceRetention {
  remove_expired: boolean;
  removals: number;
  last_removal_at: string | null;
}

export interface SourceHealth {
  key: string;
  kind: string;
  display_name: string;
  site_url: string;
  enabled: boolean;
  scopes: string[];
  min_run_interval_seconds: number;
  min_request_interval_seconds: number;
  max_requests_in_window: number;
  request_window_seconds: number;
  last_run: IngestionRun | null;
  last_success: IngestionRun | null;
  last_scope: string | null;
  run_totals: Record<string, number>;
  occurrences: number;
  vacancies: number;
  newest_observed_at: string | null;
  freshness_seconds: number | null;
  next_eligible_at: string | null;
  eligible_now: boolean;
  retention: SourceRetention;
  // M03B: occurrences of this source currently due for a status recheck.
  recheck_due: number;
}

export interface SourceHealthList {
  items: SourceHealth[];
  now: string;
}

// --- M04E mode-C live lookup (transient, ADR 0007 C) ------------------------
// Mirror of the /live/* endpoints. Lookup responses are transient: the
// backend serves them with Cache-Control: no-store and the frontend keeps
// them only in component state (cleared on navigation/reload, explicit clear,
// a superseding lookup, or after the 15-minute UI lifetime).

export interface LiveBoard {
  key: string;
  display_name: string;
  site_url: string;
}

export interface LiveBoardList {
  items: LiveBoard[];
}

export interface LiveLookupItem {
  title: string;
  employer_label: string | null;
  location_text: string | null;
  geography_text: string | null;
  work_mode: WorkMode;
  employment_type: string | null;
  // Only validated, actionable original posting/apply links (typed ATS URLs).
  listing_url: string | null;
  apply_url: string | null;
  // M06A.1: session-local row key from the normalized response order (never a
  // canonical vacancy id) plus the transient read-time assessment.
  ordinal: number;
  relevance: Relevance | null;
}

export interface LiveLookupResult {
  // "ok" | "empty" | "all_rejected" | "error" | "cooldown" | "busy"
  status: string;
  source: ProviderCredit;
  looked_up_at: string | null;
  items: LiveLookupItem[];
  rows_returned: number;
  rejected_count: number;
  // True when the single page hit the row limit: a capped, bounded result.
  bounded: boolean;
  error_kind: string | null;
  retry_after_seconds: number | null;
  // Compatibility flag: True = at least one physical attempt was ACCOUNTED
  // for (charged to the shared request ledger); False = refused with zero
  // requests (cooldown, busy, accounting_unavailable, binding_conflict).
  dispatched: boolean;
  // Request accounting, reported separately: ledger-charged physical
  // attempts, observed HTTP requests, logical MCP tool calls.
  accounted_attempts: number;
  http_requests: number;
  tool_calls: number;
  // How a recorded provider embargo was persisted: "durable" (database row,
  // restart-safe), "recovery_marker" (fail-closed marker on disk, still
  // restart-safe), "unresolved" (no durable storage worked — in-process only,
  // NOT restart-safe, intervention required), or null when no embargo.
  embargo_persistence: "durable" | "recovery_marker" | "unresolved" | null;
}

// --- M04F Careers Denmark live search (transient, ADR 0007 C) ---------------
// Mirror of the /live/search* endpoints. Same transient rules: no-store,
// component state only; the query never enters the URL or browser storage.

export interface LiveSearchSource {
  key: string;
  display_name: string;
  site_url: string;
}

export interface LiveSearchSourceList {
  items: LiveSearchSource[];
}

export type LiveSearchArea = "copenhagen" | "denmark";

export interface LiveSearchItem {
  title: string;
  employer_label: string | null;
  upstream_source: string | null;
  location_text: string | null;
  work_mode: WorkMode;
  employment_type: string | null;
  // Upstream posting date (day precision), separate from the observation time.
  published_at: string | null;
  listing_url: string | null;
  apply_url: string | null;
  // "area" | "denmark" | "unresolved"
  area_label: string;
  // M06A.1: session-local row key (across accepted pages) + transient assessment.
  ordinal: number;
  relevance: Relevance | null;
}

export interface LiveSearchResult {
  // "ok" | "partial" | "empty" | "all_rejected" | "filtered_empty" | "error" | "cooldown" | "busy"
  status: string;
  source: ProviderCredit;
  looked_up_at: string | null;
  items: LiveSearchItem[];
  raw_rows: number;
  rows_returned: number;
  rejected_count: number;
  duplicate_count: number;
  filtered_count: number;
  pages_fetched: number;
  capped: boolean;
  later_page_failed: boolean;
  stop_reason: string | null;
  error_kind: string | null;
  retry_after_seconds: number | null;
  accounted_attempts: number;
  http_requests: number;
  tool_calls: number;
  dispatched: boolean;
  // How a recorded provider embargo was persisted — see LiveLookupResult.
  embargo_persistence: "durable" | "recovery_marker" | "unresolved" | null;
}

// --- M07A personal vacancy review (ADR 0008) --------------------------------
// Mirror of the /review API (roleradar/api/schemas.py). `personal_state` and
// `action_basis` ride on every /jobs row; decisions are changed only through
// the /review mutation endpoints with the server-issued basis.

export type ReviewTab = "saved" | "dismissed" | "conflicts";
export type PersonalState = "unreviewed" | "saved" | "dismissed" | "conflict";

export interface ReviewCounts {
  saved: number;
  dismissed: number;
  conflicts: number;
}

export interface ReviewConflict {
  states: string[];
  decided_at: string[];
}

export interface ReviewPersonal {
  state: string; // "saved" | "dismissed" | "conflict"
  decision_ids: number[];
  decided_at: string;
  conflict: ReviewConflict | null;
  basis: string | null;
}

export interface ReviewReference {
  vacancy_id: number;
  resolution: string; // "Details unavailable" | "Reference needs review" | "Awaiting retention cleanup"
  reason: string;
}

export interface ReviewVacancyRow {
  kind: "vacancy";
  job: Job;
  personal: ReviewPersonal;
}

export interface ReviewReferenceRow {
  kind: "reference";
  decision_id: number;
  state: string; // "saved" | "dismissed"
  decided_at: string;
  reference: ReviewReference;
  basis: string;
}

export type ReviewRow = ReviewVacancyRow | ReviewReferenceRow;

export interface ReviewList {
  items: ReviewRow[];
  tab: ReviewTab;
  limit: number;
  offset: number;
  total: number;
  counts: ReviewCounts;
  now: string;
}

export interface ReviewActionResult {
  ok: boolean;
  changed: boolean;
  target: { kind: string; id: number };
  state: string;
  decision_id: number | null;
  decided_at: string | null;
  undo_receipt: string | null;
}
