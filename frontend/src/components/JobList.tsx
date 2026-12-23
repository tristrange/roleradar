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
import { Monogram } from "../design/monogram";
import "../cards/cards.css";
import { ReviewActions } from "./ReviewActions";
import { SourceCredit } from "./SourceCredit";

/** Compact date for the card meta row: the date part only, with the full
 * timestamp preserved in the title tooltip. Publication and discovery stay
 * distinctly labelled (M05). */
function compactCardDate(job: Job): { label: string; full: string } {
  if (job.published_at) {
    const full = `Published ${formatPublished(job.published_at, job.published_at_precision)}`;
    const day = job.published_at.slice(0, 10);
    const precision = job.published_at_precision === "day" ? " (day)" : "";
    return { label: `Published ${day}${precision}`, full };
  }
  const full = `Discovered ${formatDateTime(firstDiscoveredAt(job))}`;
  return { label: `Discovered ${firstDiscoveredAt(job).slice(0, 10)}`, full };
}

/** Compact eligibility label for the card; the full label stays in the
 * tooltip and detail surface. Unknowns remain explicitly labelled. */
function compactEligibilityLabel(eligibility: Job["denmark_eligibility"]): string {
  switch (eligibility) {
    case "eligible":
      return "DK-eligible";
    case "ineligible":
      return "Not DK-eligible";
    case "unknown":
      return "DK eligibility unknown";
  }
}

/**
 * M05B: one semantic list of compact vacancy rows. Reading order per row:
 * title first (the row action), employer and location second, then mode,
 * eligibility or workplace uncertainty as relevant, plus one explicit date
 * and the source credit. On narrow screens the same order stacks. Raw claims
 * and further dates live in the detail surface, not here.
 *
 * M07A: each retained row carries direct Save / Dismiss / Restore controls
 * next to the title and a short Saved label for saved rows.
 *
 * Copenhagen redesign (Task 04): compact ivory cards with a deterministic
 * local monogram, typographic hierarchy (serif display title, muted employer
 * + date line), sage selected styling via the optional selectedId prop, and
 * sparse evidence chips rendered only when the underlying fields support
 * them. All M05B/M07A text contracts, class hooks and anchor IDs are
 * preserved; the visual layer lives in cards/cards.css scoped under .rr-cards.
 */
export function JobList({
  jobs,
  onSelect,
  onReviewAction,
  pendingReview,
  selectedId,
}: {
  jobs: Job[];
  onSelect: (id: number) => void;
  onReviewAction?: (job: Job, state: "saved" | "dismissed" | "unreviewed") => void;
  pendingReview?: boolean;
  /** Currently selected vacancy id (detail open). Drives sage card styling
   *  and aria-current; null/undefined means no selection. */
  selectedId?: number | null;
}) {
  return (
    <ul className="job-list rr-cards" aria-label="Vacancy results">
      {jobs.map((job) => {
        const areaBadge = workplaceBadge(job);
        const selected = selectedId != null && selectedId === job.id;
        // One explicit date: publication when the source gave one (with its
        // precision), otherwise the first RoleRadar discovery. Both stay
        // distinctly labelled in the detail surface. The card shows a compact
        // form; the full timestamp is in the tooltip.
        const date = compactCardDate(job);
        return (
          <li
            key={job.id}
            className={`job-row rr-card-item${selected ? " rr-card-selected" : ""}`}
            aria-current={selected ? "true" : undefined}
          >
            <div className="rr-card-grid">
              <Monogram
                employerLabel={job.employer_label}
                vacancyId={job.id}
                className="rr-card-monogram"
              />
              <div className="rr-card-content">
                <div className="rr-card-employer-line">
                  <span className="job-employer">{job.employer_label ?? "Unknown employer"}</span>
                </div>
                <button
                  type="button"
                  id={`job-row-${job.id}`}
                  className="job-title"
                  onClick={() => onSelect(job.id)}
                >
                  {job.title ?? "(content removed)"}
                </button>
                <div className="job-sub">
                  <span>{job.location_text ?? "workplace unresolved"}</span>
                </div>
              </div>
              {onReviewAction && (
                <div className="rr-card-actions-col">
                  <ReviewActions
                    job={job}
                    pending={pendingReview ?? false}
                    onAct={(state) => onReviewAction(job, state)}
                  />
                </div>
              )}
            </div>
            <div className="job-meta">
              <span className="job-date rr-card-date" title={date.full}>{date.label}</span>
              <span className={`badge badge-mode-${job.work_mode}`}>
                {workModeLabel(job.work_mode)}
              </span>
              {job.work_mode === "remote" && (
                <span
                  className={eligibilityClass(job.denmark_eligibility)}
                  title={eligibilityLabel(job.denmark_eligibility)}
                >
                  {compactEligibilityLabel(job.denmark_eligibility)}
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
              {/* M09: source credit as linked names (original listing when
                  recorded, else the source site) — plain text when no safe
                  URL exists. */}
              <SourceCredit occurrences={job.occurrences} />
            </div>
            {job.relevance && (
              <div className="relevance-line" title={relevanceTooltip(job.relevance)}>
                {/* M06A.1: the list line shows only the occupational role-match
                    label; full reasons, dimensions and rule metadata live in
                    the tooltip and the detail surface (pre-PR correction:
                    raw evidence moves to disclosures, cards stay compact). */}
                <span className={roleMatchClass(job.relevance.role_match)}>
                  {roleMatchLabel(job.relevance.role_match)}
                </span>
                {job.relevance.unknowns.length > 0 && (
                  <span className="relevance-reasons">
                    unknown: {job.relevance.unknowns.join(", ")}
                  </span>
                )}
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}
