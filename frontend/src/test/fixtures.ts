// Synthetic fixtures only — no live provider content. Domains are example
// domains; the shapes mirror the read API schemas.
import type {
  Availability,
  CatalogSummary,
  IngestionRunList,
  Job,
  JobList,
  Occurrence,
  Relevance,
  SourceHealthList,
  WorkMode,
  WorkplaceVerdict,
} from "../types";

export const AREA = ["Copenhagen", "København"];

export const ACTIVE_AVAILABILITY: Availability = {
  state: "active",
  reason: "discoverable_occurrence",
  evidence_at: "2026-12-02T11:00:00+00:00",
  discoverable: true,
  recheck_due: false,
};

function occurrence(partial: Partial<Occurrence> & { external_id: string }): Occurrence {
  return {
    source: { key: "freehire", name: "Freehire", url: "https://freehire.example" },
    title: "Role",
    employer_label: "Example ApS",
    location_text: null,
    work_mode: "unknown",
    employment_type: null,
    geography_text: null,
    candidate_locations: null,
    timezone_restrictions: null,
    upstream_source: null,
    upstream_external_id: null,
    listing_url: null,
    apply_url: null,
    published_at: null,
    published_at_precision: null,
    expires_at: null,
    first_observed_at: "2026-12-02T10:00:00+00:00",
    last_observed_at: "2026-12-02T11:00:00+00:00",
    last_verified_at: null,
    availability: ACTIVE_AVAILABILITY,
    ...partial,
  };
}

/**
 * Synthetic workplace verdict mirroring the backend's shared place matcher
 * for the fixture locations (the mock API serves these; the real verdict comes
 * from the server).
 */
function workplaceFor(location: string | null, geography: string | null): WorkplaceVerdict {
  const text = `${location ?? ""} ${geography ?? ""}`.toLowerCase();
  if (text.includes("berlin")) {
    return {
      verdict: "outside_area",
      municipality: null,
      field: "location_text",
      source_key: "freehire",
      evidence: 'supported workplace evidence present (field(s) location_text) establishes no configured area entry (text "Berlin, Germany")',
    };
  }
  if (text.includes("copenhagen") || text.includes("københavn")) {
    const municipality = text.includes("københavn") ? "København" : "Copenhagen";
    return {
      verdict: "in_area",
      municipality,
      field: "location_text",
      source_key: "freehire",
      evidence: `workplace match "${municipality}" in field location_text, source freehire`,
    };
  }
  return {
    verdict: "unresolved",
    municipality: null,
    field: null,
    source_key: null,
    evidence: "workplace unresolved — no qualifying place component",
  };
}

function job(partial: Partial<Job> & { id: number; title: string }): Job {
  const occ = occurrence({ external_id: `fh-${partial.id}` });
  return {
    employer_label: "Example ApS",
    location_text: null,
    work_mode: "unknown" as WorkMode,
    employment_type: null,
    denmark_eligibility: "unknown",
    eligibility_evidence: null,
    geography_text: null,
    published_at: null,
    published_at_precision: null,
    expires_at: null,
    provider_expiry_elapsed: null,
    state: "active",
    first_discovered_at: "2026-12-02T10:00:00+00:00",
    field_provenance: null,
    resolved_from: null,
    created_at: "2026-12-02T10:00:00+00:00",
    availability: partial.availability ?? ACTIVE_AVAILABILITY,
    relevance: null,
    // M07A: every catalog row carries personal state + an action basis.
    personal_state: "unreviewed",
    action_basis: `basis-${partial.id}`,
    ...partial,
    workplace: partial.workplace ?? workplaceFor(partial.location_text ?? null, partial.geography_text ?? null),
    occurrences: partial.occurrences ?? [occ],
  };
}

// --- M06A synthetic relevance explanations (shapes mirror the API) ----------

