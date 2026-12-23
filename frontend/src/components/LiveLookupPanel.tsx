import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, fetchLiveBoards, fetchLiveSearchSources, lookupLive } from "../api";
import { LiveResultSet, nextLiveResultSetId, type LiveResultState } from "./LiveResults";
import { LiveSearchPanel } from "./LiveSearchPanel";
import type { LiveBoard, LiveSearchSource } from "../types";
import "../secondary/secondary.css";

/** Maximum UI lifetime of one live result set (M04E brief), as an ABSOLUTE
 * deadline (epoch ms). The deadline — not a lone timer — is the source of
 * truth: timers do not run while a browser tab is suspended or the machine
 * sleeps, and a back/forward-cache restore brings the page back without
 * firing pending timers, so expiry is re-checked on `pageshow` (including
 * persisted BFCache restores) and on `visibilitychange` (wake), and expired
 * results are additionally never rendered. */
const UI_LIFETIME_MS = 15 * 60 * 1000;

/** Why a result set was cleared — only explicit user clears and expiry show
 * a notice; navigation and superseding actions clear silently. */
type ClearReason = "navigation" | "user" | "expired" | "superseded";

/** Allowlist fetch outcome: a 404 (capability not configured) stays distinct
 * from a transport failure and from an authorization failure. */
interface AllowlistFetch {
  /** null = still loading; [] = disabled (404 or empty allowlist). */
  items: LiveBoard[] | LiveSearchSource[] | null;
  /** Set only for transport/authorization failures (NOT for 404). */
  error: { message: string; status: number | null } | null;
}

function classifyAllowlistError(err: unknown): { message: string; status: number | null } | null {
  if (err instanceof ApiError) {
    if (err.status === 404) return null; // disabled, not an error
    return { message: err.message, status: err.status };
  }
  return { message: err instanceof Error ? err.message : String(err), status: null };
}

/**
 * M05D Live search workspace, part 1 — the employer-board actions (M04E
 * mode-C, ADR 0007 C): one explicit press per allowlisted board (Veo, Inpay)
 * fetches ONE bounded page from that employer's own board right now. The
 * server-resolved allowlist comes from `GET /live/boards`; the click POSTs
 * only the source KEY to `POST /live/lookup`.
 *
 * Results are transient: they live only in this component's state, are never
 * written to the URL, browser storage or the catalog, and are cleared on ANY
 * in-app navigation, history traversal, reload, explicit clear, a superseding
 * action, or at the absolute 15-minute deadline (enforced across suspension,
 * sleep and BFCache restores). Nothing fires on page load, typing, filtering,
 * sorting, expanding or navigation.
 *
 * Copenhagen redesign (Task 08): when BOTH allowlist endpoints are unmounted
 * (404) or return empty lists, the workspace renders a clear unavailable
 * state — no phantom action buttons, an explanation, and a path back to
 * Browse. A 404 stays distinct from transport and authorization failures.
 * Single-provider availability (only boards OR only search) keeps working.
 */
