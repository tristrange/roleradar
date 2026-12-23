import type { ReactNode } from "react";
import { availabilityLabel, formatDateTime, workModeLabel } from "../format";
import type { ReviewRow } from "../types";
import { SourceCredit } from "../components/SourceCredit";
import { Monogram } from "../design/monogram";

/**
 * Copenhagen saved/review card. Renders one Review row — a resolved vacancy
 * (inspection presentation) or a content-free reference — as a practical
 * shortlist card consistent with the Copenhagen design system.
 *
 * Pure presentation: all action logic stays in the parent (ReviewView) via
 * the render-prop `actions` slot. No data fetching, no state.
 */

/** Availability pill: distinguishes stale, closed, and unknown states. */
function AvailabilityPill({ row }: { row: Extract<ReviewRow, { kind: "vacancy" }> }) {
  const av = row.job.availability;
  if (!av) return null;
  if (av.discoverable && av.state === "active") return null; // normal state, no pill needed

  let cls = "rr-saved-pill-unknown";
  if (av.state === "canonical_closed") cls = "rr-saved-pill-closed";
  else if (av.state === "provider_closed" || av.state === "provider_expired") cls = "rr-saved-pill-closed";
  else if (av.state === "stale" || av.state === "recheck" || av.state === "missing") cls = "rr-saved-pill-stale";

  return (
    <span
      className={`rr-saved-pill ${cls}`}
      title={`${av.state} (${av.reason})`}
    >
      {availabilityLabel(av)}
    </span>
  );
}

export interface SavedCardProps {
  row: ReviewRow;
  /** True while this row's mutation is optimistically pending. */
  pending: boolean;
  /** Render-prop for the action area (buttons + hint). */
  actions: (row: ReviewRow) => ReactNode;
  /** Called when the card title is activated (resolved vacancies only). */
  onSelect: (id: number) => void;
}

export function SavedCard({ row, pending, actions, onSelect }: SavedCardProps) {
  if (row.kind === "reference") {
    return (
      <li
        className={`rr-saved-card rr-saved-card-reference${pending ? " rr-saved-card-pending" : ""}`}
        data-testid={`saved-ref-${row.decision_id}`}
      >
        <Monogram
          employerLabel={null}
          vacancyId={row.decision_id}
          className="rr-saved-monogram rr-saved-monogram-reference"
        />
        <div className="rr-saved-card-body">
          <span className="rr-saved-card-title rr-saved-card-title-static">
            {row.reference.resolution}
          </span>
          <span className="rr-saved-reference-meta">
            <span>
              Reference #{row.reference.vacancy_id} · decision #{row.decision_id}
            </span>
            <span className="rr-saved-sep" aria-hidden="true">
              ·
            </span>
            <span>acted {formatDateTime(row.decided_at)}</span>
          </span>
          {row.reference.reason && (
            <span className="rr-saved-reference-reason">{row.reference.reason}</span>
          )}
          <span className="rr-saved-card-meta">
            <span
              className={`rr-saved-pill ${
                row.state === "saved" ? "rr-saved-pill-saved" : "rr-saved-pill-dismissed"
              }`}
            >
              {row.state === "saved" ? "Saved" : "Dismissed"}
            </span>
            <span className="rr-saved-pill rr-saved-pill-reference">content-free reference</span>
          </span>
        </div>
        {actions(row)}
      </li>
    );
  }

  const { job, personal } = row;
  const title = job.title ?? "(content removed)";
  const isConflict = personal.state === "conflict";

  return (
    <li
      className={`rr-saved-card${isConflict ? " rr-saved-card-conflict" : ""}${pending ? " rr-saved-card-pending" : ""}`}
      data-testid={`saved-job-${job.id}`}
    >
      <Monogram
        employerLabel={job.employer_label}
        vacancyId={job.id}
        className="rr-saved-monogram"
      />
      <div className="rr-saved-card-body">
        <span className="rr-saved-card-employer">
          {job.employer_label ?? "Unknown employer"}
          <span className="rr-saved-card-decided">
            {" "}
            · decided {formatDateTime(personal.decided_at)}
          </span>
        </span>
        <button
          type="button"
          id={`job-row-${job.id}`}
          className="rr-saved-card-title"
          onClick={() => onSelect(job.id)}
        >
          {title}
        </button>
        <span className="rr-saved-card-sub">
          <span>{job.location_text ?? "workplace unresolved"}</span>
          <span className="rr-saved-sep" aria-hidden="true">
            ·
          </span>
          <span>{workModeLabel(job.work_mode)}</span>
        </span>
        <span className="rr-saved-card-meta">
          {isConflict ? (
            <span className="rr-saved-pill rr-saved-pill-conflict">Needs attention</span>
          ) : personal.state === "saved" ? (
            <span className="rr-saved-pill rr-saved-pill-saved">Saved</span>
          ) : (
            <span className="rr-saved-pill rr-saved-pill-dismissed">Dismissed</span>
          )}
          <AvailabilityPill row={row} />
          <SourceCredit occurrences={job.occurrences} />
        </span>
        {personal.conflict && (
          <span className="rr-saved-conflict-detail">
            Conflicting decisions: {personal.conflict.states.join(" / ")} —{" "}
            {personal.conflict.decided_at.map((d) => formatDateTime(d)).join(" / ")}. Clearing
            both decisions is explicit and safe; neither timestamp picks a winner.
          </span>
        )}
      </div>
      {actions(row)}
    </li>
  );
}
