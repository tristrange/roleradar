import {
  availabilityClass,
  availabilityLabel,
  eligibilityClass,
  eligibilityLabel,
  firstDiscoveredAt,
  formatDateTime,
  formatPublished,
  relevanceTooltip,
  roleMatchClass,
  roleMatchLabel,
  workModeLabel,
  workplaceBadge,
} from "../format";
import type { Job } from "../types";
import { ReviewActions } from "./ReviewActions";
import { SourceCredit } from "./SourceCredit";

/**
 * M05B: one semantic list of compact vacancy rows. Reading order per row:
 * title first (the row action), employer and location second, then mode,
 * eligibility or workplace uncertainty as relevant, plus one explicit date
 * and the source credit. On narrow screens the same order stacks. Raw claims
 * and further dates live in the detail surface, not here.
 *
 * M07A: each retained row also carries one compact "Review actions" button
 * next to the title (Save / Dismiss / Restore) and a short Saved label for
 * saved rows.
 */
export function JobList({
  jobs,
  onSelect,
  onReviewAction,
  pendingReview,
}: {
  jobs: Job[];
  onSelect: (id: number) => void;
  onReviewAction?: (job: Job, state: "saved" | "dismissed" | "unreviewed") => void;
  pendingReview?: boolean;
}) {
  return (
    <ul className="job-list">
      {jobs.map((job) => {
        const areaBadge = workplaceBadge(job);
        // One explicit date: publication when the source gave one (with its
        // precision), otherwise the first RoleRadar discovery. Both stay
        // distinctly labelled in the detail surface.
        const date = job.published_at
          ? `Published ${formatPublished(job.published_at, job.published_at_precision)}`
          : `Discovered ${formatDateTime(firstDiscoveredAt(job))}`;
        return (
          <li key={job.id} className="job-row">
            <div className="job-title-row">
              <button
                type="button"
                id={`job-row-${job.id}`}
                className="job-title"
                onClick={() => onSelect(job.id)}
              >
                {job.title ?? "(content removed)"}
              </button>
              {onReviewAction && (
                <ReviewActions
                  job={job}
                  pending={pendingReview ?? false}
                  onAct={(state) => onReviewAction(job, state)}
                />
              )}
            </div>
            <div className="job-sub">
              <span className="job-employer">{job.employer_label ?? "Unknown employer"}</span>
              <span className="job-sep" aria-hidden="true">
                ·
              </span>
              <span>{job.location_text ?? "workplace unresolved"}</span>
            </div>
            <div className="job-meta">
              <span className={`badge badge-mode-${job.work_mode}`}>
                {workModeLabel(job.work_mode)}
              </span>
              {job.work_mode === "remote" && (
                <span className={eligibilityClass(job.denmark_eligibility)}>
                  {eligibilityLabel(job.denmark_eligibility)}
                </span>
              )}
              {areaBadge && (
                <span className="badge badge-unknown" title={areaBadge.title}>
                  {areaBadge.label}
                </span>
              )}
              {job.availability && !job.availability.discoverable && (
                <span
                  className={availabilityClass(job.availability)}
                  title={
                    `${job.availability.state} (${job.availability.reason})` +
                    (job.availability.evidence_at ? ` · evidence ${job.availability.evidence_at}` : "")
                  }
                >
                  {availabilityLabel(job.availability)}
                </span>
              )}
              <span className="job-date">{date}</span>
              {/* M09: source credit as linked names (original listing when
                  recorded, else the source site) — plain text when no safe
                  URL exists. */}
              <SourceCredit occurrences={job.occurrences} />
            </div>
            {job.relevance && (
              <div className="relevance-line" title={relevanceTooltip(job.relevance)}>
                {/* M06A.1: the list line prefers the occupational role-match
                    label plus short evidence; the overall suitability stays in
                    the tooltip and the detail. */}
                <span className={roleMatchClass(job.relevance.role_match)}>
                  {roleMatchLabel(job.relevance.role_match)}
                </span>
                <span className="relevance-reasons">{job.relevance.reasons.join(" · ")}</span>
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}
