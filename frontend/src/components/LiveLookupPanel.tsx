import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, fetchLiveBoards, fetchLiveSearchSources, lookupLive } from "../api";
import {
  formatDateTime,
  liveRowInArea,
  relevanceTooltip,
  roleMatchClass,
  roleMatchLabel,
  safeUrl,
  workModeLabel,
} from "../format";
import { LiveSearchPanel } from "./LiveSearchPanel";
import { Loading } from "./Status";
import type { LiveBoard, LiveLookupItem, LiveLookupResult, LiveSearchSource, Relevance } from "../types";

/** Maximum UI lifetime of one live result set (M04E brief), as an ABSOLUTE
 * deadline (epoch ms). The deadline — not a lone timer — is the source of
 * truth: timers do not run while a browser tab is suspended or the machine
 * sleeps, and a back/forward-cache restore brings the page back without
 * firing pending timers, so expiry is re-checked on `pageshow` (including
 * persisted BFCache restores) and on `visibilitychange` (wake), and expired
 * results are additionally never rendered. */
const UI_LIFETIME_MS = 15 * 60 * 1000;

interface LiveState {
  sourceKey: string;
  result: LiveLookupResult;
  /** Absolute expiry deadline (Date.now() + UI_LIFETIME_MS armed at lookup
   * INITIATION, when the click starts the action — not at response receipt). */
  expiresAt: number;
}

/**
 * M04E mode-C live lookup control (ADR 0007 C): one explicit click per
 * allowlisted board fetches ONE page from the source right now. Results are
 * transient — they live only in this component's state, are never written to
 * browser storage, and are cleared on ANY in-app navigation (view, page,
 * filter, detail — `params` changes), history traversal, reload, explicit
 * clear, a superseding lookup (immediately when the new lookup starts, not
 * when its response arrives), or at the absolute 15-minute deadline — which
 * is enforced even across browser suspension, sleep and BFCache restores.
 * Nothing here fires on page load, filter changes or background refresh.
 *
 * When the backend has no live-lookup allowlist configured (default config,
 * or the documented rollback), `/live/boards` does not exist (404): the
 * panel then renders nothing, so a disabled capability is a normal operating
 * state, not an error.
 */
