import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, fetchLiveBoards, fetchLiveSearchSources, lookupLive } from "../api";
import { Loading } from "./Status";
import { LiveResultSet, nextLiveResultSetId, type LiveResultState } from "./LiveResults";
import { LiveSearchPanel } from "./LiveSearchPanel";
import type { LiveBoard, LiveSearchSource } from "../types";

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
 * When the backend has no live-lookup allowlist configured (default config,
 * or the documented rollback), `/live/boards` 404s and the whole live
 * workspace renders nothing — a disabled capability is a normal state, not
 * an error.
 */
export function LiveLookupPanel({ params }: { params: URLSearchParams }) {
  const [boards, setBoards] = useState<LiveBoard[] | null>(null);
  const [boardsError, setBoardsError] = useState<string | null>(null);
  const [searchSources, setSearchSources] = useState<LiveSearchSource[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [live, setLive] = useState<LiveResultState | null>(null);
  const seq = useRef(0);
  const lifetimeTimer = useRef<number | null>(null);
  const liveRef = useRef<LiveResultState | null>(null);

  // The server-resolved allowlists are read once; a 404 means the live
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

  // Live-lookup surface disabled (neither allowlist present): render nothing.
  if (boards !== null && boards.length === 0 && searchSources.length === 0 && !boardsError)
    return null;

  // Render guard: an expired result set is never displayed, even if no timer
  // or event has fired yet (suspension, sleep, BFCache restore).
  const visible = live !== null && Date.now() < live.expiresAt ? live : null;

  return (
    <>
      <section className="live-section" aria-labelledby="live-boards-heading">
        <h3 id="live-boards-heading" className="live-section-title">
          Employer board lookup
        </h3>
        <p className="live-note">
          One press fetches ONE bounded page from that employer&apos;s own board right now (Veo,
          Inpay). Nothing is fetched on load or navigation; results are transient and never enter
          your catalog.
        </p>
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
                title={`One bounded page from ${b.display_name} (${b.site_url}) — sent only on this press`}
                onClick={() => void onLookup(b.key)}
              >
                {busy === b.key ? `Looking up ${b.display_name}…` : `Look up ${b.display_name} now`}
              </button>
            ))}
          </div>
        )}
        {busy && <Loading label={`Fetching one bounded page from ${busy}…`} />}
        {error && (
          <div className="state state-error" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <p className="filter-note" role="status">
            {notice}
          </p>
        )}
        {!visible && !busy && !error && !notice && (
          <p className="live-note">Nothing fetched yet — press a board action above.</p>
        )}
        {visible && (
          <LiveResultSet key={visible.id} state={visible} onClear={() => clear("user")} />
        )}
      </section>
      {/* M04F/M05D: the keyword search source (Careers Denmark) is a separate
          section below, visually distinct from the board actions. */}
      <LiveSearchPanel params={params} sources={searchSources} />
    </>
  );
}
