import { Fragment } from "react";
import type { ApplicationEntrySlotProps } from "../applications/contracts";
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
import type { ReviewFx } from "../reviewActions";
import { ReviewActions } from "../components/ReviewActions";
import { SourceCredit } from "../components/SourceCredit";
import { Harbour } from "../design/Harbour";
import { Monogram } from "../design/monogram";
import "./detail.css";

/** Collect distinct supported action URLs across the presented occurrences.
 * The original listing and the apply action use ONLY their corresponding
 * URLs: a listing URL is never presented as an apply URL. */
function actionLinks(job: Job): { listings: string[]; applies: string[] } {
  const listings: string[] = [];
  const applies: string[] = [];
  for (const occ of job.occurrences) {
    const listing = safeUrl(occ.listing_url);
    const apply = safeUrl(occ.apply_url);
    if (listing && !listings.includes(listing)) listings.push(listing);
    if (apply && !applies.includes(apply)) applies.push(apply);
  }
  return { listings, applies };
}

function ActionLinks({ job }: { job: Job }) {
  const { listings, applies } = actionLinks(job);
  return (
    <div className="detail-actions rr-detail-actions">
      {listings.length > 0 ? (
        listings.map((url) => (
          <a key={url} className="action-link" href={url} target="_blank" rel="noreferrer noopener">
            Open original listing
          </a>
        ))
      ) : (
        <span className="link-missing">Original listing: none recorded</span>
      )}
      {applies.length > 0 ? (
        applies.map((url) => (
          <a key={url} className="action-link action-apply" href={url} target="_blank" rel="noreferrer noopener">
            Apply on the source site
          </a>
        ))
      ) : (
        <span className="link-missing">Apply: no supported application link recorded</span>
      )}
    </div>
  );
}

function OccurrenceCard({ occurrence }: { occurrence: Occurrence }) {
  const site = safeUrl(occurrence.source.url);
  return (
    <article className="occurrence rr-detail-occurrence">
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
          {safeUrl(occurrence.listing_url) ? (
            <a href={safeUrl(occurrence.listing_url)!} target="_blank" rel="noreferrer noopener">
              Original listing
            </a>
          ) : (
            <span className="link-missing">Original listing: none recorded</span>
          )}
          {safeUrl(occurrence.apply_url) ? (
            <a href={safeUrl(occurrence.apply_url)!} target="_blank" rel="noreferrer noopener">
              Apply
            </a>
          ) : (
            <span className="link-missing">Apply: none recorded</span>
          )}
        </dd>
      </dl>
    </article>
  );
}

/**
 * Shared detail body for the Copenhagen redesign. Used by all three
 * presentations (modal, pane, focus) — only the container differs.
 *
 * Content order follows the approved reference: harbour banner, company
 * identity (monogram + employer + source credit), title, employment/location
 * facts, supported action links, evidence-backed "Why this role" (or "Why
 * this appears" without a relevance assessment), review actions, then
 * dates/provenance and raw source occurrences behind explicit disclosures.
 *
 * Only supported content is shown. Labels come from the API projection
 * (workplace verdict, eligibility, relevance) — never inferred from free
 * text. A listing URL is never substituted for an apply URL. Technical
 * scores (sort key, rules version) stay inside the relevance disclosure.
 *
 * The heading level is configurable: modal uses h2 (the page h1 is the app
 * brand), pane and focus may sit at a different level in their container.
 */