export const RELEVANCE_STRONG: Relevance = {
  rules_version: "m06a.8-2026-12-06",
  profile_version: 1,
  profile_source: "file",
  order: "relevance",
  scope: "discoverable",
  sort_key: [0, 1, 0, 0, 1, 0, -1],
  role_match: "preferred_family",
  suitability: "strong",
  uncertainty: "medium",
  reasons: [
    'role software (title "Backend Engineer")',
    "seniority unknown",
    "full-time (explicit or title evidence)",
    "geography local_area",
  ],
  unknowns: ["seniority", "technical"],
  dimensions: [
    {
      dimension: "occupation",
      value: "software",
      rank: 0,
      evidence: ['title "Backend Engineer" (field title, source freehire)'],
      unknown: false,
    },
    {
      dimension: "seniority",
      value: "unknown",
      rank: 1,
      evidence: ["no seniority marker in title — unknown, not junior evidence"],
      unknown: true,
    },
    {
      dimension: "employment",
      value: "full_time",
      rank: 0,
      evidence: ['employment_type "Full-time" (source freehire)'],
      unknown: false,
    },
    {
      dimension: "geography",
      value: "local_area",
      rank: 0,
      evidence: ['work_mode hybrid + area match "Copenhagen" (source freehire)'],
      unknown: false,
    },
    { dimension: "technical", value: "none", rank: 1, evidence: [], unknown: true },
  ],
};

export const RELEVANCE_PLAUSIBLE: Relevance = {
  ...RELEVANCE_STRONG,
  sort_key: [3, 1, 1, 2, 1, 3, -2],
  role_match: "adjacent",
  suitability: "plausible",
  uncertainty: "high",
  reasons: ['role adjacent (title "Platform Engineer")', "seniority unknown", "employment type unknown", "geography local_outside"],
  unknowns: ["seniority", "employment", "geography", "technical"],
  dimensions: [
    {
      dimension: "occupation",
      value: "adjacent",
      rank: 3,
      evidence: ['title "Platform Engineer" (field title, source freehire)'],
      unknown: false,
    },
    { dimension: "seniority", value: "unknown", rank: 1, evidence: [], unknown: true },
    { dimension: "employment", value: "unknown", rank: 1, evidence: [], unknown: true },
    { dimension: "geography", value: "local_outside", rank: 2, evidence: ["work_mode onsite + no area match (source freehire)"], unknown: false },
    { dimension: "technical", value: "none", rank: 1, evidence: [], unknown: true },
  ],
};

/** Neutral-profile variant: the backend reports profile_source "default"
 * when no private profile file exists (standard relevance ordering). */
export const RELEVANCE_NEUTRAL: Relevance = {
  ...RELEVANCE_STRONG,
  profile_source: "default",
  sort_key: [0, 1, 0, 1, 1, 0, -3],
  role_match: "core_family",
  suitability: "plausible",
  reasons: ['role core (title "Engineer")', "geography local_area"],
  unknowns: ["seniority", "employment", "technical"],
};

export const RELEVANCE_UNCERTAIN: Relevance = {
  ...RELEVANCE_STRONG,
  sort_key: [4, 1, 1, 4, 1, 3, -5],
  role_match: "unknown",
  suitability: "uncertain",
  uncertainty: "high",
  reasons: ["role unknown (no supported title signal)", "seniority unknown", "employment type unknown", "geography local_unresolved"],
  unknowns: ["occupation", "seniority", "employment", "geography", "technical"],
  dimensions: [
    { dimension: "occupation", value: "unknown", rank: 4, evidence: ["no supported occupation signal in title — abstained"], unknown: true },
    { dimension: "seniority", value: "unknown", rank: 1, evidence: [], unknown: true },
    { dimension: "employment", value: "unknown", rank: 1, evidence: [], unknown: true },
    { dimension: "geography", value: "local_unresolved", rank: 4, evidence: ["work_mode unknown and no area match (source freehire)"], unknown: true },
    { dimension: "technical", value: "none", rank: 1, evidence: [], unknown: true },
  ],
};