export function LiveLookupPanel({ params }: { params: URLSearchParams }) {
  const [boards, setBoards] = useState<LiveBoard[] | null>(null);
  const [boardsError, setBoardsError] = useState<string | null>(null);
  const [searchSources, setSearchSources] = useState<LiveSearchSource[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [live, setLive] = useState<LiveState | null>(null);
  const seq = useRef(0);
  const lifetimeTimer = useRef<number | null>(null);
  const liveRef = useRef<LiveState | null>(null);

  // The server-resolved allowlists are read once; a 404 means the live-lookup
  // surface is disabled (no [live_lookup] allowlist) — hide, don't error.
  useEffect(() => {
    let cancelled = false;
    fetchLiveBoards()
      .then((list) => {
        if (!cancelled) setBoards(list.items);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 404) setBoards([]);
        else setBoardsError(err instanceof Error ? err.message : String(err));
      });
    fetchLiveSearchSources()
      .then((list) => {
        if (!cancelled) setSearchSources(list.items);
      })
      .catch(() => {
        if (!cancelled) setSearchSources([]); // 404 or error: search hidden
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const clear = useCallback(() => {
    seq.current += 1; // invalidate any in-flight response (late-response guard)
    setLive(null);
    setBusy(null);
    setError(null);
    if (lifetimeTimer.current !== null) {
      window.clearTimeout(lifetimeTimer.current);
      lifetimeTimer.current = null;
    }
  }, []);

  // Clear on ANY navigation: `params` is a fresh URLSearchParams on every
  // in-app navigation (view/page/filter/detail via pushState) and on every
  // history traversal (popstate). Reload clears naturally via component
  // state; an explicit clear and a superseding lookup also clear.
  useEffect(() => {
    clear();
  }, [params, clear]);

  useEffect(() => {
    liveRef.current = live;
  }, [live]);

  // Absolute-deadline re-check on page restoration and wake: `pageshow`
  // fires on BFCache (back/forward cache) restores too (persisted), and
  // `visibilitychange` fires when a suspended tab or a sleeping machine
  // becomes visible again. Pending timers may not have run in between, so
  // the wall-clock deadline is re-evaluated here; expired results are
  // cleared and can never reappear after restoration or wake.
  useEffect(() => {
    const recheckDeadline = () => {
      const current = liveRef.current;
      if (current !== null && Date.now() >= current.expiresAt) clear();
    };
    window.addEventListener("pageshow", recheckDeadline);
    document.addEventListener("visibilitychange", recheckDeadline);
    return () => {
      window.removeEventListener("pageshow", recheckDeadline);
      document.removeEventListener("visibilitychange", recheckDeadline);
    };
  }, [clear]);

  // UI lifetime timer armed against the absolute deadline (fallback for the
  // normal, visible-tab case; restoration/wake is covered by the re-check
  // above and by the render guard below).
  useEffect(() => {
    if (!live) return;
    const remaining = live.expiresAt - Date.now();
    if (remaining <= 0) {
      setLive(null);
      return;
    }
    lifetimeTimer.current = window.setTimeout(() => setLive(null), remaining);
    return () => {
      if (lifetimeTimer.current !== null) window.clearTimeout(lifetimeTimer.current);
      lifetimeTimer.current = null;
    };
  }, [live]);

  const onLookup = async (key: string) => {
    const my = ++seq.current;
    // A superseding lookup clears the previous result set IMMEDIATELY (not
    // when the new response arrives); the seq guard still drops late
    // responses from cleared/superseded lookups.
    setLive(null);
    setBusy(key);
    setError(null);
    // The transient lifetime is ABSOLUTE from lookup INITIATION (not from
    // response receipt): the deadline is armed when the click starts the
    // action, so a slow response cannot extend the 15-minute window.
    const expiresAt = Date.now() + UI_LIFETIME_MS;
    try {
      const result = await lookupLive(key);
      if (my !== seq.current) return; // cleared or superseded meanwhile
      setLive({ sourceKey: key, result, expiresAt });
    } catch (err) {
      if (my !== seq.current) return;
      const detail = err instanceof ApiError ? `${err.status} ${err.message}` : String(err);
      const refused =
        err instanceof ApiError && (err.status === 403 || err.status === 404 || err.status === 422);
      setError(
        `Live lookup request failed (${detail}).${
          refused ? " Refused before any request — nothing was sent or charged." : ""
        } Nothing was kept.`,
      );
      setLive(null);
    } finally {
      if (my === seq.current) setBusy(null);
    }
  };

  // Live-lookup surface disabled (neither allowlist present): render nothing.
  if (boards !== null && boards.length === 0 && searchSources.length === 0 && !boardsError)
    return null;

  // Render guard: an expired result set is never displayed, even if no timer
  // or event has fired yet (suspension, sleep, BFCache restore).
  const visible = live !== null && Date.now() < live.expiresAt ? live : null;

  return (
    <section className="live-panel" aria-label="Live lookup (transient)">
      <div className="live-head">
        <h2>Live lookup</h2>
        <p className="live-note">
          One click fetches one page from the source right now. Results are transient: they are not
          saved to your catalog, are cleared on navigation or reload, and disappear after 15 minutes.
          The list below remains your saved local catalog.
        </p>
      </div>
      {boardsError && (
        <div className="state state-error" role="alert">
          live boards: {boardsError}
        </div>
      )}
      {boards && boards.length > 0 && (
        <div className="live-controls" role="group" aria-label="Live lookup boards">
          {boards.map((b) => (
            <button
              key={b.key}
              type="button"
              className="tab"
              disabled={busy !== null}
              aria-busy={busy === b.key}
              onClick={() => void onLookup(b.key)}
            >
              {busy === b.key ? `Looking up ${b.display_name}…` : `Look up ${b.display_name} now`}
            </button>
          ))}
          {visible && (
            <button type="button" className="tab" onClick={clear}>
              Clear live results
            </button>
          )}
        </div>
      )}
      {/* M04F: source-specific live search (Careers Denmark) beside the board
          action, in the same transient live lookup area. */}
      <LiveSearchPanel params={params} sources={searchSources} />
      {busy && <Loading label={`Fetching one page from ${busy}…`} />}
      {error && (
        <div className="state state-error" role="alert">
          {error}
        </div>
      )}
      {visible && <LiveResults state={visible} />}
    </section>
  );
}

function LiveResults({ state }: { state: LiveState }) {
  const r = state.result;
  const sourceUrl = safeUrl(r.source.url);
  // M06A.1: transient in-place controls, local to THIS result set — sorting,
  // the "In my area" filter and explanation disclosure never touch the
  // catalog URL, extend the result lifetime or repeat the provider action.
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
        {shown.length} shown of {r.rows_returned} returned
        {r.rejected_count > 0 ? `, ${r.rejected_count} rejected` : ""}
        {r.bounded ? " · capped page (more may exist)" : ""} · one page only — not a complete
        traversal · transient, not saved
      </p>
      {ranked && (r.status === "ok" || r.status === "all_rejected") && (
        <div className="live-controls" role="group" aria-label="Live result display controls">
          <label className="live-sort-label">
            Order{" "}
            <select
              className="filter-select"
              value={order}
              onChange={(e) => setOrder(e.target.value as "returned" | "relevance")}
              aria-label="Live result order"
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
          Cooling down: the source&apos;s shared pacing needs about{" "}
          {Math.max(1, Math.ceil(r.retry_after_seconds ?? 0))}s more. No request was sent.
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
              Lookup failed ({r.error_kind ?? "error"}
              {r.retry_after_seconds != null
                ? ` — retry after about ${Math.max(1, Math.ceil(r.retry_after_seconds))}s`
                : ""}
              ). The attempt was accounted for (charged to the request ledger:{" "}
              {r.accounted_attempts} attempt{r.accounted_attempts === 1 ? "" : "s"}, {r.http_requests}{" "}
              HTTP request{r.http_requests === 1 ? "" : "s"}); no results are kept.
            </>
          ) : (
            <>
              Lookup refused before any request ({r.error_kind ?? "error"}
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
        <p className="state state-empty">The source returned no postings on this page.</p>
      )}
      {r.status === "ok" && (
        <ul className="live-list">
          {shown.map((item) => (
            <LiveResultRow key={item.ordinal} item={item} fallbackEmployer={r.source.name} />
          ))}
        </ul>
      )}
    </div>
  );
}

/** M06A.1: apply the in-memory order/filter to rows already in memory. */
export function displayLiveItems<T extends { ordinal: number; relevance: Relevance | null }>(
  items: T[],
  order: "returned" | "relevance",
  inAreaOnly: boolean,
  ranked: boolean,
): T[] {
  let out = inAreaOnly ? items.filter((i) => liveRowInArea(i)) : [...items];
  if (order === "relevance" && ranked) {
    out = [...out].sort((a, b) => compareSortKeys(a.relevance?.sort_key, b.relevance?.sort_key));
  }
  return out;
}

function compareSortKeys(a: number[] | undefined, b: number[] | undefined): number {
  const aa = a ?? [];
  const bb = b ?? [];
  for (let i = 0; i < Math.max(aa.length, bb.length); i++) {
    const d = (aa[i] ?? 0) - (bb[i] ?? 0);
    if (d !== 0) return d;
  }
  return 0;
}

function LiveResultRow({ item, fallbackEmployer }: { item: LiveLookupItem; fallbackEmployer: string }) {
  const listing = safeUrl(item.listing_url);
  const apply = safeUrl(item.apply_url);
  return (
    <li className="live-item">
      <div className="live-title">{item.title}</div>
      <div className="live-detail">
        {item.employer_label ?? fallbackEmployer} ·{" "}
        {item.location_text ?? item.geography_text ?? "workplace unknown"}{" "}
        <span className={`badge badge-mode-${item.work_mode}`}>{workModeLabel(item.work_mode)}</span>{" "}
        <span className="badge badge-unknown">{item.employment_type ?? "employment type unknown"}</span>
      </div>
      {item.relevance && (
        <div
          className="relevance-line"
          title={relevanceTooltip(item.relevance)}
        >
          <span className={roleMatchClass(item.relevance.role_match)}>
            {roleMatchLabel(item.relevance.role_match)}
          </span>
          <span className="relevance-reasons">{item.relevance.reasons.join(" · ")}</span>
        </div>
      )}
      {(listing || apply) && (
        <div className="live-links">
          {listing && (
            <a href={listing} target="_blank" rel="noreferrer noopener">
              Original listing
            </a>
          )}
          {apply && (
            <a href={apply} target="_blank" rel="noreferrer noopener">
              Apply on the source site
            </a>
          )}
        </div>
      )}
    </li>
  );
}
