import { Fragment, useState } from "react";
import {
  formatDateTime,
  liveRowInArea,
  relevanceTooltip,
  roleMatchClass,
  roleMatchLabel,
  safeUrl,
  suitabilityClass,
  workModeLabel,
} from "../format";
import type {
  LiveLookupItem,
  LiveLookupResult,
  LiveSearchArea,
  LiveSearchItem,
  LiveSearchResult,
  Relevance,
  WorkMode,
} from "../types";
import "../secondary/secondary.css";

/**
 * M05D shared live-result presentation, used by BOTH the employer-board
 * lookup (Veo / Inpay) and the Careers Denmark keyword search. The rows
 * deliberately reuse the retained catalog's row typography, spacing, evidence
 * badges, disclosure and link primitives — while staying clearly live:
 * no canonical ID, no catalog detail route, no provider request on expand.
 *
 * Copenhagen redesign (Task 08): rows render as warm paper cards with neutral
 * monogram initials (never fetched logos), DM Sans body and Lora display
 * typography, scoped rr- prefixed styles from secondary/secondary.css. All
 * transient behavior, attribution, accounting and expiry are unchanged.
 */

let nextResultSetId = 0;

/**
 * Globally unique id for a new transient live result set. The board-lookup
 * and keyword-search panels each keep their own sequence guard, so their
 * local counters can coincide — a shared counter guarantees the DOM IDs
 * derived from `state.id` never collide across simultaneously visible
 * result sets (Codex review, PR #23).
 */
export function nextLiveResultSetId(): number {
  nextResultSetId += 1;
  return nextResultSetId;
}

/** One transient live result set with its ABSOLUTE expiry deadline. */
export interface LiveResultState {
  /** Monotonic result-set id — used as the React key of the result set, so
   * row expansion and display controls can never carry over to another
   * result set (a stale open row key is never reused). */
  id: number;
  kind: "lookup" | "search";
  sourceKey: string;
  /** The submitted area (search result sets only). */
  area?: LiveSearchArea;
  result: LiveLookupResult | LiveSearchResult;
  /** Absolute expiry (epoch ms) armed at action INITIATION. */
  expiresAt: number;
}

/** Unified row model across the two provider kinds. */
export interface LiveRowModel {
  ordinal: number;
  title: string;
  employer: string;
  upstream: string | null;
  location: string | null;
  geography: string | null;
  workMode: WorkMode;
  employment: string | null;
  /** Upstream publication date (day precision) — search rows only. */
  publishedAt: string | null;
  /** "area" | "denmark" | "unresolved" — search rows only. */
  areaLabel: string | null;
  listingUrl: string | null;
  applyUrl: string | null;
  relevance: Relevance | null;
}

export function lookupRowModel(item: LiveLookupItem, fallbackEmployer: string): LiveRowModel {
  return {
    ordinal: item.ordinal,
    title: item.title,
    employer: item.employer_label ?? fallbackEmployer,
    upstream: null,
    location: item.location_text,
    geography: item.geography_text,
    workMode: item.work_mode,
    employment: item.employment_type,
    publishedAt: null,
    areaLabel: null,
    listingUrl: item.listing_url,
    applyUrl: item.apply_url,
    relevance: item.relevance,
  };
}

export function searchRowModel(item: LiveSearchItem, fallbackEmployer: string): LiveRowModel {
  return {
    ordinal: item.ordinal,
    title: item.title,
    employer: item.employer_label ?? fallbackEmployer,
    upstream: item.upstream_source,
    location: item.location_text,
    geography: null,
    workMode: item.work_mode,
    employment: item.employment_type,
    publishedAt: item.published_at,
    areaLabel: item.area_label,
    listingUrl: item.listing_url,
    applyUrl: item.apply_url,
    relevance: item.relevance,
  };
}

/**
 * M06A.1: apply the in-memory order/filter to rows already in memory —
 * sorting, the area filter and expansion never repeat the provider action.
 * Relevance ties break on the session-local ordinal (stable ordinal ties).
 */
