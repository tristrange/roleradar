import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, searchLive } from "../api";
import {
  formatDateTime,
  relevanceTooltip,
  roleMatchClass,
  roleMatchLabel,
  safeUrl,
  workModeLabel,
} from "../format";
import { displayLiveItems } from "./LiveLookupPanel";
import { Loading } from "./Status";
import type { LiveSearchArea, LiveSearchItem, LiveSearchResult, LiveSearchSource } from "../types";

/** Maximum UI lifetime of one live search result set (M04F brief), as an
 * ABSOLUTE deadline (epoch ms) — same rule as the board lookup: expiry is
 * re-checked on `pageshow` (BFCache restore) and `visibilitychange` (wake),
 * and expired results are never rendered. */
const UI_LIFETIME_MS = 15 * 60 * 1000;

const QUERY_MAX = 120;

interface SearchState {
  sourceKey: string;
  result: LiveSearchResult;
  /** Absolute expiry deadline (Date.now() + UI_LIFETIME_MS armed at search
   * INITIATION, when the Search action starts — not at response receipt). */
  expiresAt: number;
}

/**
 * M04F Careers Denmark live search (ADR 0007 C): a compact form in the live
 * lookup area. The keyword term is sent to Careers Denmark ONLY when Search
 * is pressed (never on load, filter or navigation); the query, cursors,
 * results and session IDs stay in component state — never in the URL,
 * browser storage or any request other than the search POST itself.
 *
 * Results are transient: cleared on ANY in-app navigation, history
 * traversal, reload, explicit clear, a superseding search, or at the absolute
 * 15-minute deadline (enforced across wake and BFCache restores). When the
 * backend has no search allowlist, `/live/search-sources` 404s and the form
 * is hidden — a disabled capability is a normal state, not an error.
 */
export function LiveSearchPanel({
  params,
  sources,
}: {
  params: URLSearchParams;
  /** Server-resolved search allowlist (fetched by the parent panel). */
  sources: LiveSearchSource[];
}) {
  const [query, setQuery] = useState("");
  const [area, setArea] = useState<LiveSearchArea>("copenhagen");
  const [pages, setPages] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState<SearchState | null>(null);
  const seq = useRef(0);
  const lifetimeTimer = useRef<number | null>(null);
  const searchRef = useRef<SearchState | null>(null);

  const clear = useCallback(() => {
    seq.current += 1; // invalidate any in-flight response (late-response guard)
    setSearch(null);
    setError(null);
    // Reset the busy state too: the panel stays mounted across navigation, and
    // the in-flight request's `finally` skips setBusy(false) once its sequence
    // no longer matches — without this the Search button would stay disabled.
    setBusy(false);
    if (lifetimeTimer.current !== null) {
      window.clearTimeout(lifetimeTimer.current);
      lifetimeTimer.current = null;
    }
  }, []);

  // Clear on ANY navigation (fresh `params` on every pushState and popstate),
  // on reload (component state), explicit clear, or a superseding search.
  useEffect(() => {
    clear();
  }, [params, clear]);

  useEffect(() => {
    searchRef.current = search;
  }, [search]);

  // Absolute-deadline re-check on page restoration and wake.
  useEffect(() => {
    const recheckDeadline = () => {
      const current = searchRef.current;
      if (current !== null && Date.now() >= current.expiresAt) clear();
    };
    window.addEventListener("pageshow", recheckDeadline);
    document.addEventListener("visibilitychange", recheckDeadline);
    return () => {
      window.removeEventListener("pageshow", recheckDeadline);
      document.removeEventListener("visibilitychange", recheckDeadline);
    };
  }, [clear]);

  // UI lifetime timer armed against the absolute deadline.
  useEffect(() => {
    if (!search) return;
    const remaining = search.expiresAt - Date.now();
    if (remaining <= 0) {
      setSearch(null);
      return;
    }
    lifetimeTimer.current = window.setTimeout(() => setSearch(null), remaining);
    return () => {
      if (lifetimeTimer.current !== null) window.clearTimeout(lifetimeTimer.current);
      lifetimeTimer.current = null;
    };
  }, [search]);

  const onSearch = async (sourceKey: string) => {
    const term = query.trim();
    if (!term || term.length > QUERY_MAX || busy) return;
    const my = ++seq.current;
    // A superseding search clears the previous result set IMMEDIATELY.
    setSearch(null);
    setError(null);
    setBusy(true);
    // The transient lifetime is ABSOLUTE from search INITIATION (not from
    // response receipt): the deadline is armed when the Search action starts,
    // so a slow response cannot extend the 15-minute window.
    const expiresAt = Date.now() + UI_LIFETIME_MS;
    try {
      const result = await searchLive({ source: sourceKey, query: term, area, pages });
      if (my !== seq.current) return; // cleared or superseded meanwhile
      setSearch({ sourceKey, result, expiresAt });
    } catch (err) {
      if (my !== seq.current) return;
      const detail = err instanceof ApiError ? `${err.status} ${err.message}` : String(err);
      const refused =
        err instanceof ApiError && (err.status === 403 || err.status === 404 || err.status === 422);
      setError(
        `Live search request failed (${detail}).${
          refused ? " Refused before any request — nothing was sent or charged." : ""
        } Nothing was kept.`,
      );
      setSearch(null);
    } finally {
      if (my === seq.current) setBusy(false);
    }
  };

  // Live-search surface disabled (no allowlist): render nothing.
  if (sources.length === 0) return null;

  // Render guard: an expired result set is never displayed.
  const visible = search !== null && Date.now() < search.expiresAt ? search : null;

  return (
    <div className="live-search" aria-label="Careers Denmark live search">
      <form
        className="live-search-form"
        onSubmit={(e) => {
          e.preventDefault();
          void onSearch(sources[0].key);
        }}
      >
          <label className="live-search-label" htmlFor="live-search-query">
            Job keywords
            <span className="live-search-hint">
              {" "}
              — sent to {sources[0].display_name} only when you press Search; not stored
            </span>
          </label>
          <input
            id="live-search-query"
            className="live-search-input"
            type="text"
            value={query}
            maxLength={QUERY_MAX}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="e.g. software engineer"
            autoComplete="off"
          />
          <label className="live-search-label" htmlFor="live-search-area">
            Area
          </label>
          <select
            id="live-search-area"
            className="live-search-input"
            value={area}
            onChange={(e) => setArea(e.target.value as LiveSearchArea)}
          >
            <option value="copenhagen">Copenhagen area</option>
            <option value="denmark">Broader Denmark</option>
          </select>
          <label className="live-search-label" htmlFor="live-search-pages">
            Pages
          </label>
          <select
            id="live-search-pages"
            className="live-search-input"
            value={pages}
            onChange={(e) => setPages(Number(e.target.value))}
          >
            <option value={1}>1 page</option>
            <option value={2}>2 pages</option>
          </select>
          <button type="submit" className="tab" disabled={busy || !query.trim()}>
            {busy ? "Searching…" : `Search ${sources[0].display_name} now`}
          </button>
          {visible && (
            <button type="button" className="tab" onClick={clear}>
              Clear live results
            </button>
          )}
      </form>
      {/* One Search action is a bounded MULTI-request MCP action (session
          initialize + notification + up to two search POSTs) — not one request. */}
      {busy && <Loading label="Searching Careers Denmark (one bounded multi-request action)…" />}
      {error && (
        <div className="state state-error" role="alert">
          {error}
        </div>
      )}
      {visible && <SearchResults state={visible} />}
    </div>
  );
}

