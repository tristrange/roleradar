import { eligibilityClass, eligibilityLabel, formatDateTime, formatPublished, workModeLabel } from "../format";
import type { Job } from "../types";

export function JobTable({ jobs, onSelect }: { jobs: Job[]; onSelect: (id: number) => void }) {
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
                {job.title}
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
            </td>
            <td data-label="Employer">{job.employer_label ?? "—"}</td>
            <td data-label="Location">{job.location_text ?? "unresolved"}</td>
            <td data-label="Mode">
              <span className={`badge badge-mode-${job.work_mode}`}>{workModeLabel(job.work_mode)}</span>
            </td>
            <td data-label="Source">
              {job.occurrences.map((o) => o.source.name).join(", ")}
            </td>
            <td data-label="Published">{formatPublished(job.published_at, null)}</td>
            <td data-label="Discovered">{formatDateTime(job.occurrences[0]?.last_observed_at ?? job.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