/** The one fully-populated job used by the detail test (id 1). */
export const DETAIL_JOB: Job = job({
  id: 1,
  title: "Backend Engineer",
  employer_label: "Example ApS",
  location_text: "Copenhagen, Denmark",
  work_mode: "hybrid",
  employment_type: "Full-time",
  geography_text: "Copenhagen, dk, eu",
  published_at: "2026-12-01T10:00:00+00:00",
  expires_at: null,
  provider_expiry_elapsed: false,
  relevance: RELEVANCE_STRONG,
  occurrences: [
    occurrence({
      external_id: "fh-1",
      title: "Backend Engineer",
      employer_label: "Example ApS",
      location_text: "Copenhagen, Denmark",
      work_mode: "hybrid",
      employment_type: "Full-time",
      geography_text: "Copenhagen, dk, eu",
      upstream_source: "comeet",
      upstream_external_id: "exampleaps/001",
      listing_url: "https://ats.example.com/jobs/001",
      apply_url: "https://freehire.example/go/fh-1",
      published_at: "2026-12-01T10:00:00+00:00",
      published_at_precision: "second",
      first_observed_at: "2026-12-01T12:00:00+00:00",
      last_observed_at: "2026-12-02T11:00:00+00:00",
    }),
  ],
});

/**
 * 25 synthetic jobs: a mix of modes and geographies so views, search and
 * pagination are exercised. Id 1 is DETAIL_JOB; ids 2..25 are generated.
 */
export const ALL_JOBS: Job[] = [
  DETAIL_JOB,
  job({
    id: 2,
    title: "Platform Engineer",
    location_text: "Berlin, Germany",
    work_mode: "onsite",
    geography_text: "Berlin, de",
    published_at: "2026-12-01T09:00:00+00:00",
    relevance: RELEVANCE_PLAUSIBLE,
  }),
  job({
    id: 3,
    title: "Remote Python Developer",
    employer_label: "DataWorks",
    location_text: "Europe",
    work_mode: "remote",
    geography_text: "Europe (provider filter: Denmark — unverified)",
    published_at: "2026-12-01T08:00:00+00:00",
  }),
  job({
    id: 4,
    title: "Data Engineer",
    location_text: "København",
    work_mode: "onsite",
    // Date-only source evidence: must render as a date, not midnight UTC.
    published_at: "2026-11-30T00:00:00+00:00",
    published_at_precision: "day",
  }),
  job({
    id: 5,
    title: "Mystery Role",
    location_text: null,
    work_mode: "unknown",
    relevance: RELEVANCE_UNCERTAIN,
  }),
];
for (let i = 6; i <= 25; i++) {
  ALL_JOBS.push(
    job({
      id: i,
      title: `Engineer Role ${i}`,
      location_text: i % 2 === 0 ? "Copenhagen" : "Remote, worldwide",
      work_mode: i % 2 === 0 ? "hybrid" : "remote",
      published_at: "2026-11-2" + String((i % 9) + 1) + "T08:00:00+00:00",
    }),
  );
}

// M05C: two jobs with older first-discovery stamps to exercise the
// discovery-age filter (relative to FIXTURE_NOW below): id 26 was first
// discovered 16 days ago (inside 30, outside 7), id 27 47 days ago
// (outside both).
ALL_JOBS.push(
  job({
    id: 26,
    title: "Senior Ancient Platform Engineer",
    location_text: "Copenhagen",
    work_mode: "onsite",
    first_discovered_at: "2026-11-20T10:00:00+00:00",
    published_at: "2026-11-01T08:00:00+00:00",
  }),
  job({
    id: 27,
    title: "Junior Vintage Backend Engineer",
    location_text: "Remote, worldwide",
    work_mode: "remote",
    denmark_eligibility: "eligible",
    geography_text: "Worldwide, Denmark eligible",
    first_discovered_at: "2026-10-20T10:00:00+00:00",
    published_at: "2026-10-01T08:00:00+00:00",
  }),
);