function areaLabel(label: string): string {
  if (label === "area") return "Copenhagen area";
  if (label === "denmark") return "Denmark";
  return "workplace unresolved";
}

function SearchResults({ state }: { state: SearchState }) {
  const r = state.result;
  const sourceUrl = safeUrl(r.source.url);
  // M06A.1: transient in-place controls, local to THIS search result set —
  // sorting, the "In my area" filter and explanation disclosure run on rows
  // already in memory and never repeat the provider action.
  const [order, setOrder] = useState<"returned" | "relevance">("returned");
  const [inAreaOnly, setInAreaOnly] = useState(false);
  const ranked = r.items.some((i) => i.relevance !== null);
  const shown = displayLiveItems(r.items, order, inAreaOnly, ranked);
  return (
    <div className="live-results" aria-live="polite">
      <p className="live-meta">
        Live results from{" "}
        {sourceUrl ? (
          <a href={sourceUrl} target="_blank" rel="noreferrer noopener">
            {r.source.name}
          </a>
        ) : (
          r.source.name
        )}{" "}
        ({r.source.key}) · looked up {r.looked_up_at ? formatDateTime(r.looked_up_at) : "—"} ·{" "}
        {shown.length} shown of {r.rows_returned} returned of {r.raw_rows} raw
        {r.rejected_count > 0 ? `, ${r.rejected_count} rejected` : ""}
        {r.duplicate_count > 0 ? `, ${r.duplicate_count} duplicates` : ""}
        {r.filtered_count > 0 ? `, ${r.filtered_count} outside the selected area` : ""}
        {" · "}
        {r.pages_fetched} page{r.pages_fetched === 1 ? "" : "s"}
        {r.capped ? " · capped (more may exist)" : ""}
        {r.later_page_failed ? ` · a later page failed (${r.stop_reason ?? "page_failed"})` : ""}
        {r.stop_reason && !r.later_page_failed && r.stop_reason !== "exhausted"
          ? ` · stopped: ${r.stop_reason}`
          : ""}{" "}
        · transient, not saved · {r.accounted_attempts} accounted attempt
        {r.accounted_attempts === 1 ? "" : "s"}, {r.tool_calls} tool call
        {r.tool_calls === 1 ? "" : "s"}, {r.http_requests} HTTP request
        {r.http_requests === 1 ? "" : "s"}
      </p>
      {ranked && (r.status === "ok" || r.status === "partial") && (
        <div className="live-controls" role="group" aria-label="Live search display controls">
          <label className="live-sort-label">
            Order{" "}
            <select
              className="filter-select"
              value={order}
              onChange={(e) => setOrder(e.target.value as "returned" | "relevance")}
              aria-label="Live search result order"
            >
              <option value="returned">Returned order</option>
              <option value="relevance">Relevance</option>
            </select>
          </label>
          <label className="live-sort-label">
            <input
              type="checkbox"
              checked={inAreaOnly}
              onChange={(e) => setInAreaOnly(e.target.checked)}
            />{" "}
            In my area
          </label>
        </div>
      )}
      {r.status === "cooldown" && (
        <p className="state state-empty">
          Cooling down: shared pacing or a provider embargo needs about{" "}
          {Math.max(1, Math.ceil(r.retry_after_seconds ?? 0))}s more. No request was sent or
          charged.
        </p>
      )}
      {r.status === "busy" && (
        <p className="state state-empty">
          Another lookup or an ingestion pass is running right now. No request was sent.
        </p>
      )}
      {r.status === "error" && (
        <p className="state state-error" role="alert">
          {r.dispatched ? (
            <>
              Search failed ({r.error_kind ?? "error"}
              {r.retry_after_seconds != null
                ? ` — retry after about ${Math.max(1, Math.ceil(r.retry_after_seconds))}s`
                : ""}
              ). The attempt was accounted for (charged to the request ledger); no results are kept.
            </>
          ) : (
            <>
              Search refused before any request ({r.error_kind ?? "error"}
              {r.retry_after_seconds != null
                ? ` — retry after about ${Math.max(1, Math.ceil(r.retry_after_seconds))}s`
                : ""}
              ). Nothing was sent or charged; no results are kept.
            </>
          )}
        </p>
      )}
      {r.embargo_persistence === "unresolved" && (
        <p className="state state-error" role="alert">
          The provider embargo could NOT be persisted to any durable storage (database and recovery
          marker both failed). It is held in memory for this session only — NOT restart-safe — and
          needs intervention (check the configured embargo marker directory).
        </p>
      )}
      {r.embargo_persistence === "recovery_marker" && (
        <p className="state state-empty">
          The provider embargo was recorded via a fail-closed recovery marker on disk (restart-safe);
          the database row is still pending and retried on later actions.
        </p>
      )}
      {r.status === "empty" && (
        <p className="state state-empty">The source returned zero postings for this search.</p>
      )}
      {r.status === "all_rejected" && (
        <p className="state state-empty">
          The source returned {r.raw_rows} row{r.raw_rows === 1 ? "" : "s"} but every row was
          rejected during validation. No results are kept.
        </p>
      )}
      {r.status === "filtered_empty" && (
        <p className="state state-empty">
          {r.raw_rows} row{r.raw_rows === 1 ? "" : "s"} came back, but none match the selected area
          (or are not explicit geographic mismatches). Nothing to show.
        </p>
      )}
      {(r.status === "ok" || r.status === "partial") && (
        <ul className="live-list">
          {shown.map((item) => (
            <SearchResultRow key={item.ordinal} item={item} fallbackEmployer={r.source.name} />
          ))}
        </ul>
      )}
    </div>
  );
}

