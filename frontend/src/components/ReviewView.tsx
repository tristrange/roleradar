import { useEffect, useMemo, useRef, useState } from "react";
import type { RefObject } from "react";
import { fetchReview } from "../api";
import { availabilityClass, availabilityLabel, formatDateTime, workModeLabel } from "../format";
import { useFetch } from "../hooks";
import type { ReviewRow, ReviewTab } from "../types";
import type { ReviewFx } from "../reviewActions";
import { Pagination } from "./Pagination";
import { SourceCredit } from "./SourceCredit";
import { EmptyState, ErrorBox, Loading } from "./Status";

export const REVIEW_PAGE_SIZE = 25;

const TABS: { id: ReviewTab; label: string; hint: string }[] = [
  { id: "saved", label: "Saved", hint: "vacancies you saved — kept in Browse and For You, collected here" },
  { id: "dismissed", label: "Dismissed", hint: "hidden from discovery; Restore recovers them" },
  { id: "conflicts", label: "Conflicts", hint: "decisions on the same vacancy that disagree — reviewable here" },
];

const EMPTY_MESSAGE: Record<ReviewTab, string> = {
  saved: "No saved vacancies yet. Use “Review actions” on a Browse or For You row to save one.",
  dismissed: "No dismissed vacancies. Dismissed rows leave Browse and For You and can be restored here.",
  conflicts: "No conflicting decisions. Conflicts appear here when decisions on the same vacancy disagree.",
};

/** One Review row: a resolved vacancy (inspection presentation) or a
 * reference-only decision with a plain description and the action date. */
function ReviewRowItem({
  row,
  reviewFx,
  onSelect,
  hidden,
  onActStart,
  onActEnd,
}: {
  row: ReviewRow;
  reviewFx: ReviewFx;
  onSelect: (id: number) => void;
  hidden: boolean;
  onActStart: () => void;
  onActEnd: () => void;
}) {
  // act() resolves to null on a rejected/failed mutation: release the
  // optimistic pending key so the row's Restore can be retried.
  const settle = (p: Promise<unknown>) => void p.then((r) => { if (r === null) onActEnd(); });
  if (row.kind === "reference") {
    return (
      <li className={`job-row review-row review-row-reference${hidden ? " review-row-pending" : ""}`}>
        <div className="job-title-row">
          <span className="job-title review-reference-title" aria-disabled="true">
            {row.reference.resolution}
          </span>
          <span className={`badge ${row.state === "saved" ? "badge-ok" : "badge-unknown"}`}>
            {row.state === "saved" ? "Saved" : "Dismissed"}
          </span>
        </div>
        <div className="job-sub">
          <span>Reference #{row.reference.vacancy_id} · decision #{row.decision_id}</span>
          <span className="job-sep" aria-hidden="true">·</span>
          <span>acted {formatDateTime(row.decided_at)}</span>
        </div>
        {row.basis && (
          <>
            <div className="job-meta">
              <span className="job-source">Restore clears the personal decision. It does not reopen a vacancy.</span>
            </div>
            <div className="review-row-actions">
              <button
                type="button"
                className="review-btn"
                disabled={reviewFx.pending || hidden}
                aria-label={`Restore decision ${row.decision_id} (clears the personal decision)`}
                onClick={() => {
                  onActStart();
                  settle(
                    reviewFx.act(
                      { kind: "decision", id: row.decision_id, basis: row.basis },
                      { label: `decision #${row.decision_id}` },
                    ),
                  );
                }}
              >
                Restore
              </button>
            </div>
          </>
        )}
      </li>
    );
  }
  const { job, personal } = row;
  const title = job.title ?? "(content removed)";
  return (
    <li className={`job-row review-row${hidden ? " review-row-pending" : ""}`}>
      <div className="job-title-row">
        <button
          type="button"
          id={`job-row-${job.id}`}
          className="job-title"
          onClick={() => onSelect(job.id)}
        >
          {title}
        </button>
        <span className={`badge ${personal.state === "saved" ? "badge-ok" : personal.state === "conflict" ? "badge-warn" : "badge-unknown"}`}>
          {personal.state === "conflict" ? "Needs review" : personal.state === "saved" ? "Saved" : "Dismissed"}
        </span>
      </div>
      <div className="job-sub">
        <span className="job-employer">{job.employer_label ?? "Unknown employer"}</span>
        <span className="job-sep" aria-hidden="true">·</span>
        <span>{job.location_text ?? "workplace unresolved"}</span>
        <span className="job-sep" aria-hidden="true">·</span>
        <span>{workModeLabel(job.work_mode)}</span>
      </div>
      <div className="job-meta">
        {job.availability && !job.availability.discoverable && (
          <span
            className={availabilityClass(job.availability)}
            title={`${job.availability.state} (${job.availability.reason})`}
          >
            {availabilityLabel(job.availability)}
          </span>
        )}
        <span className="job-date">decided {formatDateTime(personal.decided_at)}</span>
        {personal.conflict && (
          <span className="badge badge-warn" title={`decisions: ${personal.conflict.states.join(" / ")}`}>
            conflict: {personal.conflict.states.join(" / ")}
          </span>
        )}
        {/* M09: resolved retained rows carry the same linked source credit as
            the discovery rows. Reference rows above stay content-free and
            deliberately get no source link. */}
        <SourceCredit occurrences={job.occurrences} />
      </div>
      <div className="review-row-actions">
        {personal.basis && (
          <RestoreButton
            basis={personal.basis}
            jobId={job.id}
            title={title}
            conflict={personal.state === "conflict"}
            reviewFx={reviewFx}
            hidden={hidden}
            onActStart={onActStart}
            onActEnd={onActEnd}
          />
        )}
        <span className="job-source">
          Restore clears the personal decision. It does not reopen a vacancy.
        </span>
      </div>
    </li>
  );
}