/** Fixed "request clock" for the mock's discovery-age filter. */
export const FIXTURE_NOW = new Date("2026-12-06T12:00:00Z").getTime();

/** A synthetic job with only a listing URL and NO apply URL: the detail must
 * not offer a false apply action for listing-only evidence. */
export const LISTING_ONLY_JOB: Job = job({
  id: 30,
  title: "Listing Only Role",
  location_text: "Copenhagen",
  work_mode: "onsite",
  occurrences: [
    occurrence({
      external_id: "fh-30",
      title: "Listing Only Role",
      location_text: "Copenhagen",
      work_mode: "onsite",
      listing_url: "https://ats.example.com/jobs/030",
      apply_url: null,
    }),
  ],
});

/** One listing-closed synthetic job, only visible in inspection mode. */
export const CLOSED_JOB: Job = job({
  id: 99,
  title: "Closed Platform Role",
  employer_label: "Example ApS",
  location_text: "Copenhagen",
  work_mode: "hybrid",
  geography_text: "Copenhagen, dk",
  availability: {
    state: "provider_closed",
    reason: "listing_closed",
    evidence_at: "2026-12-02T09:00:00+00:00",
    discoverable: false,
    recheck_due: false,
  },
  occurrences: [
    occurrence({
      external_id: "fh-99",
      title: "Closed Platform Role",
      location_text: "Copenhagen",
      work_mode: "hybrid",
      availability: {
        state: "provider_closed",
        reason: "listing_closed",
        evidence_at: "2026-12-02T09:00:00+00:00",
        discoverable: false,
        recheck_due: false,
      },
    }),
  ],
});

export const SUMMARY: CatalogSummary = {
  total_vacancies: ALL_JOBS.length,
  total_occurrences: ALL_JOBS.length,
  by_work_mode: ALL_JOBS.reduce<Record<string, number>>((acc, j) => {
    acc[j.work_mode] = (acc[j.work_mode] ?? 0) + 1;
    return acc;
  }, {}),
  by_eligibility: ALL_JOBS.reduce<Record<string, number>>((acc, j) => {
    acc[j.denmark_eligibility] = (acc[j.denmark_eligibility] ?? 0) + 1;
    return acc;
  }, {}),
  by_source: [
    { key: "freehire", name: "Freehire", url: "https://freehire.example", occurrences: ALL_JOBS.length },
  ],
  area_municipalities: AREA,
  local_discoverable_in_area: 2,
  local_discoverable_in_area_mode_unknown: 1, // counted separately by the backend
  local_discoverable_outside_area: 1, // the Berlin onsite row (supported workplace)
  local_discoverable_unresolved: 1, // the row with no workplace evidence
  inventory_scope: "all retained vacancies/occurrences (not availability-filtered)",
  by_availability: { active: ALL_JOBS.length, provider_closed: 1 },
  discoverable_vacancies: ALL_JOBS.length,
  availability_now: "2026-12-03T12:00:00+00:00",
};

export const RUNS: IngestionRunList = {
  items: [
    {
      id: 10,
      source_key: "freehire",
      scope: { scope: "denmark", params: { countries: "DK" } },
      status: "finished",
      outcome: "completed",
      stop_reason: "max_pages",
      started_at: "2026-12-02T22:00:00+00:00",
      finished_at: "2026-12-02T22:00:01+00:00",
      elapsed_ms: 659,
      max_pages: 2,
      page_size: 10,
      pages_committed: 2,
      rows_seen: 20,
      rows_rejected: 0,
      rows_inserted: 20,
      rows_updated: 0,
      retry_count: 0,
      failure_summary: null,
      status_batches: 1,
      status_ids_checked: 42,
      status_failures: 0,
    },
  ],
  limit: 10,
  offset: 0,
  total: 1,
};

// M05A: the mock local view uses the server-provided workplace verdict, like
// the real frontend (no raw-text area guess).