export function displayLiveItems<T extends { ordinal: number; relevance: Relevance | null }>(
  items: T[],
  order: "returned" | "relevance",
  inAreaOnly: boolean,
  ranked: boolean,
): T[] {
  let out = inAreaOnly ? items.filter((i) => liveRowInArea(i)) : [...items];
  if (order === "relevance" && ranked) {
    out = [...out].sort(
      (a, b) => compareSortKeys(a.relevance?.sort_key, b.relevance?.sort_key) || a.ordinal - b.ordinal,
    );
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

function areaBadgeLabel(label: string): string {
  if (label === "area") return "Copenhagen area";
  if (label === "denmark") return "Denmark";
  return "workplace unresolved";
}

/** Neutral monogram initials from an employer label — never a fetched logo. */
function monogramInitials(employer: string): string {
  const words = employer
    .replace(/[^\p{L}\p{N} ]/gu, " ")
    .split(/\s+/)
    .filter(Boolean);
  if (words.length === 0) return "?";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[1][0]).toUpperCase();
}

/** One shared live result set: attribution, lookup time, expiry, counts,
 * in-memory display controls, intelligible states, inline row expansion and
 * the detailed request accounting behind a disclosure. */
export function LiveResultSet({
  state,
  onClear,
  onPrepareBroaderDenmark,
}: {
  state: LiveResultState;
  onClear: () => void;
  /** Search only: selects the broader area in the form WITHOUT submitting. */
  onPrepareBroaderDenmark?: () => void;
}) {
  const r = state.result;
  const isSearch = state.kind === "search";
  const search = isSearch ? (r as LiveSearchResult) : null;
  const lookup = isSearch ? null : (r as LiveLookupResult);
  const sourceUrl = safeUrl(r.source.url);
  const rows: LiveRowModel[] = isSearch
    ? (r as LiveSearchResult).items.map((i) => searchRowModel(i, r.source.name))
    : (r as LiveLookupResult).items.map((i) => lookupRowModel(i, r.source.name));

  // Transient in-place display controls, local to THIS result set.
  const [order, setOrder] = useState<"returned" | "relevance">("returned");
  const [inAreaOnly, setInAreaOnly] = useState(false);
  const [openOrdinal, setOpenOrdinal] = useState<number | null>(null);
  const ranked = rows.some((row) => row.relevance !== null);
  const shown = displayLiveItems(rows, order, inAreaOnly, ranked);
  const hiddenLocally = rows.length - shown.length;
  const hasRows = (r.status === "ok" || r.status === "partial") && rows.length > 0;
  // Capped/incomplete responses keep their partial rows visible and say that
  // more may exist.
  const capped = (lookup?.bounded ?? false) || (search?.capped ?? false);
  const incomplete = search?.later_page_failed ?? false;
  // Scoped-empty or partial Copenhagen search: offer preparing the broader
  // Denmark search (prepares the form only — never submits).
  const offerBroaderDenmark =
    isSearch && state.area === "copenhagen" && onPrepareBroaderDenmark !== undefined &&
    (r.status === "empty" || r.status === "filtered_empty" || r.status === "partial");

  return (
    <div className="live-results" aria-live="polite" style={{ marginTop: 16 }}>
      <div style={{ marginBottom: 12 }}>
        <h4 className="rr-card-title" style={{ fontSize: 17, marginBottom: 4 }}>
          Live results —{" "}
          {sourceUrl ? (
            <a href={sourceUrl} target="_blank" rel="noreferrer noopener" className="rr-link" style={{ minHeight: 0, fontSize: "inherit" }}>
              {r.source.name}
            </a>
          ) : (
            r.source.name
          )}{" "}
          <span className="rr-muted" style={{ fontSize: 14, fontWeight: 400 }}>
            ({r.source.key})
          </span>
        </h4>
        <p className="rr-hint" style={{ marginBottom: 4 }}>
          looked up {r.looked_up_at ? formatDateTime(r.looked_up_at) : "—"} ·{" "}
          <span
            className="rr-badge rr-badge-gold"
            title="Absolute 15-minute deadline measured from when the action started — also enforced on wake and back/forward-cache restore"
          >
            expires {formatDateTime(new Date(state.expiresAt).toISOString())}
          </span>{" "}
          · Showing {shown.length} of {r.rows_returned} returned
          {hiddenLocally > 0 ? ` (${hiddenLocally} hidden by the local area filter — no new request)` : ""}{" "}
          · transient, not saved
          {lookup && <> · one page only — not a complete traversal</>}
          {search && (
            <> · {search.pages_fetched} page{search.pages_fetched === 1 ? "" : "s"} fetched</>
          )}
        </p>
        {/* M07A: live (mode C) results are transient and carry no review
            action — save/dismiss exist only for catalog vacancies. Shown
            once per result set, near the header. */}
        <p className="rr-hint" style={{ marginBottom: 10 }}>
          Live results are temporary. Save and dismiss are available for vacancies in your catalog.
        </p>
        <button type="button" className="rr-btn rr-btn-ghost" onClick={onClear} style={{ minHeight: 40, fontSize: 13 }}>
          Clear live results
        </button>
      </div>

      {/* Codex review: EVERY partial outcome gets a visible notice — also
          rejection-only partials (no cap, no failed page), which would
          otherwise look like an ordinary successful response. Detailed
          counters stay behind the accounting disclosure. */}
      {r.status === "partial" && hasRows && (
        <p className="rr-state-warn" role="status">
          {capped || incomplete ? (
            <>
              Partial results:{" "}
              {capped ? "the response hit its row/page cap" : "a later page failed"}
              {search?.stop_reason && !incomplete ? ` (stopped: ${search.stop_reason})` : ""}
              {incomplete && search?.stop_reason ? ` (${search.stop_reason})` : ""} — more may exist.
              The rows below are kept and shown.
            </>
          ) : (
            <>
              Partial results: some raw rows were rejected or filtered out during validation — the{" "}
              {r.rows_returned} returned row{r.rows_returned === 1 ? "" : "s"} below are the valid
              ones. The detailed counters are behind the accounting disclosure below.
            </>
          )}
        </p>
      )}

      <LiveStatusMessage state={state} />

      {/* Scoped empty or partial Copenhagen search: offer preparing the
          broader Denmark search — it only selects the area in the form and
          never submits; an explicit Search press is still required. */}
      {offerBroaderDenmark && onPrepareBroaderDenmark && (
        <p className="rr-state-notice" role="status">
          <button type="button" className="rr-btn" style={{ minHeight: 40, fontSize: 13 }} onClick={onPrepareBroaderDenmark}>
            Prepare a broader Denmark search
          </button>{" "}
          <span className="rr-hint" style={{ display: "inline" }}>
            selects the broader area in the form above — you still press Search to send anything.
          </span>
        </p>
      )}

      {hasRows && (
        <div className="rr-action-bar" role="group" aria-label="Live result display controls" style={{ marginTop: 4, marginBottom: 12 }}>
          <label className="rr-hint" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            Order{" "}
            <select
              className="rr-select"
              style={{ minHeight: 40, width: "auto", padding: "6px 10px", fontSize: 13 }}
              value={order}
              onChange={(e) => setOrder(e.target.value as "returned" | "relevance")}
              aria-label="Live result order"
              title="Reorders only the rows already in memory — never sends another request"
            >
              <option value="returned">Returned order</option>
              <option value="relevance">Relevance</option>
            </select>
          </label>
          <label className="rr-hint" style={{ display: "inline-flex", alignItems: "center", gap: 6, minHeight: 44, cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={inAreaOnly}
              onChange={(e) => setInAreaOnly(e.target.checked)}
              style={{ width: 18, height: 18, accentColor: "var(--rr-accent)" }}
            />{" "}
            In my area
          </label>
          <span className="rr-hint">(display-only — filtering never re-requests the provider)</span>
        </div>
      )}

      {hasRows && shown.length === 0 && (
        <p className="rr-state-notice">
          All {r.rows_returned} returned row{r.rows_returned === 1 ? "" : "s"}{" "}
          {r.rows_returned === 1 ? "is" : "are"} hidden by the local “In my area” filter — clear the
          filter to show {r.rows_returned === 1 ? "it" : "them"}. This is local display filtering,
          not another provider request.
        </p>
      )}

      {hasRows && (
        <ul className="rr-result-list live-list">
          {shown.map((row) => (
            <LiveRow
              key={row.ordinal}
              row={row}
              sourceName={r.source.name}
              // Codex review: namespace the evidence-panel DOM ID by the
              // unique result-set id — both result sets (board lookup and
              // keyword search) can be visible at once and both assign
              // ordinals from zero, so the bare ordinal would duplicate IDs
              // and make aria-controls ambiguous.
              idPrefix={`live-evidence-${state.id}`}
              open={openOrdinal === row.ordinal}
              onToggle={() => setOpenOrdinal(openOrdinal === row.ordinal ? null : row.ordinal)}
            />
          ))}
        </ul>
      )}

      {/* Detailed request/page/rejection accounting behind an explicit
          disclosure — the everyday meta line above stays short. */}
      <details className="rr-disclosure live-accounting">
        <summary>Request accounting and response details</summary>
        <div className="rr-disclosure-body">
          <dl className="rr-kv">
            <dt>Physical attempts accounted</dt>
            <dd>{r.accounted_attempts} (charged to the shared request ledger)</dd>
            <dt>HTTP requests observed</dt>
            <dd>{r.http_requests}</dd>
            <dt>Logical tool calls</dt>
            <dd>{r.tool_calls}</dd>
            <dt>Dispatched</dt>
            <dd>{r.dispatched ? "yes — at least one attempt was charged" : "no — refused with zero requests"}</dd>
            {search && (
              <>
                <dt>Raw rows</dt>
                <dd>{search.raw_rows}</dd>
                <dt>Rejected during validation</dt>
                <dd>{search.rejected_count}</dd>
                <dt>Duplicates</dt>
                <dd>{search.duplicate_count}</dd>
                <dt>Filtered by the query scope</dt>
                <dd>
                  {search.filtered_count}
                  {search.filtered_count > 0 && state.area === "copenhagen" && (
                    <span className="rr-hint" style={{ display: "block", marginTop: 4 }}>
                      — the Copenhagen search excludes rows without an evidenced in-area workplace,
                      including unresolved locations, so this count does not prove those rows are
                      outside the area.
                    </span>
                  )}
                </dd>
                <dt>Pages fetched</dt>
                <dd>
                  {search.pages_fetched} · capped: {search.capped ? "yes" : "no"} · later page failed:{" "}
                  {search.later_page_failed ? "yes" : "no"}
                  {search.stop_reason ? ` · stop reason: ${search.stop_reason}` : ""}
                </dd>
              </>
            )}
            {lookup && (
              <>
                <dt>Rejected during validation</dt>
                <dd>{lookup.rejected_count}</dd>
                <dt>Row cap hit</dt>
                <dd>{lookup.bounded ? "yes — capped page, more may exist" : "no"}</dd>
              </>
            )}
            <dt>Embargo persistence</dt>
            <dd>{r.embargo_persistence ?? "none recorded"}</dd>
          </dl>
        </div>
      </details>
    </div>
  );
}

/** Outcome messages: every state names what happened and the next action. */
function LiveStatusMessage({ state }: { state: LiveResultState }) {
  const r = state.result;
  const search = state.kind === "search" ? (r as LiveSearchResult) : null;
  const retryHint = (secs: number | null) =>
    secs != null ? ` Wait about ${Math.max(1, Math.ceil(secs))}s, then press the action again.` : " Press the action again to retry explicitly.";
  return (
    <>
      {r.status === "cooldown" && (
        <p className="rr-state-warn" role="status">
          Cooling down: shared pacing or a provider embargo needs about{" "}
          {Math.max(1, Math.ceil(r.retry_after_seconds ?? 0))}s more. No request was sent or charged.
          {retryHint(r.retry_after_seconds)}
        </p>
      )}
      {r.status === "busy" && (
        <p className="rr-state-warn" role="status">
          Another lookup or an ingestion pass holds the shared lock right now. No request was sent.
          {retryHint(null)}
        </p>
      )}
      {r.status === "error" && (
        <div className="rr-state-error" role="alert">
          <p className="rr-state-body">
            {r.dispatched ? (
              <>
                The action failed ({r.error_kind ?? "error"}
                {r.retry_after_seconds != null
                  ? ` — retry after about ${Math.max(1, Math.ceil(r.retry_after_seconds))}s`
                  : ""}
                ). The attempt was accounted for (charged to the request ledger — see the disclosure
                below); no results are kept.{retryHint(r.retry_after_seconds)}
              </>
            ) : (
              <>
                The action was refused before any request ({r.error_kind ?? "error"}
                {r.retry_after_seconds != null
                  ? ` — retry after about ${Math.max(1, Math.ceil(r.retry_after_seconds))}s`
                  : ""}
                ). Nothing was sent or charged; no results are kept.{retryHint(r.retry_after_seconds)}
              </>
            )}
          </p>
        </div>
      )}
      {r.embargo_persistence === "unresolved" && (
        <div className="rr-state-error" role="alert">
          <p className="rr-state-body">
            The provider embargo could NOT be persisted to any durable storage (database and recovery
            marker both failed). It is held in memory for this session only — NOT restart-safe — and
            needs intervention (check the configured embargo marker directory).
          </p>
        </div>
      )}
      {r.embargo_persistence === "recovery_marker" && (
        <p className="rr-state-warn" role="status">
          The provider embargo was recorded via a fail-closed recovery marker on disk (restart-safe);
          the database row is still pending and retried on later actions.
        </p>
      )}
      {r.status === "empty" && (
        <p className="rr-state-notice">
          {state.kind === "search"
            ? "The source returned zero postings for this search."
            : "The source returned no postings on this page."}{" "}
          Press the action again for a fresh bounded attempt.
        </p>
      )}
      {r.status === "all_rejected" && (
        <p className="rr-state-notice">
          The source returned {search ? search.raw_rows : r.rejected_count} row
          {(search ? search.raw_rows : r.rejected_count) === 1 ? "" : "s"} but every row was rejected
          during validation (invalid identity or links). No results are kept — try a different
          keyword or board.
        </p>
      )}
      {r.status === "filtered_empty" && search && (
        <p className="rr-state-notice">
          {search.raw_rows} row{search.raw_rows === 1 ? "" : "s"} came back, but none has an
          evidenced in-area workplace for the Copenhagen area search. This includes unresolved
          locations — the server&apos;s filtered count ({search.filtered_count}) does not prove
          those rows are outside the area.
        </p>
      )}
    </>
  );
}

/**
 * One live row: the retained catalog's row typography and evidence badges, an
 * inline evidence expansion keyed by the result-set ordinal (no route change,
 * no catalog detail request, no new provider call), and source links as the
 * shared action-link primitives (missing links render as plain text).
 *
 * Copenhagen redesign: a warm paper card with a neutral monogram (initials,
 * never a fetched logo), Lora display title, pill badges and a footer with
 * source attribution and action links.
 */
function LiveRow({
  row,
  sourceName,
  idPrefix,
  open,
  onToggle,
}: {
  row: LiveRowModel;
  sourceName: string;
  /** Unique-per-result-set prefix for the evidence panel's DOM ID. */
  idPrefix: string;
  open: boolean;
  onToggle: () => void;
}) {
  const listing = safeUrl(row.listingUrl);
  const apply = safeUrl(row.applyUrl);
  const evidenceId = `${idPrefix}-${row.ordinal}`;
  return (
    <li className="rr-result-card job-row live-row">
      <span className="rr-monogram" aria-hidden="true">
        {monogramInitials(row.employer)}
      </span>
      <div className="rr-result-body">
        <div className="rr-result-employer job-sub">
          <span className="job-employer">{row.employer}</span>
          {row.upstream && (
            <span className="rr-muted" style={{ fontSize: 12.5 }}>
              via {row.upstream} (upstream credit)
            </span>
          )}
        </div>
        <h5 className="rr-result-title" style={{ margin: "4px 0 6px" }}>
          <button
            type="button"
            className="rr-result-title-btn job-title live-expand"
            aria-expanded={open}
            aria-controls={evidenceId}
            onClick={onToggle}
            title={open ? "Hide the evidence for this live row" : "Show the evidence for this live row in place"}
          >
            {row.title}
          </button>
        </h5>
        <p className="rr-result-location">{row.location ?? "workplace unresolved"}</p>
        <div className="rr-result-tags">
          <span className="rr-badge rr-badge-tint">{workModeLabel(row.workMode)}</span>
          {row.areaLabel && <span className="rr-badge rr-badge-neutral">{areaBadgeLabel(row.areaLabel)}</span>}
          {/* Provider geography and remote/Denmark eligibility stay separate
              facts: a Danish workplace or area match never implies remote
              Denmark eligibility, and search rows carry no eligibility evidence. */}
          {(row.workMode === "remote" || row.areaLabel !== null) && (
            <span className="rr-badge rr-badge-neutral">Denmark eligibility unknown</span>
          )}
          <span className="rr-badge rr-badge-neutral">{row.employment ?? "employment type unknown"}</span>
          {row.publishedAt && (
            <span className="rr-hint" style={{ alignSelf: "center" }}>
              posted {row.publishedAt.slice(0, 10)} (upstream, day precision)
            </span>
          )}
        </div>
        {row.relevance && (
          <div className="rr-hint" title={relevanceTooltip(row.relevance)} style={{ marginBottom: 8 }}>
            <span className={roleMatchClass(row.relevance.role_match)}>
              {roleMatchLabel(row.relevance.role_match)}
            </span>{" "}
            {row.relevance.reasons.join(" · ")}
          </div>
        )}
      </div>
      <div className="rr-result-footer">
        {listing ? (
          <a className="rr-link" href={listing} target="_blank" rel="noreferrer noopener">
            Open original listing
          </a>
        ) : (
          <span className="rr-link-missing">Original listing: none recorded</span>
        )}
        {apply ? (
          <a className="rr-link" href={apply} target="_blank" rel="noreferrer noopener" style={{ fontWeight: 700 }}>
            Apply on the source site
          </a>
        ) : (
          <span className="rr-link-missing">Apply: no supported application link recorded</span>
        )}
        <span className="rr-result-source">{sourceName}</span>
      </div>
      {open && (
        <div className="rr-disclosure-body" id={evidenceId} style={{ gridColumn: "1 / -1", borderTop: "1px solid var(--rr-line)", marginTop: 10, paddingTop: 10 }}>
          <p className="rr-hint" style={{ marginBottom: 10 }}>
            Transient live row #{row.ordinal} of this result set — never added to the catalog and never
            given a catalog detail page. Expanding it sent no request.
          </p>
          <dl className="rr-kv">
            <dt>Work mode</dt>
            <dd>{workModeLabel(row.workMode)}</dd>
            <dt>Denmark eligibility</dt>
            <dd>
              <span className="rr-badge rr-badge-neutral">unknown</span> — this source gives no eligibility
              evidence; a Danish workplace or area match never implies remote Denmark eligibility
            </dd>
            <dt>Location (as listed)</dt>
            <dd>{row.location ?? "unresolved"}</dd>
            {row.geography && (
              <>
                <dt>Geography evidence (raw)</dt>
                <dd className="rr-raw">{row.geography}</dd>
              </>
            )}
            {row.areaLabel && (
              <>
                <dt>Area classification</dt>
                <dd>{areaBadgeLabel(row.areaLabel)}</dd>
              </>
            )}
            {row.upstream && (
              <>
                <dt>Upstream source</dt>
                <dd>{row.upstream}</dd>
              </>
            )}
            <dt>Employment type</dt>
            <dd>{row.employment ?? "unknown"}</dd>
            {row.publishedAt && (
              <>
                <dt>Posted (upstream)</dt>
                <dd>{row.publishedAt.slice(0, 10)} (day precision — not a precise instant)</dd>
              </>
            )}
            <dt>Original listing</dt>
            <dd>{listing ?? "none recorded (plain text — not a link)"}</dd>
            <dt>Apply link</dt>
            <dd>{apply ?? "none recorded (listing evidence is never presented as an apply URL)"}</dd>
          </dl>
          {row.relevance && <RelevanceEvidence relevance={row.relevance} />}
        </div>
      )}
    </li>
  );
}

/** The transient read-time assessment, presented like the catalog detail's
 * explanation (read-time only, never saved, scope "live"). */
function RelevanceEvidence({ relevance }: { relevance: Relevance }) {
  return (
    <section aria-label="Relevance evidence (read-time, transient)" style={{ marginTop: 12 }}>
      <h6 className="rr-label" style={{ marginBottom: 6 }}>Why ranked here (transient assessment)</h6>
      <dl className="rr-kv">
        <dt>Role match</dt>
        <dd>
          <span className={roleMatchClass(relevance.role_match)}>
            {roleMatchLabel(relevance.role_match)}
          </span>
        </dd>
        <dt>Suitability</dt>
        <dd>
          <span className={suitabilityClass(relevance.suitability)}>{relevance.suitability}</span>{" "}
          <span className="rr-badge rr-badge-neutral">uncertainty {relevance.uncertainty}</span>
        </dd>
        {relevance.dimensions.map((d) => (
          <Fragment key={d.dimension}>
            <dt>Relevance · {d.dimension}</dt>
            <dd>
              {d.value}
              {d.unknown && <span className="rr-badge rr-badge-neutral">unknown</span>}
              {d.evidence.length > 0 && (
                <span className="rr-hint"> — {d.evidence.join("; ")}</span>
              )}
            </dd>
          </Fragment>
        ))}
        <dt>Unknowns</dt>
        <dd>{relevance.unknowns.join(", ") || "none"}</dd>
        <dt>Reasons</dt>
        <dd>{relevance.reasons.join(" · ") || "none"}</dd>
      </dl>
      <p className="rr-hint">
        read-time, not saved · rules v{relevance.rules_version} · profile {relevance.profile_source} ·
        scope {relevance.scope} · session-local row key, not a catalog ID
      </p>
    </section>
  );
}
