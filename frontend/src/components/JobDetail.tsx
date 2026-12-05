import { Fragment } from "react";
import {
  availabilityClass,
  availabilityLabel,
  eligibilityClass,
  eligibilityLabel,
  formatDateTime,
  formatPublished,
  roleMatchLabel,
  safeUrl,
  suitabilityClass,
  workModeLabel,
  workplaceLabel,
} from "../format";
import type { Job, Occurrence } from "../types";
import { ErrorBox, Loading } from "./Status";

function ExternalLink({ url, label }: { url: string | null; label: string }) {
  const safe = safeUrl(url);
  if (!safe) return <span className="link-missing">{label}: none recorded</span>;
  return (
    <a href={safe} target="_blank" rel="noreferrer noopener">
      {label}
    </a>
  );
}

function OccurrenceCard({ occurrence }: { occurrence: Occurrence }) {
  const site = safeUrl(occurrence.source.url);
  return (
    <article className="occurrence">
      <h4>
        {site ? (
          <a href={site} target="_blank" rel="noreferrer noopener">
            {occurrence.source.name}
          </a>
        ) : (
          occurrence.source.name
        )}{" "}
        <span className="occ-id">#{occurrence.external_id}</span>
      </h4>
      <dl className="kv">
        <dt>Work mode</dt>
        <dd>{workModeLabel(occurrence.work_mode)}</dd>
        <dt>Employment type</dt>
        <dd>{occurrence.employment_type ?? "unknown"}</dd>
        <dt>Location (as listed)</dt>
        <dd>{occurrence.location_text ?? "unresolved"}</dd>
        <dt>Geography evidence (raw)</dt>
        <dd className="raw">{occurrence.geography_text ?? "none recorded"}</dd>
        {occurrence.candidate_locations && (
          <>
            <dt>Candidate locations (as listed)</dt>
            <dd>{occurrence.candidate_locations.join(", ")}</dd>
          </>
        )}
        {occurrence.timezone_restrictions && (
          <>
            <dt>Timezone restrictions (as listed)</dt>
            <dd>{occurrence.timezone_restrictions.join(", ")}</dd>
          </>
        )}
        {occurrence.upstream_source && (
          <>
            <dt>Upstream board</dt>
            <dd>
              {occurrence.upstream_source}
              {occurrence.upstream_external_id ? ` / ${occurrence.upstream_external_id}` : ""}
            </dd>
          </>
        )}
        <dt>Published</dt>
        <dd>{formatPublished(occurrence.published_at, occurrence.published_at_precision)}</dd>
        <dt>Provider expiry</dt>
        <dd>{occurrence.expires_at ? formatDateTime(occurrence.expires_at) : "none recorded"}</dd>
        <dt>First observed (RoleRadar)</dt>
        <dd>{formatDateTime(occurrence.first_observed_at)}</dd>
        <dt>Last observed (RoleRadar)</dt>
        <dd>{formatDateTime(occurrence.last_observed_at)}</dd>
        <dt>Last verified</dt>
        <dd>{occurrence.last_verified_at ? formatDateTime(occurrence.last_verified_at) : "not verified"}</dd>
        <dt>Availability</dt>
        <dd>
          <span
            className={availabilityClass(occurrence.availability)}
            title={
              occurrence.availability
                ? `${occurrence.availability.state} (${occurrence.availability.reason})` +
                  (occurrence.availability.evidence_at ? ` · evidence ${occurrence.availability.evidence_at}` : "")
                : undefined
            }
          >
            {availabilityLabel(occurrence.availability)}
          </span>
          {occurrence.availability?.recheck_due === true && (
            <span className="badge badge-unknown">recheck due</span>
          )}
        </dd>
        <dt>Links</dt>
        <dd className="links">
          <ExternalLink url={occurrence.listing_url} label="Original listing" />
          <ExternalLink url={occurrence.apply_url} label="Apply" />
        </dd>
      </dl>
    </article>
  );
}

