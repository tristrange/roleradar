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
    public readonly code?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

let generation = 0;
// Task 15 correction — concealment aborts in-flight requests, not just their
// responses. Each request combines its own timeout (and caller signal) with
// the CURRENT generation's abort signal; invalidateApiRequests() aborts that
// generation and opens a fresh one, so requests started afterwards are
// unaffected. Late responses were already ignored via the generation check;
// aborting additionally stops the network transfer while the page is
// concealed (ADR 0009: hide and invalidate sensitive views before suspension).
let generationAbort: AbortController = new AbortController();
export const apiAvailability = new EventTarget();

export function invalidateApiRequests(): void {
  generation += 1;
  generationAbort.abort();
  generationAbort = new AbortController();
}

export function isUnavailable(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  // The writer refused the action while reads remain available.
  if (error.status === 503 && error.code === "writer_busy") return false;
  return error.status >= 500 || error.status === 401 || error.status === 403;
}

export async function requestJson<T>(path: string, init?: RequestInit, reportFailure = true): Promise<T> {
  const started = generation;
  const timeout = AbortSignal.timeout(
    path === "/live/search" || path === "/live/lookup" ? 45_000 : 6_000,
  );
  const signals: AbortSignal[] = [generationAbort.signal, timeout];
  if (init?.signal) signals.push(init.signal);
  try {
    const resp = await fetch(path, {
      ...init,
      signal: AbortSignal.any(signals),
      headers: { Accept: "application/json", ...(init?.headers ?? {}) },
      // WebKit can send Origin: null for explicit same-origin mode with no-referrer.
      redirect: "error",
      cache: "no-store",
    });
    if (!resp.ok) {
      let detail = `${resp.status} ${resp.statusText}`;
      let code: string | undefined;
      try {
        const body: unknown = await resp.json();
        if (body && typeof body === "object" && "detail" in body) {
          const d: unknown = body.detail;
          if (d && typeof d === "object" && "error" in d && typeof d.error === "string") {
            code = d.error;
          }
          if (typeof d === "string") detail = d;
          else if (d && typeof d === "object" && "message" in d) {
            const note = "inspect_note" in d ? d.inspect_note : null;
            detail = [d.message, note].filter((v) => typeof v === "string").join(" ");
          } else {
            detail = JSON.stringify(d);
          }
        } else if (
          body &&
          typeof body === "object" &&
          "error" in body &&
          typeof body.error === "string" &&
          "message" in body &&
          typeof body.message === "string"
        ) {
          // M07B application workspace envelope (ADR 0010): a frozen code and
          // a static message at the top level, never an echo of input.
          code = body.error;
          detail = body.message;
        }
      } catch {
        // Keep the HTTP status when the error has no usable JSON body.
      }
      throw new ApiError(resp.status, detail, code);
    }
    return (await resp.json()) as T;
  } catch (error) {
    if (reportFailure && started === generation && isUnavailable(error)) {
      apiAvailability.dispatchEvent(new Event("unavailable"));
    }
    throw error;
  }
}

function getJson<T>(path: string): Promise<T> {
  return requestJson<T>(path);
}

export async function fetchReady(signal: AbortSignal): Promise<string> {
  const body: unknown = await requestJson("/ready", { signal }, false);
  if (!body || typeof body !== "object" || !("status" in body) || body.status !== "ready" ||
      !("release" in body) || typeof body.release !== "string" || !body.release) {
    throw new Error("RoleRadar did not report readiness");
  }
  return body.release;
}

export async function readReviewAfterInterruption(signal: AbortSignal): Promise<void> {
  await requestJson<ReviewList>("/review?tab=saved&limit=1&offset=0", { signal }, false);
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
