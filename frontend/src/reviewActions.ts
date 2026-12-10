import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { ApiError, isUnavailable, postReviewUndo, putDecisionRestore, putVacancyDecision } from "./api";
import type { ReviewActionResult } from "./types";

/**
 * M07A review actions (ADR 0008), shared by the discovery rows, the detail
 * dialog and the Review view.
 *
 * - Only one review request can be in flight: repeat clicks are
 *   disabled while one is in flight.
 * - One undo receipt is kept in component state for the current page session
 *   only — never in the URL, browser history or browser storage — and Undo
 *   stays reachable while moving between retained views.
 * - Committed changes are announced through `announce` (aria-live) WITHOUT
 *   moving focus; `bump()` lets the views refetch list/detail/counts after a
 *   commit or undo. Callbacks from a discarded view are ignored.
 */
export type ReviewAction =
  | { kind: "vacancy"; id: number; state: "saved" | "dismissed" | "unreviewed"; basis: string }
  | { kind: "decision"; id: number; basis: string };

export interface ReviewFx {
  pending: boolean;
  undo: { receipt: string; label: string } | null;
  announce: string;
  error: string | null;
  act: (
    action: ReviewAction,
    handlers?: {
      onOptimistic?: () => void;
      label?: string;
    },
  ) => Promise<ReviewActionResult | null>;
  undoNow: () => Promise<void>;
  clearError: () => void;
}

const STATE_LABEL: Record<string, string> = {
  saved: "Saved",
  dismissed: "Dismissed",
  unreviewed: "Restored (decision cleared)",
};

let pendingWrite: Promise<void> | null = null;
let uncertain = false;

export function pendingReviewWrite(): Promise<void> | null {
  return pendingWrite;
}

export function getWriteUncertainty(): boolean {
  return uncertain;
}

export function clearWriteUncertainty(): void {
  uncertain = false;
}

function trackWrite(request: Promise<ReviewActionResult>): Promise<ReviewActionResult> {
  const settlement = request.then(
    () => {},
    (error: unknown) => { uncertain ||= isUnavailable(error); },
  );
  pendingWrite = settlement;
  void settlement.then(() => {
    pendingWrite = null;
  });
  return request;
}

export function useReviewActions(bump: () => void): ReviewFx {
  const [pending, setPending] = useState(false);
  const [undo, setUndo] = useState<{ receipt: string; label: string } | null>(null);
  const [announce, setAnnounce] = useState("");
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const mounted = useRef(true);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const act = useCallback(
    (action: ReviewAction, handlers?: { onOptimistic?: () => void; label?: string }) => {
      if (inFlight.current || pendingWrite) return Promise.resolve(null);
      inFlight.current = true;
      const run = async (): Promise<ReviewActionResult | null> => {
        setPending(true);
        setError(null);
        try {
          handlers?.onOptimistic?.();
          const result = await trackWrite(
            action.kind === "vacancy"
              ? putVacancyDecision(action.id, action.state, action.basis)
              : putDecisionRestore(action.id, action.basis),
          );
          if (!mounted.current) return null;
          const label =
            handlers?.label ??
            (action.kind === "vacancy" ? `vacancy #${action.id}` : `decision #${action.id}`);
          if (result.undo_receipt) {
            setUndo({ receipt: result.undo_receipt, label: `${STATE_LABEL[result.state] ?? result.state} ${label}` });
          }
          setAnnounce(`${STATE_LABEL[result.state] ?? result.state} — ${label}.`);
          bump(); // refetch list, detail and Review counts after commit
          return result;
        } catch (err) {
          if (!mounted.current) return null;
          if (err instanceof ApiError) {
            // A known HTTP rejection is definitive: the server did not commit.
            // A 409 stale/invalid basis means the read that issued the basis is
            // out of date: refetch so the views hold a fresh basis and a retry
            // can succeed instead of repeating the same 409 indefinitely.
            if (err.status === 409) bump();
            const message = err.message;
            setError(message);
            setAnnounce(`Review action failed: ${message}`);
            return null;
          }
          // Uncertain transport failure (e.g. a lost success response): the
          // server may have committed. Reread the affected list/detail before
          // announcing an outcome — the refetched server state is authoritative.
          bump();
          const message = "the review action could not be confirmed (network); refreshed from the server";
          setError(message);
          setAnnounce(`Review action uncertain — ${message}.`);
          return null;
        } finally {
          inFlight.current = false;
          if (mounted.current) setPending(false);
        }
      };
      return run();
    },
    [bump],
  );

  const undoNow = useCallback(async () => {
    const current = undo;
    if (!current || inFlight.current || pendingWrite) return;
    inFlight.current = true;
    setPending(true);
    setError(null);
    try {
      await trackWrite(postReviewUndo(current.receipt));
      if (!mounted.current) return;
      setUndo(null); // the receipt is consumed (a repeat has no further effect)
      setAnnounce(`Undone: ${current.label}.`);
      bump();
    } catch (err) {
      if (!mounted.current) return;
      if (err instanceof ApiError) {
        // A 409 stale receipt means identity/decision state changed after the
        // original action: refetch projections alongside clearing the receipt.
        if (err.status === 409) bump();
        const message = err.message;
        setError(message);
        setAnnounce(`Undo failed: ${message}`);
        // A stale/expired/unknown receipt is no longer usable.
        if (/receipt|409/.test(message)) setUndo(null);
        return;
      }
      // Uncertain transport failure: reread server state before announcing.
      bump();
      setError("the undo could not be confirmed (network); refreshed from the server");
      setAnnounce("Undo uncertain — refreshed from the server.");
    } finally {
      inFlight.current = false;
      if (mounted.current) setPending(false);
    }
  }, [undo, bump]);

  const clearError = useCallback(() => setError(null), []);

  return { pending, undo, announce, error, act, undoNow, clearError };
}