export function JobDetail({
  jobId,
  state,
  onClose,
  onInspect,
}: {
  jobId: number;
  state: { data: Job | null; error: string | null; loading: boolean; reload: () => void };
  onClose: () => void;
  // M05A: shown when a list-presentation detail answers 409
  // (not in the current discovery feed) — opens the retained inspection.
  onInspect?: () => void;
}) {
  const { data: job, error, loading, reload } = state;
  const notInFeed = error !== null && error.includes("not in the current discovery feed");
  return (
    <div className="overlay" role="dialog" aria-modal="true" aria-label="Vacancy detail">
      <div className="detail">
        <header className="detail-header">
          <div>
            <h2>{job?.title ?? (job?.state === "content_free" ? "Content unavailable" : `Vacancy #${jobId}`)}</h2>
            {job?.state === "content_free" && (
              <div className="detail-sub">This handle's source content was removed; it resolves as an explicit unavailable result.</div>
            )}
            {job && (
              <div className="detail-sub">
                {job.employer_label ?? "Unknown employer"} · {workModeLabel(job.work_mode)} ·{" "}
                {job.location_text ?? "unresolved location"}
              </div>
            )}
          </div>
          <button type="button" onClick={onClose} aria-label="Close detail">
            ✕
          </button>
        </header>
        {loading && <Loading label="Loading vacancy…" />}
        {error && (
          <>
            <ErrorBox message={error} onRetry={reload} />
            {notInFeed && onInspect && (
              <p>
                <button type="button" onClick={onInspect}>
                  Open retained inspection (availability=inspect)
                </button>
              </p>
            )}
          </>
        )}
        {job && (
          <div className="detail-body">
            <dl className="kv">
              <dt>Denmark eligibility</dt>
              <dd>
                <span className={eligibilityClass(job.denmark_eligibility)}>
                  {eligibilityLabel(job.denmark_eligibility)}
                </span>
              </dd>
              <dt>Geography evidence (raw)</dt>
              <dd className="raw">{job.geography_text ?? "none recorded"}</dd>
              <dt>Workplace (shared verdict)</dt>
              <dd title={job.workplace?.evidence ?? ""}>
                {workplaceLabel(job.workplace)}
                {job.workplace?.field && job.workplace?.source_key
                  ? ` — via ${job.workplace.field}, source ${job.workplace.source_key}`
                  : ""}
              </dd>
              <dt>Eligibility evidence</dt>
              <dd className="raw">
                {job.eligibility_evidence
                  ? `basis: ${String(job.eligibility_evidence.basis ?? "none")} · decision: ${String(job.eligibility_evidence.decision ?? "unknown")}`
                  : "none recorded"}
              </dd>
              <dt>Published</dt>
              <dd>{formatPublished(job.published_at, job.published_at_precision)}</dd>
              <dt>Provider expiry</dt>
              <dd>
                {job.expires_at ? formatDateTime(job.expires_at) : "none recorded"}
                {job.provider_expiry_elapsed === true && (
                  <span className="badge badge-warn"> elapsed — not proof of closure</span>
                )}
              </dd>
              <dt>In catalog since</dt>
              <dd>{formatDateTime(job.created_at)}</dd>
              <dt>Availability</dt>
              <dd>
                <span
                  className={availabilityClass(job.availability)}
                  title={
                    job.availability
                      ? `${job.availability.state} (${job.availability.reason})` +
                        (job.availability.evidence_at ? ` · evidence ${job.availability.evidence_at}` : "")
                      : undefined
                  }
                >
                  {availabilityLabel(job.availability)}
                </span>
                {job.availability?.recheck_due === true && (
                  <span className="badge badge-unknown">recheck due</span>
                )}
                {job.availability && !job.availability.discoverable && (
                  <span className="badge badge-unknown">outside the normal discovery feed</span>
                )}
              </dd>
              {job.relevance && (
                <>
                  <dt>Relevance</dt>
                  <dd>
                    <span className={suitabilityClass(job.relevance.suitability)}>
                      {job.relevance.suitability}
                    </span>{" "}
                    <span className="badge badge-unknown">
                      uncertainty {job.relevance.uncertainty}
                    </span>{" "}
                    <span className="badge badge-unknown">
                      role: {roleMatchLabel(job.relevance.role_match)}
                    </span>{" "}
                    <span className="relevance-note">
                      read-time, not saved · rules v{job.relevance.rules_version} · profile{" "}
                      {job.relevance.profile_source} · scope {job.relevance.scope} · order key [
                      {job.relevance.sort_key.join(", ")}]
                    </span>
                  </dd>
                  {job.relevance.dimensions.map((d) => (
                    <Fragment key={d.dimension}>
                      <dt>Relevance · {d.dimension}</dt>
                      <dd>
                        {d.value}
                        {d.unknown && <span className="badge badge-unknown">unknown</span>}
                        {d.evidence.length > 0 && (
                          <span className="relevance-note"> — {d.evidence.join("; ")}</span>
                        )}
                      </dd>
                    </Fragment>
                  ))}
                  <dt>Relevance · unknowns</dt>
                  <dd>{job.relevance.unknowns.join(", ") || "none"}</dd>
                </>
              )}
            </dl>
            <h3>Source occurrences ({job.occurrences.length})</h3>
            {job.occurrences.map((o) => (
              <OccurrenceCard key={`${o.source.key}:${o.external_id}`} occurrence={o} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