/** Miniature of the backend /jobs filter semantics, for the mock API. */
export const SOURCES: SourceHealthList = {
  now: "2026-12-03T12:00:00+00:00",
  items: [
    {
      key: "freehire",
      kind: "freehire",
      display_name: "Freehire",
      site_url: "https://freehire.example",
      enabled: true,
      scopes: ["default", "denmark", "remote-dk"],
      min_run_interval_seconds: 3600,
      min_request_interval_seconds: 0.5,
      max_requests_in_window: 280,
      request_window_seconds: 60,
      last_run: RUNS.items[0],
      last_success: RUNS.items[0],
      last_scope: "denmark",
      run_totals: { completed: 12, partial: 1, failed: 0 },
      occurrences: 50,
      vacancies: 50,
      newest_observed_at: "2026-12-02T22:00:01+00:00",
      freshness_seconds: 43200,
      next_eligible_at: "2026-12-02T23:00:00+00:00",
      eligible_now: false,
      retention: { remove_expired: false, removals: 0, last_removal_at: null },
      recheck_due: 0,
    },
    {
      key: "himalayas",
      kind: "himalayas",
      display_name: "Himalayas",
      site_url: "https://himalayas.example",
      enabled: true,
      scopes: ["default"],
      min_run_interval_seconds: 3600,
      min_request_interval_seconds: 1,
      max_requests_in_window: 0,
      request_window_seconds: 60,
      last_run: null,
      last_success: null,
      last_scope: null,
      run_totals: {},
      occurrences: 0,
      vacancies: 0,
      newest_observed_at: null,
      freshness_seconds: null,
      next_eligible_at: null,
      eligible_now: true,
      retention: { remove_expired: true, removals: 3, last_removal_at: "2026-12-03T01:00:00+00:00" },
      recheck_due: 2,
    },
    {
      key: "careersdenmark",
      kind: "careersdenmark",
      display_name: "Careers Denmark (MCP)",
      site_url: "https://careersdenmark.example",
      enabled: false,
      scopes: ["default"],
      min_run_interval_seconds: 3600,
      min_request_interval_seconds: 2,
      max_requests_in_window: 0,
      request_window_seconds: 60,
      last_run: null,
      last_success: null,
      last_scope: null,
      run_totals: {},
      occurrences: 0,
      vacancies: 0,
      newest_observed_at: null,
      freshness_seconds: null,
      next_eligible_at: null,
      eligible_now: true,
      retention: { remove_expired: false, removals: 0, last_removal_at: null },
      recheck_due: 0,
    },
  ],
};

const SUITABILITY_RANK: Record<string, number> = { strong: 0, plausible: 1, uncertain: 2, low: 3 };

/** Miniature of the backend's shared title/evidence classifiers, sufficient
 * for the synthetic fixture set (the real classification is server-side). */
export function classifyJob(j: Job): { family: string; seniority: string; employment: string } {
  const t = (j.title ?? "").toLowerCase();
  let family = "unknown";
  if (/data entry|sales/.test(t)) family = "not_engineering";
  else if (/\bdata\s+engineer\b/.test(t)) family = "data_engineering";
  else if (/\bplatform\b/.test(t)) family = "adjacent";
  else if (/\b(ai|ml)\b|machine learning/.test(t)) family = "ai_ml";
  else if (/engineer|developer|udvikler/.test(t)) family = "software";
  let seniority = "unknown";
  if (/senior/.test(t)) seniority = "senior";
  else if (/junior|graduate/.test(t)) seniority = "early";
  // Explicit provider claim first, title wording second (mirrors the shared
  // classifier's precedence).
  let employment = "unknown";
  const claim = (j.employment_type ?? "").toLowerCase();
  if (/full.?time|fuldtid/.test(claim)) employment = "full_time";
  else if (/part.?time|deltid/.test(claim)) employment = "other_known";
  else if (/full.?time/.test(t)) employment = "full_time";
  else if (/part.?time/.test(t)) employment = "other_known";
  return { family, seniority, employment };
}

