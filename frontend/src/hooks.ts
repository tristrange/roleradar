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

  const update = useCallback((updates: Record<string, string | null>) => {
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
    window.history.pushState(
      null,
      "",
      qs ? `${window.location.pathname}?${qs}` : window.location.pathname,
    );
    setParams(next);
  }, []);

  return [params, update, navNonce];
}

export interface FetchState<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
}

/** Small data-fetching hook with loading/error/retry states. */
export function useFetch<T>(loader: () => Promise<T>, deps: readonly unknown[]): FetchState<T> {
  const [nonce, setNonce] = useState(0);
  const [state, setState] = useState<{ data: T | null; error: string | null; loading: boolean }>({
    data: null,
    error: null,
    loading: true,
  });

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
  }, [...deps, nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { ...state, reload };
}
