import type {
  AvailabilityMode,
  CatalogSummary,
  IngestionRunList,
  Job,
  JobList,
  LiveBoardList,
  LiveLookupResult,
  LiveSearchArea,
  LiveSearchResult,
  LiveSearchSourceList,
  Order,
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
        detail = typeof d === "string" ? d : JSON.stringify(d);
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
): Promise<Job> => {
  // M06A.1: carry the list's availability scope so the detail relevance
  // explanation is computed over the same population as the list.
  const p = new URLSearchParams();
  if (order === "relevance") p.set("order", "relevance");
  if (availability === "inspect") p.set("availability", "inspect");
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