export function queryJobs(
  search: URLSearchParams,
  fallbackRelevance: Relevance = RELEVANCE_UNCERTAIN,
): JobList {
  const availability = search.get("availability") === "inspect" ? "inspect" : "discoverable";
  const order = search.get("order") === "relevance" ? ("relevance" as const) : ("newest" as const);
  let items = [...ALL_JOBS];
  if (availability === "discoverable") items = items.filter((j) => j.availability?.discoverable !== false);
  else items = [...items, CLOSED_JOB];
  const view = search.get("view");
  if (view === "local")
    items = items.filter(
      (j) => ["onsite", "hybrid", "unknown"].includes(j.work_mode) && j.workplace?.verdict === "in_area",
    );
  if (view === "remote")
    items = items.filter(
      (j) => j.work_mode === "remote" && j.denmark_eligibility !== "ineligible",
    );
  // M05B: combined = union of the local and remote predicates, one entry per
  // canonical vacancy (fixture jobs are already unique).
  if (view === "combined")
    items = items.filter(
      (j) =>
        (["onsite", "hybrid", "unknown"].includes(j.work_mode) && j.workplace?.verdict === "in_area") ||
        (j.work_mode === "remote" && j.denmark_eligibility !== "ineligible"),
    );
  const q = (search.get("q") ?? "").trim().toLowerCase();
  if (q)
    items = items.filter((j) =>
      [j.title, j.employer_label, j.location_text, j.geography_text]
        .filter((v): v is string => v !== null)
        .some((v) => v.toLowerCase().includes(q)),
    );
  const source = search.get("source");
  if (source) items = items.filter((j) => j.occurrences.some((o) => o.source.key === source));
  const mode = search.get("work_mode");
  if (mode) items = items.filter((j) => j.work_mode === mode);
  // M05C: Denmark eligibility is separate from work mode.
  const eligibility = search.get("eligibility");
  if (eligibility) items = items.filter((j) => j.denmark_eligibility === eligibility);
  // M05C: evidence filters reuse the shared classifier categories, with
  // explicit "unknown" choices; unset keeps unknowns visible.
  const family = search.get("role_family");
  if (family) items = items.filter((j) => classifyJob(j).family === family);
  const seniority = search.get("seniority_signal");
  if (seniority) items = items.filter((j) => classifyJob(j).seniority === seniority);
  const employment = search.get("employment_signal");
  if (employment) items = items.filter((j) => classifyJob(j).employment === employment);
  // M05C: discovery age over the non-null first_discovered_at, inclusive in
  // the elapsed interval ending at the (fixture) request clock.
  const age = search.get("discovered_within_days");
  if (age) {
    const days = Number(age);
    const cutoff = FIXTURE_NOW - days * 86_400_000;
    items = items.filter((j) => {
      if (!j.first_discovered_at) return false;
      const fd = new Date(j.first_discovered_at).getTime();
      return fd >= cutoff && fd <= FIXTURE_NOW;
    });
  }
  const total = items.length;
  const limit = Number(search.get("limit") ?? "20");
  const offset = Number(search.get("offset") ?? "0");
  if (order === "relevance") {
    // Miniature of the backend relevance order: suitability tier, then id desc.
    items.sort(
      (a, b) =>
        (SUITABILITY_RANK[a.relevance?.suitability ?? "uncertain"] ?? 2) -
          (SUITABILITY_RANK[b.relevance?.suitability ?? "uncertain"] ?? 2) || b.id - a.id,
    );
  } else {
    items.sort((a, b) => b.id - a.id);
  }
  const page = items.slice(offset, offset + limit).map((j) => ({
    ...j,
    // The backend attaches a relevance explanation only for order=relevance.
    relevance: order === "relevance" ? (j.relevance ?? fallbackRelevance) : null,
  }));
  return { items: page, limit, offset, total, availability, order };
}

export function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? "OK" : "Error",
    json: async () => body,
  } as unknown as Response;
}
