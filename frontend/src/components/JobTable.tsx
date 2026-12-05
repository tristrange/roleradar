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

export function JobTable({
  jobs,
  onSelect,
}: {
  jobs: Job[];
  onSelect: (id: number) => void;
}) {
  return (
    <table className="jobs">
      <thead>
        <tr>
          <th>Title</th>
          <th>Employer</th>
          <th>Location</th>
          <th>Mode</th>
          <th>Source</th>
          <th>Published</th>
          <th>Discovered</th>
        </tr>
      </thead>
      <tbody>
        {jobs.map((job) => (
          <tr key={job.id}>
            <td data-label="Title">
              <button type="button" className="job-title" onClick={() => onSelect(job.id)}>
                {job.title ?? "(content removed)"}
              </button>
              {job.work_mode === "remote" && (
                <span className={eligibilityClass(job.denmark_eligibility)}>
                  {eligibilityLabel(job.denmark_eligibility)}
                </span>
              )}
              {job.provider_expiry_elapsed === true && (
                <span className="badge badge-warn" title="Provider expiry elapsed; not proof of closure">
                  provider expiry elapsed
                </span>
              )}
              <span
                className={availabilityClass(job.availability)}
                title={
                  job.availability
                    ? `Availability: ${job.availability.state} (${job.availability.reason})` +
                      (job.availability.evidence_at ? ` · evidence ${job.availability.evidence_at}` : "")
                    : "Availability unknown"
                }
              >
                {availabilityLabel(job.availability)}
              </span>
              {job.relevance && (
                <span
                  className="relevance-line"
                  title={relevanceTooltip(job.relevance)}
                >
                  {/* M06A.1: the list line prefers the occupational role-match
                      label plus short evidence/unknowns; the overall
                      suitability badge stays in the tooltip and detail. */}
                  <span className={roleMatchClass(job.relevance.role_match)}>
                    {roleMatchLabel(job.relevance.role_match)}
                  </span>
                  <span className="relevance-reasons">{job.relevance.reasons.join(" · ")}</span>
                </span>
              )}
            </td>
            <td data-label="Employer">{job.employer_label ?? "—"}</td>
            <td data-label="Location">
              {job.location_text ?? "unresolved"}
              {/* M05A: the area badge uses the backend's typed workplace
                  verdict (shared place matcher) — no raw-text guess here. */}
              {(() => {
                const badge = workplaceBadge(job);
                return badge ? (
                  <span className="badge badge-unknown" title={badge.title}>
                    {badge.label}
                  </span>
                ) : null;
              })()}
            </td>
            <td data-label="Mode">
              <span className={`badge badge-mode-${job.work_mode}`}>{workModeLabel(job.work_mode)}</span>
            </td>
            <td data-label="Source">
              {job.occurrences.map((o) => o.source.name).join(", ")}
            </td>
            <td data-label="Published">{formatPublished(job.published_at, job.published_at_precision)}</td>
            <td data-label="Discovered">{formatDateTime(firstDiscoveredAt(job))}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
