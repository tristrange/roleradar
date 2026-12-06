import { useCallback, useEffect, useState } from "react";

/**
 * URL query-string state without a router: the dashboard state (view, q,
 * source, mode, page, job) lives in `window.location.search`, so views are
 * shareable and the browser back button works. `update` pushes a new history
 * entry; `null`/empty values remove the key. The returned `navNonce` increments
 * on every popstate (browser back/forward) so effects can cancel work that
 * must not override history navigation.
 */
export function useQueryState(): [
  URLSearchParams,
  (updates: Record<string, string | null>) => void,
  (updates: Record<string, string | null>) => void,
  number,
] {
  const [params, setParams] = useState(() => new URLSearchParams(window.location.search));
  const [navNonce, setNavNonce] = useState(0);

  useEffect(() => {
    const onPop = () => {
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
    if (mode === "push") window.history.pushState(null, "", url);
    else window.history.replaceState(null, "", url);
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