export function DetailBody({
  job,
  jobId,
  reviewFx,
  onReviewAct,
  headingLevel = 2,
  showReviewFeedback = true,
  titleId = "detail-heading",
  presentation = "modal",
  applicationEntry,
}: {
  job: Job;
  jobId: number;
  reviewFx?: ReviewFx;
  /** Called when a review action is initiated, so the presentation can
   *  restore focus after the post-mutation refetch. */
  onReviewAct?: () => void;
  headingLevel?: 1 | 2 | 3;
  /** Whether the review undo bar renders inside this body. Focus presentation
   *  passes false — the Focus agent's dialog coordinates the single feedback
   *  surface with App. */
  showReviewFeedback?: boolean;
  titleId?: string;
  /** Current presentation, exposed as a data attribute for scoped CSS. */
  presentation?: "modal" | "pane" | "focus";
  /** M07B task 07: frozen 01 entry slot props. When present, the primary
   *  Prepare application action renders (disabled with its reason when the
   *  context disallows it) beside a Career profile link. Absent while the
   *  host has not bound the application workspace — no dead controls. */
  applicationEntry?: ApplicationEntrySlotProps;
}) {
  const TitleTag = `h${headingLevel}` as "h1" | "h2" | "h3";
  const whyId = `${titleId}-why`;

  return (
    <div className="rr-detail-body" data-presentation={presentation}>
      <div className="rr-detail-banner">
        <Harbour className="rr-detail-harbour" />
      </div>
      <div className="rr-detail-inside">
        <header className="detail-header rr-detail-header">
          <Monogram
            employerLabel={job.employer_label}
            vacancyId={job.id}
            className="rr-detail-monogram rr-detail-monogram-lg"
          />
          <div className="rr-detail-identity">
            <TitleTag id={titleId} className="rr-detail-title">
              {job.title ?? (job.state === "content_free" ? "Content unavailable" : `Vacancy #${jobId}`)}
            </TitleTag>
            {job.state === "content_free" && (
              <div className="detail-sub">
                This handle's source content was removed; it resolves as an explicit unavailable result.
              </div>
            )}
            <div className="detail-sub rr-detail-sub">
              {job.employer_label ?? "Unknown employer"} · {workModeLabel(job.work_mode)} ·{" "}
              {job.location_text ?? "workplace unresolved"}
              {job.occurrences.length > 0 && (
                <>
                  {" "}
                  · <SourceCredit occurrences={job.occurrences} />
                </>
              )}
            </div>
          </div>
        </header>

        <div className="detail-body rr-detail-content">
          <ActionLinks job={job} />

          {applicationEntry && (
            <div className="rr-detail-entry" role="group" aria-label="Application actions">
              <button
                type="button"
                className="rr-detail-prepare"
                disabled={
                  applicationEntry.disabledReason !== null ||
                  applicationEntry.targetHandle === null
                }
                aria-label={
                  applicationEntry.roleContext?.title
                    ? `Prepare application for ${applicationEntry.roleContext.title}`
                    : "Prepare application"
                }
                onClick={() => {
                  // Guard on the slot state at click time: a disabled or
                  // handle-less entry never fires, and the exact requested
                  // handle (alias preserved) is passed through unchanged.
                  const handle = applicationEntry.targetHandle;
                  if (handle !== null && applicationEntry.disabledReason === null) {
                    applicationEntry.onPrepare(handle);
                  }
                }}
              >
                Prepare application
              </button>
              <button
                type="button"
                className="rr-detail-profile-link"
                onClick={applicationEntry.onOpenProfile}
              >
                Career profile
              </button>
              {applicationEntry.disabledReason !== null && (
                <p className="rr-detail-entry-reason">{applicationEntry.disabledReason}</p>
              )}
            </div>
          )}

          {reviewFx && job.action_basis && (
            <div className="detail-review rr-detail-review" role="group" aria-label="Review actions">
              <div className="detail-review-row">
                <span
                  className={`badge ${
                    job.personal_state === "saved"
                      ? "badge-ok"
                      : job.personal_state === "conflict"
                        ? "badge-warn"
                        : job.personal_state === "dismissed"
                          ? "badge-unknown"
                          : "badge-unknown"
                  }`}
                >
                  {job.personal_state === "saved"
                    ? "Saved"
                    : job.personal_state === "dismissed"
                      ? "Dismissed"
                      : job.personal_state === "conflict"
                        ? "Needs review (conflicting decisions)"
                        : "Unreviewed"}
                </span>
                <ReviewActions
                  job={job}
                  pending={reviewFx.pending}
                  variant="detail"
                  onAct={(next) => {
                    onReviewAct?.();
                    void reviewFx.act(
                      // The action basis is bound to the originally requested
                      // handle: when this detail was served through an absorbed
                      // alias, mutate that handle, not the canonical job.id.
                      {
                        kind: "vacancy",
                        id: job.resolved_from ?? job.id,
                        state: next,
                        basis: job.action_basis ?? "",
                      },
                      { label: job.title ?? `vacancy #${job.id}` },
                    );
                  }}
                />
              </div>
              {showReviewFeedback && reviewFx.undo && (
                <div className="undo-bar undo-bar-modal">
                  <span>{reviewFx.undo.label}.</span>
                  <button
                    type="button"
                    className="tab undo-btn"
                    onClick={() => {
                      onReviewAct?.();
                      void reviewFx.undoNow();
                    }}
                    disabled={reviewFx.pending}
                    aria-label={`Undo ${reviewFx.undo.label}`}
                  >
                    Undo
                  </button>
                </div>
              )}
            </div>
          )}

          <div className="rr-detail-why" role="group" aria-labelledby={whyId}>
            <h3 id={whyId}>{job.relevance ? "Why ranked here" : "Why this appears"}</h3>
            <dl className="kv">
              <dt>Workplace</dt>
              <dd title={job.workplace?.evidence ?? ""}>
                {workplaceLabel(job.workplace)}
              </dd>
              <dt>Work mode</dt>
              <dd>{workModeLabel(job.work_mode)}</dd>
              <dt>Denmark eligibility</dt>
              <dd>
                <span className={eligibilityClass(job.denmark_eligibility)}>
                  {eligibilityLabel(job.denmark_eligibility)}
                </span>
              </dd>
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
                      role: {roleMatchLabel(job.relevance.role_match)}
                    </span>
                    {job.relevance.unknowns.length > 0 && (
                      <span className="relevance-note">
                        {" "}· unknown: {job.relevance.unknowns.join(", ")}
                      </span>
                    )}
                  </dd>
                </>
              )}
            </dl>
            {job.relevance && (
              <details className="disclosure rr-detail-disclosure">
                <summary>Ranking detail — dimensions, evidence and rule metadata</summary>
                <dl className="kv">
                  <dt>Rule set</dt>
                  <dd>
                    rules v{job.relevance.rules_version} · profile {job.relevance.profile_source} ·
                    scope {job.relevance.scope} · order key [{job.relevance.sort_key.join(", ")}] ·
                    uncertainty {job.relevance.uncertainty} · read-time, not saved
                  </dd>
                  {job.relevance.dimensions.map((d) => (
                    <Fragment key={d.dimension}>
                      <dt>{d.dimension}</dt>
                      <dd>
                        {d.value}
                        {d.unknown && <span className="badge badge-unknown">unknown</span>}
                        {d.evidence.length > 0 && (
                          <span className="relevance-note"> — {d.evidence.join("; ")}</span>
                        )}
                      </dd>
                    </Fragment>
                  ))}
                  <dt>Reasons</dt>
                  <dd>{job.relevance.reasons.join(" · ") || "none"}</dd>
                </dl>
              </details>
            )}
          </div>

          <details className="disclosure rr-detail-disclosure">
            <summary>Dates, provenance and raw evidence</summary>
            <dl className="kv">
              <dt>Published</dt>
              <dd>{formatPublished(job.published_at, job.published_at_precision)}</dd>
              <dt>Provider expiry</dt>
              <dd>
                {job.expires_at ? formatDateTime(job.expires_at) : "none recorded"}
                {job.provider_expiry_elapsed === true && (
                  <span className="badge badge-warn"> elapsed — not proof of closure</span>
                )}
              </dd>
              <dt>First discovered (RoleRadar)</dt>
              <dd>{job.first_discovered_at ? formatDateTime(job.first_discovered_at) : "unknown"}</dd>
              <dt>In catalog since</dt>
              <dd>{formatDateTime(job.created_at)}</dd>
              <dt>Geography evidence (raw)</dt>
              <dd className="raw">{job.geography_text ?? "none recorded"}</dd>
              <dt>Eligibility evidence</dt>
              <dd className="raw">
                {job.eligibility_evidence
                  ? `basis: ${String(job.eligibility_evidence.basis ?? "none")} · decision: ${String(job.eligibility_evidence.decision ?? "unknown")}`
                  : "none recorded"}
              </dd>
              {job.resolved_from !== null && (
                <>
                  <dt>Resolved from handle</dt>
                  <dd>#{job.resolved_from}</dd>
                </>
              )}
            </dl>
          </details>

          <details className="disclosure rr-detail-disclosure">
            <summary>Source occurrences — raw retained evidence ({job.occurrences.length})</summary>
            {job.occurrences.map((o) => (
              <OccurrenceCard key={`${o.source.key}:${o.external_id}`} occurrence={o} />
            ))}
          </details>
        </div>
      </div>
    </div>
  );
}
