import { useCallback, useEffect, useRef, useState } from "react";

/**
 * Task 15 correction — same-document history guard.
 *
 * Browser Back/Forward traversals fire `popstate` AFTER the history pointer
 * has already moved, so a dirty workspace cannot be protected by intercepting
 * the click (there is none). Instead every history entry this app creates is
 * stamped with a monotonic index (`history.state.rr`), which makes the
 * traversal direction knowable; a registered guard can then veto a traversal
 * that would discard unsaved work, and the veto reverses the traversal with
 * `history.go(-delta)` so both the URL and the local work stay put.
 *
 * The guard is a single module-level slot (one app per page). It runs
 * synchronously inside the popstate handler, before any route state updates.
 * Guarding is fail-open: a throwing guard never traps the owner in place.
 */
export type HistoryGuard = (href: string) => boolean;

let historyGuard: HistoryGuard | null = null;

export function setHistoryGuard(guard: HistoryGuard | null): void {
  historyGuard = guard;
}

interface StampedHistoryState {
  rr?: number;
}

function stampedIndex(): number | null {
  const state = window.history.state as StampedHistoryState | null;
  return state !== null && typeof state.rr === "number" ? state.rr : null;
}

/**
 * URL query-string state without a router: the dashboard state (view, q,
 * source, mode, page, job) lives in `window.location.search`, so views are
 * shareable and the browser back button works. `update` pushes a new history
 * entry; `null`/empty values remove the key. The returned `navNonce` increments
 * on every ACCEPTED popstate (browser back/forward) so effects can cancel work
 * that must not override history navigation. A vetoed traversal increments
 * nothing: the URL and the displayed state never moved.
 */
export function useQueryState(): [
  URLSearchParams,
  (updates: Record<string, string | null>) => void,
  (updates: Record<string, string | null>) => void,
  number,
] {
  const [params, setParams] = useState(() => new URLSearchParams(window.location.search));
  const [navNonce, setNavNonce] = useState(0);
  // Monotonic index of the history entry currently displayed, stamped into
  // every entry this hook creates (push) or rewrites (replace).
  const indexRef = useRef<number | null>(null);
  // Set when a guard veto reverses a traversal; the resulting popstate is
  // accepted silently so the prompt never re-fires on the way back.
  const reversalRef = useRef(false);
  // The URL that matches the currently displayed state, for the best-effort
  // restore when a veto hits an entry that carries no stamp.
  const displayedUrlRef = useRef(window.location.href);

  // Stamp the initial entry once, so direction is knowable from the first
  // traversal. Runs during render (idempotent, guarded by indexRef).
  if (indexRef.current === null) {
    const existing = stampedIndex();
    if (existing !== null) {
      indexRef.current = existing;
    } else {
      indexRef.current = 0;
      const state = window.history.state as StampedHistoryState | null;
      window.history.replaceState({ ...(state ?? {}), rr: 0 }, "", window.location.href);
    }
  }

  useEffect(() => {
    const onPop = () => {
      const nextIndex = stampedIndex();
      if (reversalRef.current) {
        // Our own veto reversal: accept silently, keep URL and local work.
        reversalRef.current = false;
        if (nextIndex !== null) indexRef.current = nextIndex;
        displayedUrlRef.current = window.location.href;
        return;
      }
      const currentIndex = indexRef.current;
      if (nextIndex !== null && currentIndex !== null && nextIndex === currentIndex) {
        // Defensive: replaceState fires no popstate, so equal indices mean no
        // real traversal happened. Sync without consulting the guard (and
        // never call history.go(0), which would reload the page).
        displayedUrlRef.current = window.location.href;
        setParams(new URLSearchParams(window.location.search));
        setNavNonce((n) => n + 1);
        return;
      }
      let allowed = true;
      const guard = historyGuard;
      if (guard !== null) {
        try {
          allowed = guard(window.location.href);
        } catch {
          allowed = true; // fail-open: a broken guard never traps the owner
        }
      }
      if (!allowed) {
        if (nextIndex !== null && currentIndex !== null) {
          // Reverse the traversal: the pointer returns to the entry whose URL
          // matches the still-displayed state, and no route state changes.
          reversalRef.current = true;
          window.history.go(currentIndex - nextIndex);
        } else {
          // Unstamped entry (created outside this hook): best-effort restore
          // of the displayed URL at the current entry. History shape suffers
          // slightly; the owner's URL and local work stay correct.
          window.history.replaceState(window.history.state, "", displayedUrlRef.current);
        }
        return;
      }
      if (nextIndex !== null) indexRef.current = nextIndex;
      displayedUrlRef.current = window.location.href;
      setParams(new URLSearchParams(window.location.search));
      setNavNonce((n) => n + 1);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const apply = useCallback((updates: Record<string, string | null>, mode: "push" | "replace") => {
    // Compute the next params from the current URL (kept in sync by the
    // popstate handler) and perform the history side effect OUTSIDE the state
    // updater: updaters must stay pure because React may invoke them more than
    // once (StrictMode double-invokes), which would push duplicate history
    // entries.
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(updates)) {
      if (value === null || value === "") next.delete(key);
      else next.set(key, value);
    }
    const qs = next.toString();
    const url = qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
    if (mode === "push") {
      indexRef.current = (indexRef.current ?? 0) + 1;
      window.history.pushState({ rr: indexRef.current }, "", url);
    } else {
      const state = window.history.state as StampedHistoryState | null;
      window.history.replaceState(
        { ...(state ?? {}), rr: indexRef.current ?? 0 },
        "",
        url,
      );
    }
    displayedUrlRef.current = window.location.href;
    setParams(next);
  }, []);

  const update = useCallback(
    (updates: Record<string, string | null>) => apply(updates, "push"),
    [apply],
  );
  // M05B: URL replacement for programmatic recovery (e.g. a stale
  // out-of-range page reloads at the last valid page without a history entry).
  const replace = useCallback(
    (updates: Record<string, string | null>) => apply(updates, "replace"),
    [apply],
  );

  return [params, update, replace, navNonce];
}

export interface FetchState<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
}

/** Small data-fetching hook with loading/error/retry states.
 *
 * The returned `data` always belongs to the CURRENT deps: when the deps
 * change, the previous response is dropped during render (not only in the
 * effect), so consumers can never pair a new query with the previous
 * query's data (e.g. a stale total) while the new response is in flight. */
export function useFetch<T>(loader: () => Promise<T>, deps: readonly unknown[]): FetchState<T> {
  const [nonce, setNonce] = useState(0);
  const [state, setState] = useState<{ data: T | null; error: string | null; loading: boolean }>({
    data: null,
    error: null,
    loading: true,
  });
  const depsKey = [...deps, nonce];
  const [prevDeps, setPrevDeps] = useState<readonly unknown[]>(depsKey);
  if (
    depsKey.length !== prevDeps.length ||
    depsKey.some((d, i) => !Object.is(d, prevDeps[i]))
  ) {
    // Deps changed: reset synchronously during render so no stale data is
    // ever exposed alongside the new query (React's "adjust state on prop
    // change" pattern — re-renders before committing).
    setPrevDeps(depsKey);
    setState({ data: null, error: null, loading: true });
  }

  useEffect(() => {
    let cancelled = false;
    setState((s) => ({ ...s, loading: true, error: null }));
    loader()
      .then((data) => {
        if (!cancelled) setState({ data, error: null, loading: false });
      })
      .catch((err: unknown) => {
        if (!cancelled)
          setState({ data: null, error: err instanceof Error ? err.message : String(err), loading: false });
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, depsKey);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { ...state, reload };
}
