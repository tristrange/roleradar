import { useCallback, useRef, useState } from "react";
import { ApiError, postReviewUndo, putDecisionRestore, putVacancyDecision } from "./api";
import type { ReviewActionResult } from "./types";

/**
 * M07A review actions (ADR 0008), shared by the discovery rows, the detail
 * dialog and the Review view.
 *
 * - Local pending actions are SERIALIZED (a promise chain): repeat clicks are
 *   disabled while one is in flight.
 * - One undo receipt is kept in component state for the current page session
 *   only — never in the URL, browser history or browser storage — and Undo
 *   stays reachable while moving between retained views.
 * - Committed changes are announced through `announce` (aria-live) WITHOUT
 *   moving focus; `bump()` lets the views refetch list/detail/counts after a
 *   commit or undo. Responses superseded by a later mutation are ignored.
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

export function useReviewActions(bump: () => void): ReviewFx {
  const [pending, setPending] = useState(false);
  const [undo, setUndo] = useState<{ receipt: string; label: string } | null>(null);
  const [announce, setAnnounce] = useState("");
  const [error, setError] = useState<string | null>(null);
  // Serialize local pending actions; a newer mutation supersedes an older
  // in-flight response (nonce guard).
  const chain = useRef<Promise<void>>(Promise.resolve());
  const nonce = useRef(0);

  const act = useCallback(
    (action: ReviewAction, handlers?: { onOptimistic?: () => void; label?: string }) => {
      const myNonce = ++nonce.current;
      const run = async (): Promise<ReviewActionResult | null> => {
        setPending(true);
        setError(null);
        try {
          handlers?.onOptimistic?.();
          const result =
            action.kind === "vacancy"
              ? await putVacancyDecision(action.id, action.state, action.basis)
              : await putDecisionRestore(action.id, action.basis);
          if (myNonce !== nonce.current) return result; // superseded by a later mutation
          const label =
            handlers?.label ??
            (action.kind === "vacancy" ? `vacancy #${action.id}` : `decision #${action.id}`);
          if (result.changed && result.undo_receipt) {
            setUndo({ receipt: result.undo_receipt, label: `${STATE_LABEL[result.state] ?? result.state} ${label}` });
          } else {
            // A no-op repeat keeps any existing receipt reachable.
            if (!result.changed && result.undo_receipt) {
              setUndo({ receipt: result.undo_receipt, label: `${STATE_LABEL[result.state] ?? result.state} ${label}` });
            }
          }
          setAnnounce(`${STATE_LABEL[result.state] ?? result.state} — ${label}.`);
          bump(); // refetch list, detail and Review counts after commit
          return result;
        } catch (err) {
          if (myNonce !== nonce.current) return null;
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
          if (myNonce === nonce.current) setPending(false);
        }
      };
      const p = chain.current.then(run, run);
      chain.current = p.then(
        () => undefined,
        () => undefined,
      );
      return p;
    },
    [bump],
  );

  const undoNow = useCallback(async () => {
    const current = undo;
    if (!current || pending) return;
    const myNonce = ++nonce.current;
    setPending(true);
    setError(null);
    try {
      const result = await postReviewUndo(current.receipt);
      if (myNonce !== nonce.current) return;
      setUndo(null); // the receipt is consumed (a repeat has no further effect)
      setAnnounce(`Undone: ${current.label}.`);
      bump();
      void result;
    } catch (err) {
      if (myNonce !== nonce.current) return;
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
      if (myNonce === nonce.current) setPending(false);
    }
  }, [undo, pending, bump]);

  const clearError = useCallback(() => setError(null), []);

  return { pending, undo, announce, error, act, undoNow, clearError };
}
