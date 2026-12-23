import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, searchLive } from "../api";
import { LiveResultSet, nextLiveResultSetId, type LiveResultState } from "./LiveResults";
import type { LiveSearchArea, LiveSearchSource } from "../types";
import "../secondary/secondary.css";

/** Maximum UI lifetime of one live search result set (M04F brief), as an
 * ABSOLUTE deadline (epoch ms) — same rule as the board lookup: expiry is
 * re-checked on `pageshow` (BFCache restore) and `visibilitychange` (wake),
 * and expired results are never rendered. */
const UI_LIFETIME_MS = 15 * 60 * 1000;

const QUERY_MAX = 120;

/** Why a result set was cleared — only explicit user clears and expiry show
 * a notice; navigation and superseding actions clear silently. */
type ClearReason = "navigation" | "user" | "expired" | "superseded";

/**
 * M05D Live search workspace, part 2 — the keyword search (M04F Careers
 * Denmark live search, ADR 0007 C): a keyword + area form with the current
 * bounded page choice (1–2 pages). The keyword term is sent to the selected
 * search source ONLY when Search is pressed — never on load, typing, area or
 * page changes, filtering, sorting, expanding or navigation. The query,
 * cursors, results and session IDs stay in component state — never in the
 * URL, browser storage or any request other than the search POST itself.
 *
 * The Copenhagen area action requires a supported in-area workplace, so it
 * can exclude unresolved locations; on scoped empty/partial outcomes the
 * results offer "Prepare a broader Denmark search", which only selects the
 * broader area in the form — an explicit Search press is still required
 * before anything is dispatched.
 *
 * When the backend has no search allowlist, `/live/search-sources` 404s and
 * the section is hidden — a disabled capability is a normal state, not an
 * error. The parent panel (`LiveLookupPanel`) renders the combined
 * unavailable state when BOTH surfaces are disabled.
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
  const [notice, setNotice] = useState<string | null>(null);
  const [search, setSearch] = useState<LiveResultState | null>(null);
  const seq = useRef(0);
  const lifetimeTimer = useRef<number | null>(null);
  const searchRef = useRef<LiveResultState | null>(null);
  const submitRef = useRef<HTMLButtonElement | null>(null);

  const clear = useCallback((reason: ClearReason) => {
    seq.current += 1; // invalidate any in-flight response (late-response guard)
    setSearch(null);
    setError(null);
    // Reset the busy state too: the panel stays mounted across navigation, and
    // the in-flight request's `finally` skips setBusy(false) once its sequence
    // no longer matches — without this the Search button would stay disabled.
    setBusy(false);
    if (reason === "user") setNotice("Live search results cleared — nothing is kept.");
    else if (reason === "expired")
      setNotice(
        "Live search results expired after the 15-minute lifetime and were removed — press Search again to fetch fresh results.",
      );
    else setNotice(null);
    if (lifetimeTimer.current !== null) {
      window.clearTimeout(lifetimeTimer.current);
      lifetimeTimer.current = null;
    }
  }, []);

  // Clear on ANY navigation (fresh `params` on every pushState and popstate),
  // on reload (component state), explicit clear, or a superseding search.
  useEffect(() => {
    clear("navigation");
  }, [params, clear]);

  useEffect(() => {
    searchRef.current = search;
  }, [search]);

  // Absolute-deadline re-check on page restoration and wake.
  useEffect(() => {
    const recheckDeadline = () => {
      const current = searchRef.current;
      if (current !== null && Date.now() >= current.expiresAt) clear("expired");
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
      clear("expired");
      return;
    }
    lifetimeTimer.current = window.setTimeout(() => clear("expired"), remaining);
    return () => {
      if (lifetimeTimer.current !== null) window.clearTimeout(lifetimeTimer.current);
      lifetimeTimer.current = null;
    };
  }, [search, clear]);

  const onSearch = async (sourceKey: string) => {
    const term = query.trim();
    if (!term || term.length > QUERY_MAX || busy) return;
    // A superseding search clears the previous result set IMMEDIATELY.
    // Capture the sequence AFTER the clear, which itself invalidates any
    // earlier in-flight response.
    clear("superseded");
    const my = ++seq.current;
    setBusy(true);
    // The transient lifetime is ABSOLUTE from search INITIATION (not from
    // response receipt): the deadline is armed when the Search action starts,
    // so a slow response cannot extend the 15-minute window.
    const expiresAt = Date.now() + UI_LIFETIME_MS;
    try {
      const result = await searchLive({ source: sourceKey, query: term, area, pages });
      if (my !== seq.current) return; // cleared or superseded meanwhile
      setSearch({ id: nextLiveResultSetId(), kind: "search", sourceKey, area, result, expiresAt });
    } catch (err) {
      if (my !== seq.current) return;
      const detail = err instanceof ApiError ? `${err.status} ${err.message}` : String(err);
      const refused =
        err instanceof ApiError && (err.status === 403 || err.status === 404 || err.status === 422);
      setError(
        `Live search request failed (${detail}).${
          refused ? " Refused before any request — nothing was sent or charged." : ""
        } Nothing was kept. Press Search again to retry explicitly.`,
      );
      setSearch(null);
    } finally {
      if (my === seq.current) setBusy(false);
    }
  };

  /** The broader-Denmark suggestion PREPARES the form only: it selects the
   * broader area and focuses Search — nothing is dispatched until the user
   * explicitly submits. */
  const prepareBroaderDenmark = useCallback(() => {
    setArea("denmark");
    setNotice(
      "Broader Denmark selected in the form — press Search to send it. No request has been sent.",
    );
    submitRef.current?.focus();
  }, []);

  // Live-search surface disabled (no allowlist): render nothing. The parent
  // handles the both-disabled unavailable state.
  if (sources.length === 0) return null;

  // Render guard: an expired result set is never displayed.
  const visible = search !== null && Date.now() < search.expiresAt ? search : null;

  const src = sources[0];

  return (
    <section className="rr-card" aria-labelledby="live-search-heading">
      <h3 id="live-search-heading" className="rr-card-title">
        Keyword search — {src.display_name}
      </h3>
      <p className="rr-card-note">
        A keyword search runs directly against {src.display_name} — a different action from the
        employer-board lookups above. Your keyword goes only to {src.display_name} when you press
        Search, and is never stored.
      </p>
      <form
        className="rr-form"
        onSubmit={(e) => {
          e.preventDefault();
          void onSearch(src.key);
        }}
      >
        <div className="rr-field rr-field-grow">
          <label className="rr-label" htmlFor="live-search-query">
            Job keywords
            <span className="rr-label-hint">
              {" "}
              — sent to {src.display_name} only when you press Search; not stored
            </span>
          </label>
          <input
            id="live-search-query"
            className="rr-input"
            type="text"
            value={query}
            maxLength={QUERY_MAX}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="e.g. software engineer"
            autoComplete="off"
          />
        </div>
        <div className="rr-form-row">
          <div className="rr-field">
            <label className="rr-label" htmlFor="live-search-area">
              Area
            </label>
            <select
              id="live-search-area"
              className="rr-select"
              value={area}
              onChange={(e) => setArea(e.target.value as LiveSearchArea)}
            >
              <option value="copenhagen">Copenhagen area</option>
              <option value="denmark">Broader Denmark</option>
            </select>
          </div>
          <div className="rr-field">
            <label className="rr-label" htmlFor="live-search-pages">
              Pages
            </label>
            <select
              id="live-search-pages"
              className="rr-select"
              value={pages}
              onChange={(e) => setPages(Number(e.target.value))}
              title="Bounded page choice: 1–2 pages of up to 10 rows each"
            >
              <option value={1}>1 page</option>
              <option value={2}>2 pages</option>
            </select>
          </div>
          <div className="rr-field">
            <button
              ref={submitRef}
              type="submit"
              className="rr-btn rr-btn-primary"
              disabled={busy || !query.trim()}
            >
              {busy ? "Searching…" : `Search ${src.display_name} now`}
            </button>
          </div>
        </div>
        {area === "copenhagen" && (
          <p className="rr-hint">
            The Copenhagen area search requires a supported in-area workplace, so it can exclude
            rows with unresolved locations. Broader Denmark searches all of Denmark and never implies
            remote Denmark eligibility.
          </p>
        )}
      </form>
      {/* One Search action is a bounded MULTI-request MCP action (session
          initialize + notification + up to two search POSTs) — not one request. */}
      {busy && (
        <p className="rr-state-notice" role="status">
          Searching {src.display_name} (one bounded multi-request action)…
        </p>
      )}
      {error && (
        <div className="rr-state-error" role="alert">
          <p className="rr-state-body">{error}</p>
        </div>
      )}
      {notice && (
        <p className="rr-state-notice" role="status">
          {notice}
        </p>
      )}
      {!visible && !busy && !error && !notice && (
        <p className="rr-hint">Nothing searched yet — enter keywords and press Search.</p>
      )}
      {visible && (
        <LiveResultSet
          key={visible.id}
          state={visible}
          onClear={() => clear("user")}
          onPrepareBroaderDenmark={prepareBroaderDenmark}
        />
      )}
    </section>
  );
}
