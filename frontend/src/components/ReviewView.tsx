import { useEffect, useMemo, useRef, useState } from "react";
import type { RefObject } from "react";
import { fetchReview } from "../api";
import { useFetch } from "../hooks";
import type { ReviewRow, ReviewTab } from "../types";
import type { ReviewFx } from "../reviewActions";
import { Pagination } from "./Pagination";
import { SavedCard } from "../saved";
import { EmptyState, ErrorBox, Loading } from "./Status";

export const REVIEW_PAGE_SIZE = 25;

/**
 * Tab labels use the Copenhagen shortlist vocabulary. The tab VALUES
 * (`saved` / `dismissed` / `conflicts`) are the existing API contract and
 * stay unchanged; only the presentation labels change.
 */
const TABS: { id: ReviewTab; label: string; hint: string }[] = [
  { id: "saved", label: "Saved", hint: "vacancies you saved — kept in Browse and For You, collected here" },
  { id: "dismissed", label: "Dismissed", hint: "hidden from discovery; Return to discovery recovers them" },
  { id: "conflicts", label: "Needs attention", hint: "decisions on the same vacancy that disagree — reviewable here" },
];

const EMPTY_MESSAGE: Record<ReviewTab, string> = {
  saved: "No saved vacancies yet. Use the bookmark on a Browse or For You row to save one.",
  dismissed: "No dismissed vacancies. Dismissed rows leave Browse and For You and can be restored here.",
  conflicts: "No conflicting decisions. Conflicts appear here when decisions on the same vacancy disagree.",
};

/**
 * Contextual action label + hint for a review row. "Remove from saved" and
 * "Return to discovery" describe the owner's intent; the hint always
 * clarifies that clearing a decision does not reopen a vacancy.
 */
function actionCopy(row: ReviewRow): { label: string; ariaLabel: string; hint: string } {
  if (row.kind === "reference") {
    const isSaved = row.state === "saved";
    return {
      label: isSaved ? "Remove from saved" : "Return to discovery",
      ariaLabel: isSaved
        ? `Remove decision ${row.decision_id} from saved (clears the personal decision)`
        : `Return decision ${row.decision_id} to discovery (clears the personal decision)`,
      hint: "Clears the personal decision. It does not reopen a vacancy.",
    };
  }
  const { job, personal } = row;
  const title = job.title ?? `vacancy #${job.id}`;
  if (personal.state === "conflict") {
    return {
      label: "Restore both decisions",
      ariaLabel: `Restore both decisions for ${title} (clears all contributing decisions)`,
      hint: "Clears all contributing decisions for this group. It does not reopen a vacancy; a later split can resolve on its own.",
    };
  }
  if (personal.state === "saved") {
    return {
      label: "Remove from saved",
      ariaLabel: `Remove ${title} from saved (clears the personal decision)`,
      hint: "Clears the personal decision. The vacancy stays in Browse and For You; this does not reopen or close anything.",
    };
  }
  return {
    label: "Return to discovery",
    ariaLabel: `Return ${title} to discovery (clears the personal decision)`,
    hint: "Clears the personal decision. The vacancy reappears in discovery only if it still qualifies — this does not reopen a closed vacancy.",
  };
}

/** Action area render-prop for SavedCard: the contextual button + hint. */
function renderActions(
  row: ReviewRow,
  reviewFx: ReviewFx,
  hidden: boolean,
  onActStart: () => void,
  onActEnd: () => void,
) {
  const copy = actionCopy(row);
  // act() resolves to null on a rejected/failed mutation: release the
  // optimistic pending key so the row's action can be retried.
  const settle = (p: Promise<unknown>) =>
    void p.then((r) => {
      if (r === null) onActEnd();
    });

  // Withheld references carry no basis: no action is safe, show nothing.
  const basis = row.kind === "reference" ? row.basis : row.personal.basis;
  if (!basis) return null;

  const isConflict = row.kind === "vacancy" && row.personal.state === "conflict";
  const isDanger = row.kind === "vacancy" && row.personal.state === "dismissed";

  return (
    <div className="rr-saved-card-actions">
      <button
        type="button"
        className={`rr-saved-btn${isConflict ? " rr-saved-btn-primary" : ""}${isDanger ? " rr-saved-btn-danger" : ""}`}
        disabled={reviewFx.pending || hidden}
        aria-label={copy.ariaLabel}
        onClick={() => {
          onActStart();
          if (row.kind === "reference") {
            settle(
              reviewFx.act(
                { kind: "decision", id: row.decision_id, basis },
                { label: `decision #${row.decision_id}` },
              ),
            );
          } else {
            settle(
              reviewFx.act(
                { kind: "vacancy", id: row.job.id, state: "unreviewed", basis },
                { label: row.job.title ?? `vacancy #${row.job.id}` },
              ),
            );
          }
        }}
      >
        {copy.label}
      </button>
      <p className="rr-saved-action-hint">{copy.hint}</p>
    </div>
  );
}

/**
 * M07A Review destination (`dest=review`) — Copenhagen saved shortlist.
 * Saved opens by default with Dismissed and Needs attention beside it;
 * Review counts (all personal decisions, independent of Browse filters)
 * label the tabs and are shown once. Rows render as Copenhagen shortlist
 * cards; reference-only entries keep their original tab with a plain
 * description, the action date and a contextual clear action when available.
 *
 * Public props are unchanged from the pre-restyle component.
 */
