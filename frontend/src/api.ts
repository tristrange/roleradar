import type {
  AvailabilityMode,
  CatalogSummary,
  DenmarkEligibility,
  DiscoveryAge,
  EmploymentSignal,
  IngestionRunList,
  Job,
  JobList,
  LiveBoardList,
  LiveLookupResult,
  LiveSearchArea,
  LiveSearchResult,
  LiveSearchSourceList,
  Order,
  ReviewActionResult,
  ReviewList,
  ReviewTab,
  RoleFamily,
  SenioritySignal,
  SourceHealthList,
  View,
  WorkMode,
} from "./types";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    ...init,
    headers: { Accept: "application/json", ...(init?.headers ?? {}) },
    // Live lookup responses must never be cached by the browser.
    cache: "no-store",
  });
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const body: unknown = await resp.json();
      if (body && typeof body === "object" && "detail" in body) {
        const d = (body as { detail: unknown }).detail;
        if (typeof d === "string") detail = d;
        else if (d && typeof d === "object" && "message" in d) {
          // Structured error (e.g. the 409 not-in-discovery-feed state): show
          // the message and the retained-inspection note readably.
          const o = d as { message?: unknown; inspect_note?: unknown };
          detail = [o.message, o.inspect_note].filter((v) => typeof v === "string").join(" ");
        } else {
          detail = JSON.stringify(d);
        }
      }
    } catch {
      // keep the status-line detail
    }
    throw new ApiError(resp.status, detail);
  }
  return (await resp.json()) as T;
}

async function getJson<T>(path: string): Promise<T> {
  return requestJson<T>(path);
}

export interface JobsQuery {
  view: View;
  q: string;
  source: string;
  workMode: WorkMode | "";
  // M05C: the eligibility filter is separate from work mode (the API applies
  // it to the classified Denmark eligibility of the projection).
  eligibility: DenmarkEligibility | "";
  // M05C evidence filters (shared classifier categories, incl. "unknown").
  family: RoleFamily | "";
  seniority: SenioritySignal | "";
  employment: EmploymentSignal | "";
  // M05C discovery age in days ("7" | "30"); "" = any time.
  age: DiscoveryAge | "";
  limit: number;
  offset: number;
  availability: AvailabilityMode;
  // M06A opt-in ordering; "newest" (default) keeps the current behavior.
  order: Order;
}

export function jobsPath(query: JobsQuery): string {
  const p = new URLSearchParams();
  if (query.view !== "all") p.set("view", query.view);
  const q = query.q.trim();
  if (q) p.set("q", q);
  if (query.source) p.set("source", query.source);
  if (query.workMode) p.set("work_mode", query.workMode);
  if (query.eligibility) p.set("eligibility", query.eligibility);
  if (query.family) p.set("role_family", query.family);
  if (query.seniority) p.set("seniority_signal", query.seniority);
  if (query.employment) p.set("employment_signal", query.employment);
  if (query.age) p.set("discovered_within_days", query.age);
  if (query.availability === "inspect") p.set("availability", "inspect");
  if (query.order === "relevance") p.set("order", "relevance");
  p.set("limit", String(query.limit));
  p.set("offset", String(query.offset));
  return `/jobs?${p.toString()}`;
}

export const fetchJobs = (query: JobsQuery): Promise<JobList> => getJson<JobList>(jobsPath(query));
export const fetchJob = (
  id: number,
  order: Order = "newest",
  availability: AvailabilityMode = "discoverable",
  // M05A: "list" scopes the detail to the same projection the list row used.
  presentation: "list" | "inspect" | null = null,
): Promise<Job> => {
  // M06A.1/M05A: carry the list's order, availability scope and presentation
  // so the detail reproduces the list row at the same clock.
  const p = new URLSearchParams();
  if (order === "relevance") p.set("order", "relevance");
  if (availability === "inspect") p.set("availability", "inspect");
  if (presentation) p.set("presentation", presentation);
  const qs = p.toString();
  return getJson<Job>(`/jobs/${id}${qs ? `?${qs}` : ""}`);
};
export const fetchSummary = (): Promise<CatalogSummary> => getJson<CatalogSummary>("/catalog/summary");
export const fetchRuns = (limit = 10): Promise<IngestionRunList> =>
  getJson<IngestionRunList>(`/ingestion-runs?limit=${limit}`);
export const fetchSources = (): Promise<SourceHealthList> => getJson<SourceHealthList>("/sources");

// M04E mode-C live lookup: only ever dispatched by an explicit click.
export const fetchLiveBoards = (): Promise<LiveBoardList> => getJson<LiveBoardList>("/live/boards");
export const lookupLive = (source: string): Promise<LiveLookupResult> =>
  requestJson<LiveLookupResult>("/live/lookup", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source }),
  });

// M04F mode-C live search: only ever dispatched by an explicit Search submit.
export const fetchLiveSearchSources = (): Promise<LiveSearchSourceList> =>
  getJson<LiveSearchSourceList>("/live/search-sources");
export const searchLive = (req: {
  source: string;
  query: string;
  area: LiveSearchArea;
  pages: number;
}): Promise<LiveSearchResult> =>
  requestJson<LiveSearchResult>("/live/search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });

// --- M07A personal vacancy review (ADR 0008) ---------------------------------
// Review reads plus the three mutation endpoints. Mutations always send the
// server-issued opaque basis / undo receipt in a JSON body; they never touch
// the URL, browser history or browser storage.

export const fetchReview = (tab: ReviewTab, limit: number, offset: number): Promise<ReviewList> =>
  getJson<ReviewList>(`/review?tab=${tab}&limit=${limit}&offset=${offset}`);

export const putVacancyDecision = (
  jobId: number,
  state: "saved" | "dismissed" | "unreviewed",
  basis: string,
): Promise<ReviewActionResult> =>
  requestJson<ReviewActionResult>(`/review/vacancies/${jobId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ state, basis }),
  });

export const putDecisionRestore = (decisionId: number, basis: string): Promise<ReviewActionResult> =>
  requestJson<ReviewActionResult>(`/review/decisions/${decisionId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ state: "unreviewed", basis }),
  });

export const postReviewUndo = (receipt: string): Promise<ReviewActionResult> =>
  requestJson<ReviewActionResult>("/review/undo", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ receipt }),
  });