export function LiveLookupPanel({ params }: { params: URLSearchParams }) {
  const [boards, setBoards] = useState<AllowlistFetch>({ items: null, error: null });
  const [searchSources, setSearchSources] = useState<AllowlistFetch>({ items: null, error: null });
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [live, setLive] = useState<LiveResultState | null>(null);
  const seq = useRef(0);
  const lifetimeTimer = useRef<number | null>(null);
  const liveRef = useRef<LiveResultState | null>(null);

  // The server-resolved allowlists are read once; a 404 means that live
  // surface is disabled (no allowlist configured) — a normal state, not an
  // error. Transport and authorization failures stay visible and distinct.
  useEffect(() => {
    let cancelled = false;
    fetchLiveBoards()
      .then((list) => {
        if (!cancelled) setBoards({ items: list.items, error: null });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        const classified = classifyAllowlistError(err);
        setBoards(classified === null ? { items: [], error: null } : { items: null, error: classified });
      });
    fetchLiveSearchSources()
      .then((list) => {
        if (!cancelled) setSearchSources({ items: list.items, error: null });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        const classified = classifyAllowlistError(err);
        setSearchSources(classified === null ? { items: [], error: null } : { items: null, error: classified });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const clear = useCallback((reason: ClearReason) => {
    seq.current += 1; // invalidate any in-flight response (late-response guard)
    setLive(null);
    setBusy(null);
    setError(null);
    if (reason === "user") setNotice("Live results cleared — nothing is kept.");
    else if (reason === "expired")
      setNotice(
        "Live results expired after the 15-minute lifetime and were removed — press the action again to fetch fresh results.",
      );
    else setNotice(null);
    if (lifetimeTimer.current !== null) {
      window.clearTimeout(lifetimeTimer.current);
      lifetimeTimer.current = null;
    }
  }, []);

  // Clear on ANY navigation: `params` is a fresh URLSearchParams on every
  // in-app navigation (pushState) and on every history traversal (popstate).
  // Reload clears naturally via component state.
  useEffect(() => {
    clear("navigation");
  }, [params, clear]);

  useEffect(() => {
    liveRef.current = live;
  }, [live]);

  // Absolute-deadline re-check on page restoration and wake: `pageshow`
  // fires on BFCache restores too (persisted), and `visibilitychange` fires
  // when a suspended tab or a sleeping machine becomes visible again.
  useEffect(() => {
    const recheckDeadline = () => {
      const current = liveRef.current;
      if (current !== null && Date.now() >= current.expiresAt) clear("expired");
    };
    window.addEventListener("pageshow", recheckDeadline);
    document.addEventListener("visibilitychange", recheckDeadline);
    return () => {
      window.removeEventListener("pageshow", recheckDeadline);
      document.removeEventListener("visibilitychange", recheckDeadline);
    };
  }, [clear]);

  // UI lifetime timer armed against the absolute deadline (fallback for the
  // normal visible-tab case; restoration/wake is covered by the re-check
  // above and by the render guard below).
  useEffect(() => {
    if (!live) return;
    const remaining = live.expiresAt - Date.now();
    if (remaining <= 0) {
      clear("expired");
      return;
    }
    lifetimeTimer.current = window.setTimeout(() => clear("expired"), remaining);
    return () => {
      if (lifetimeTimer.current !== null) window.clearTimeout(lifetimeTimer.current);
      lifetimeTimer.current = null;
    };
  }, [live, clear]);

  const onLookup = async (key: string) => {
    // A superseding lookup clears the previous result set IMMEDIATELY (not
    // when the new response arrives); the seq guard still drops late
    // responses from cleared/superseded lookups. Capture the sequence AFTER
    // the clear, which itself invalidates any earlier in-flight response.
    clear("superseded");
    const my = ++seq.current;
    setBusy(key);
    setError(null);
    // The transient lifetime is ABSOLUTE from lookup INITIATION (not from
    // response receipt): the deadline is armed when the click starts the
    // action, so a slow response cannot extend the 15-minute window.
    const expiresAt = Date.now() + UI_LIFETIME_MS;
    try {
      const result = await lookupLive(key);
      if (my !== seq.current) return; // cleared or superseded meanwhile
      setLive({ id: nextLiveResultSetId(), kind: "lookup", sourceKey: key, result, expiresAt });
    } catch (err) {
      if (my !== seq.current) return;
      const detail = err instanceof ApiError ? `${err.status} ${err.message}` : String(err);
      const refused =
        err instanceof ApiError && (err.status === 403 || err.status === 404 || err.status === 422);
      setError(
        `Live lookup request failed (${detail}).${
          refused ? " Refused before any request — nothing was sent or charged." : ""
        } Nothing was kept. Press the board action again to retry explicitly.`,
      );
      setLive(null);
    } finally {
      if (my === seq.current) setBusy(null);
    }
  };

  // Resolve availability. `items: null` = still loading; `[]` = disabled.
  const boardsLoaded = boards.items !== null || boards.error !== null;
  const searchLoaded = searchSources.items !== null || searchSources.error !== null;
  const boardsList = (boards.items ?? []) as LiveBoard[];
  const searchList = (searchSources.items ?? []) as LiveSearchSource[];
  const boardsAvailable = boardsList.length > 0;
  const searchAvailable = searchList.length > 0;

  // Both surfaces fully resolved and both unavailable (no rows, no errors):
  // render a clear unavailable state instead of a phantom workspace.
  const bothSettled = boardsLoaded && searchLoaded;
  const bothUnavailable =
    bothSettled && !boardsAvailable && !searchAvailable && !boards.error && !searchSources.error;

  // Render guard: an expired result set is never displayed, even if no timer
  // or event has fired yet (suspension, sleep, BFCache restore).
  const visible = live !== null && Date.now() < live.expiresAt ? live : null;

  if (bothUnavailable) {
    return (
      <div className="rr-card">
        <h3 className="rr-card-title">Live search is not available</h3>
        <p className="rr-card-note">
          No live provider actions are configured on this RoleRadar instance. Live search is an
          explicit, opt-in capability — the allowlists for employer-board lookups and keyword
          search are both empty or unmounted. Nothing was fetched and no provider was contacted.
        </p>
        <p className="rr-hint" style={{ marginBottom: 16 }}>
          To enable live search, the owner configures the reviewed allowlists in the private
          configuration. Browsing the retained catalog is always available.
        </p>
        <a className="rr-btn rr-btn-primary" href="/">
          Back to Browse
        </a>
      </div>
    );
  }

  return (
    <>
      {/* Allowlist-level errors: transport or authorization failures stay
          visible and distinct from a disabled (404/empty) surface. */}
      {boards.error && (
        <div className="rr-state-error" role="alert">
          <p className="rr-state-title">Could not load the live board allowlist</p>
          <p className="rr-state-body">
            {boards.error.status !== null ? `HTTP ${boards.error.status}: ` : ""}
            {boards.error.message} — the board actions may be incomplete. No provider request was
            sent.
          </p>
        </div>
      )}
      {searchSources.error && (
        <div className="rr-state-error" role="alert">
          <p className="rr-state-title">Could not load the live search allowlist</p>
          <p className="rr-state-body">
            {searchSources.error.status !== null ? `HTTP ${searchSources.error.status}: ` : ""}
            {searchSources.error.message} — keyword search may be unavailable. No provider request
            was sent.
          </p>
        </div>
      )}

      {boardsAvailable && (
        <section className="rr-card" aria-labelledby="live-boards-heading">
          <h3 id="live-boards-heading" className="rr-card-title">
            Employer board lookup
          </h3>
          <p className="rr-card-note">
            One press fetches ONE bounded page from that employer&apos;s own board right now (Veo,
            Inpay). Nothing is fetched on load or navigation; results are transient and never enter
            your catalog.
          </p>
          <div className="rr-action-bar" role="group" aria-label="Live lookup boards">
            {boardsList.map((b) => (
              <button
                key={b.key}
                type="button"
                className="rr-btn rr-btn-primary"
                disabled={busy !== null}
                aria-busy={busy === b.key}
                title={`One bounded page from ${b.display_name} (${b.site_url}) — sent only on this press`}
                onClick={() => void onLookup(b.key)}
              >
                {busy === b.key ? `Looking up ${b.display_name}…` : `Look up ${b.display_name} now`}
              </button>
            ))}
          </div>
          {busy && (
            <p className="rr-state-notice" role="status">
              Fetching one bounded page from {busy}…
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
            <p className="rr-hint">Nothing fetched yet — press a board action above.</p>
          )}
          {visible && (
            <LiveResultSet key={visible.id} state={visible} onClear={() => clear("user")} />
          )}
        </section>
      )}

      {/* M04F/M05D: the keyword search source (Careers Denmark) is a separate
          section below, visually distinct from the board actions. */}
      <LiveSearchPanel params={params} sources={searchList} />
    </>
  );
}