function RestoreButton({
  basis,
  jobId,
  title,
  conflict,
  reviewFx,
  hidden,
  onActStart,
  onActEnd,
}: {
  basis: string;
  jobId: number;
  title: string;
  conflict: boolean;
  reviewFx: ReviewFx;
  hidden: boolean;
  onActStart: () => void;
  onActEnd: () => void;
}) {
  return (
    <button
      type="button"
      className="review-btn"
      disabled={reviewFx.pending || hidden}
      aria-label={`Restore ${title} (clears the personal decision${conflict ? "s" : ""})`}
      onClick={() => {
        onActStart();
        void reviewFx
          .act({ kind: "vacancy", id: jobId, state: "unreviewed", basis }, { label: title })
          .then((r) => {
            if (r === null) onActEnd();
          });
      }}
    >
      {conflict ? "Restore both decisions" : "Restore"}
    </button>
  );
}

/**
 * M07A Review destination (`dest=review`): Saved opens by default with
 * Dismissed and Conflicts beside it; Review counts (all personal decisions,
 * independent of Browse filters) label the tabs. Rows sort by latest
 * contributing decision time; reference-only entries keep their original tab
 * with a plain description, the action date and Restore when available.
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
  // A successful Restore unmounts the focused row on refetch; focus is then
  // recovered to the results heading (also covers the last row/page going away).
  const focusAfterActRef = useRef(false);
  // A failed (or superseded) action must release its pending key, otherwise
  // the row's Restore stays disabled and a retry is impossible.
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
    <main className="content review-view">
      <h2 className="section-title results-heading" tabIndex={-1} ref={resultsHeadingRef}>
        Review — your decisions
      </h2>
      <p className="area-note">
        Review counts cover all your personal decisions, independent of the Browse filters. Saved
        vacancies stay in Browse and For You in their usual order; dismissed ones are hidden from
        discovery and can be restored here.
      </p>
      <nav className="tabs" aria-label="Review tabs">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            className={tab === t.id ? "tab tab-active" : "tab"}
            title={t.hint}
            aria-pressed={tab === t.id}
            onClick={() => setTab(t.id)}
          >
            {t.label}
            {data && (
              <span className="tab-count" aria-label={`(${data.counts[t.id]} in ${t.label})`}>
                {data.counts[t.id]}
              </span>
            )}
          </button>
        ))}
      </nav>
      {reviewFx.error && (
        <p className="filter-note" role="alert">
          {reviewFx.error}{" "}
          <button type="button" className="tab" onClick={reviewFx.clearError}>
            Dismiss
          </button>
        </p>
      )}
      {!review.loading && data && data.total > 0 && (
        <p className="result-count" role="status">
          {data.offset + 1}–{Math.min(data.offset + data.items.length, data.total)} of {data.total}{" "}
          {tab === "conflicts" ? "conflicting vacancies" : tab} — Review counts: {data.counts.saved}{" "}
          saved · {data.counts.dismissed} dismissed · {data.counts.conflicts} conflicts
        </p>
      )}
      {review.loading && <Loading label="Loading review…" />}
      {review.error && <ErrorBox message={review.error} onRetry={review.reload} />}
      {!review.loading && !review.error && data && data.items.length === 0 && (
        <EmptyState message={EMPTY_MESSAGE[tab]} />
      )}
      {!review.loading && !review.error && data && data.items.length > 0 && (
        <>
          <ul className="job-list">
            {data.items.map((row) => {
              const key = row.kind === "vacancy" ? `v${row.job.id}` : `d${row.decision_id}`;
              return (
                <ReviewRowItem
                  key={key}
                  row={row}
                  reviewFx={reviewFx}
                  hidden={hiddenKeys.has(key)}
                  onActStart={() => {
                    markPending(key);
                    focusAfterActRef.current = true;
                  }}
                  onActEnd={() => unmarkPending(key)}
                  onSelect={(id) => update({ job: String(id) })}
                />
              );
            })}
          </ul>
          <Pagination total={data.total} limit={data.limit} offset={data.offset} onPage={setPage} />
        </>
      )}
    </main>
  );
}