export function ReviewView({
  tab,
  page,
  update,
  replace,
  reviewFx,
  reviewNonce,
  resultsHeadingRef,
}: {
  tab: ReviewTab;
  page: number;
  update: (updates: Record<string, string | null>) => void;
  replace: (updates: Record<string, string | null>) => void;
  reviewFx: ReviewFx;
  reviewNonce: number;
  resultsHeadingRef: RefObject<HTMLHeadingElement | null>;
}) {
  const [hiddenKeys, setHiddenKeys] = useState<Set<string>>(new Set());
  const offset = (page - 1) * REVIEW_PAGE_SIZE;
  const query = useMemo(() => ({ tab, limit: REVIEW_PAGE_SIZE, offset }), [tab, offset]);
  const review = useFetch(() => fetchReview(query.tab, query.limit, query.offset), [
    query.tab,
    query.limit,
    query.offset,
    reviewNonce,
  ]);

  const setTab = (t: ReviewTab) => update({ tab: t === "saved" ? null : t, page: null, job: null });
  const setPage = (p: number) => {
    update({ page: p <= 1 ? null : String(p) });
    requestAnimationFrame(() => {
      if (document.querySelector('[role="dialog"]')) return;
      resultsHeadingRef.current?.focus();
    });
  };

  // Optimistic pending: an acted-on row hides while its mutation is in
  // flight; a known failure restores it (the refetch after commit is the
  // authoritative list — never a client-side total).
  const markPending = (key: string) => setHiddenKeys((prev) => new Set(prev).add(key));
  // A successful action unmounts the focused row on refetch; focus is then
  // recovered to the results heading (also covers the last row/page going away).
  const focusAfterActRef = useRef(false);
  // A failed (or superseded) action must release its pending key, otherwise
  // the row's action stays disabled and a retry is impossible.
  const unmarkPending = (key: string) =>
    setHiddenKeys((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Set(prev);
      next.delete(key);
      return next;
    });

  // Clamp a stale out-of-range page via URL replacement (like discovery).
  useEffect(() => {
    if (review.loading || !review.data || page <= 1) return;
    const total = review.data.total;
    if (total === 0) {
      replace({ page: null });
      return;
    }
    const lastPage = Math.max(1, Math.ceil(total / REVIEW_PAGE_SIZE));
    if (page > lastPage) replace({ page: lastPage === 1 ? null : String(lastPage) });
  }, [review.loading, review.data, page, replace]);

  // Drop optimistic keys once the refetched list no longer contains the row
  // (committed) or after a failure (row restored at its prior position).
  useEffect(() => {
    if (!review.data) return;
    const present = new Set(review.data.items.map((r) => (r.kind === "vacancy" ? `v${r.job.id}` : `d${r.decision_id}`)));
    setHiddenKeys((prev) => {
      const next = new Set([...prev].filter((k) => present.has(k)));
      return next.size === prev.size ? prev : next;
    });
    // The acted-on row was removed by a committed action: if focus fell to the
    // body, move it to the results heading so keyboard users keep context.
    if (focusAfterActRef.current) {
      focusAfterActRef.current = false;
      if (document.activeElement === document.body) resultsHeadingRef.current?.focus();
    }
  }, [review.data, resultsHeadingRef]);

  const data = review.data;
  return (
    <main className="content review-view rr-saved-view">
      <h2
        className="rr-saved-heading results-heading"
        tabIndex={-1}
        ref={resultsHeadingRef}
      >
        Review — your shortlist
      </h2>
      <p className="rr-saved-note">
        Review counts cover all your personal decisions, independent of the Browse filters. Saved
        vacancies stay in Browse and For You in their usual order; dismissed ones are hidden from
        discovery and can be returned here.
      </p>
      <nav className="rr-saved-tabs" aria-label="Review tabs">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            className="rr-saved-tab"
            title={t.hint}
            aria-pressed={tab === t.id}
            onClick={() => setTab(t.id)}
          >
            {t.label}
            {data && (
              <span className="rr-saved-tab-count" aria-label={`(${data.counts[t.id]} in ${t.label})`}>
                {data.counts[t.id]}
              </span>
            )}
          </button>
        ))}
      </nav>
      {reviewFx.error && (
        <p className="rr-saved-error-note" role="alert">
          {reviewFx.error}{" "}
          <button type="button" onClick={reviewFx.clearError}>
            Dismiss
          </button>
        </p>
      )}
      {!review.loading && data && data.total > 0 && (
        <p className="rr-saved-result-count" role="status">
          {data.offset + 1}–{Math.min(data.offset + data.items.length, data.total)} of {data.total}{" "}
          {tab === "conflicts" ? "conflicting vacancies" : tab}
        </p>
      )}
      {review.loading && <Loading label="Loading review…" />}
      {review.error && <ErrorBox message={review.error} onRetry={review.reload} />}
      {!review.loading && !review.error && data && data.items.length === 0 && (
        <div className="rr-saved-state">
          <EmptyState message={EMPTY_MESSAGE[tab]} />
        </div>
      )}
      {!review.loading && !review.error && data && data.items.length > 0 && (
        <>
          <ul className="rr-saved-list">
            {data.items.map((row) => {
              const key = row.kind === "vacancy" ? `v${row.job.id}` : `d${row.decision_id}`;
              const hidden = hiddenKeys.has(key);
              return (
                <SavedCard
                  key={key}
                  row={row}
                  pending={hidden}
                  onSelect={(id) => update({ job: String(id) })}
                  actions={(r) =>
                    renderActions(
                      r,
                      reviewFx,
                      hidden,
                      () => {
                        markPending(key);
                        focusAfterActRef.current = true;
                      },
                      () => unmarkPending(key),
                    )
                  }
                />
              );
            })}
          </ul>
          <div className="rr-saved-pagination">
            <Pagination total={data.total} limit={data.limit} offset={data.offset} onPage={setPage} />
          </div>
        </>
      )}
    </main>
  );
}