function SearchResultRow({
  item,
  fallbackEmployer,
}: {
  item: LiveSearchItem;
  fallbackEmployer: string;
}) {
  const listing = safeUrl(item.listing_url);
  const apply = safeUrl(item.apply_url);
  return (
    <li className="live-item">
      <div className="live-title">{item.title}</div>
      <div className="live-detail">
        {item.employer_label ?? fallbackEmployer}
        {item.upstream_source ? ` · via ${item.upstream_source}` : ""} ·{" "}
        {item.location_text ?? "workplace unknown"}{" "}
        <span className="badge badge-unknown">{areaLabel(item.area_label)}</span>{" "}
        <span className={`badge badge-mode-${item.work_mode}`}>{workModeLabel(item.work_mode)}</span>{" "}
        {/* Missing facts are shown as unknown, never omitted or
            inferred: search results carry no documented employment
            type, seniority or remote/Denmark eligibility evidence —
            a Danish workplace is workplace evidence only. */}
        <span className="badge badge-unknown">{item.employment_type ?? "employment type unknown"}</span>{" "}
        <span className="badge badge-unknown">seniority unknown</span>{" "}
        <span className="badge badge-unknown">remote eligibility unknown</span>
        {item.published_at && <span> · posted {item.published_at.slice(0, 10)} (upstream)</span>}
      </div>
      {item.relevance && (
        <div className="relevance-line" title={relevanceTooltip(item.relevance)}>
          <span className={roleMatchClass(item.relevance.role_match)}>
            {roleMatchLabel(item.relevance.role_match)}
          </span>
          <span className="relevance-reasons">{item.relevance.reasons.join(" · ")}</span>
        </div>
      )}
      {listing && (
        <div className="live-links">
          <a href={listing} target="_blank" rel="noreferrer noopener">
            Original listing
          </a>
          {apply && apply !== listing && (
            <a href={apply} target="_blank" rel="noreferrer noopener">
              Apply on the source site
            </a>
          )}
        </div>
      )}
    </li>
  );
}
