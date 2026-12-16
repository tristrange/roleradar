import { Fragment, useEffect, useRef } from "react";
import type { RefObject } from "react";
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
import { ReviewActions } from "./ReviewActions";
import { SourceCredit } from "./SourceCredit";
import { ErrorBox, Loading } from "./Status";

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
    <div className="detail-actions">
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
 * M05B scoped detail surface: a focus-managed modal dialog (right-side on
 * wide screens, full-height on phones). Focus moves into the dialog on open,
 * stays contained while open (Tab cycles), Escape and the Close button close
 * it, and focus is restored to the element that opened it — or to the results
 * heading for a direct detail link. The background app is inert while open.
 *
 * Content order: headline, then the supported original-listing / apply
 * actions, then "Why this appears" / "Why ranked here" evidence, with dates,
 * raw source claims and provenance behind explicit disclosures.
 */
export function JobDetail({
  jobId,
  state,
  onClose,
  onInspect,
  fallbackFocus,
  reviewFx,
}: {
  jobId: number;
  state: { data: Job | null; error: string | null; loading: boolean; reload: () => void };
  onClose: () => void;
  // M05A: shown when a list-presentation detail answers 409
  // (not in the current discovery feed) — opens the retained inspection.
  onInspect?: () => void;
  // Results heading: focus fallback when the detail was opened from a direct
  // link (no originating row button exists).
  fallbackFocus?: RefObject<HTMLElement | null>;
  // M07A: personal review actions + Undo, kept inside the dialog's focus trap
  // while it is open.
  reviewFx?: ReviewFx;
}) {
  const { data: job, error, loading, reload } = state;
  const dialogRef = useRef<HTMLDivElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  // Set when a review action is initiated: the post-mutation refetch may
  // temporarily unmount the detail body and drop focus to <body>, so focus is
  // restored to a surviving dialog control (the review toggle) afterwards.
  const reviewActedRef = useRef(false);
  const notInFeed = error !== null && error.includes("not in the current discovery feed");

  // Restore focus inside the dialog across a review-action reconciliation.
  // Wait for the refetched job to be present again: during the loading gap the
  // review toggle is unmounted and focus would fall back to the dialog shell.
  useEffect(() => {
    if (!reviewActedRef.current || !job) return;
    reviewActedRef.current = false;
    const dialog = dialogRef.current;
    if (!dialog || dialog.contains(document.activeElement)) return;
    const target = dialog.querySelector<HTMLElement>(".review-toggle") ?? dialog;
    target.focus();
  }, [job]);

  // Focus management: take focus on open; restore it on close/unmount.
  useEffect(() => {
    openerRef.current = document.activeElement as HTMLElement | null;
    dialogRef.current?.focus();
    return () => {
      const opener = openerRef.current;
      // Restore focus to the element that opened the dialog; a direct detail
      // link (opened from <body>) falls back to the results heading.
      if (opener && opener !== document.body && document.contains(opener)) opener.focus();
      else fallbackFocus?.current?.focus();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key !== "Tab") return;
    // Contain focus within the dialog. Only CURRENTLY tabbable elements count:
    // contents of a closed <details> disclosure are not tabbable and must not
    // be focused.
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusable = Array.from(
      dialog.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]), summary, [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((el) => {
      // A closed <details> hides its contents but NOT its own summary — the
      // summary stays visible and tabbable and must remain in the cycle.
      const disclosure = el.closest("details");
      return disclosure === null || disclosure.open || el.tagName === "SUMMARY";
    });
    if (focusable.length === 0) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const active = document.activeElement;
    if (active === dialog || !dialog.contains(active)) {
      // Traversal starting from the dialog container itself.
      e.preventDefault();
      (e.shiftKey ? last : first).focus();
    } else if (e.shiftKey && active === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && active === last) {
      e.preventDefault();
      first.focus();
    }
  };

  return (
    <div className="overlay">
      <div
        className="detail"
        role="dialog"
        aria-modal="true"
        aria-labelledby="detail-heading"
        ref={dialogRef}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        <header className="detail-header">
          <div>
            <h2 id="detail-heading">
              {job?.title ?? (job?.state === "content_free" ? "Content unavailable" : `Vacancy #${jobId}`)}
            </h2>
            {job?.state === "content_free" && (
              <div className="detail-sub">
                This handle's source content was removed; it resolves as an explicit unavailable result.
              </div>
            )}
            {job && (
              <div className="detail-sub">
                {job.employer_label ?? "Unknown employer"} · {workModeLabel(job.work_mode)} ·{" "}
                {job.location_text ?? "workplace unresolved"} ·{" "}
                {/* M09: the linked source credit is visible on the detail
                    screen itself (not only inside the occurrences
                    disclosure), per provider link-back terms. */}
                <SourceCredit occurrences={job.occurrences} />
              </div>
            )}
          </div>
          <button type="button" className="detail-close" onClick={onClose} aria-label="Close detail">
            ✕
          </button>
        </header>
        {reviewFx?.error && (
          <p className="filter-note" role="alert">
            {reviewFx.error}{" "}
            <button type="button" className="tab" onClick={reviewFx.clearError}>
              Dismiss
            </button>
          </p>
        )}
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
            <ActionLinks job={job} />
            {reviewFx && job.action_basis && (
              <section className="detail-review" aria-labelledby="detail-review-h">
                <h3 id="detail-review-h">Review</h3>
                <div className="detail-review-row">
                  <span className={`badge ${job.personal_state === "saved" ? "badge-ok" : job.personal_state === "conflict" ? "badge-warn" : job.personal_state === "dismissed" ? "badge-unknown" : "badge-unknown"}`}>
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
                      reviewActedRef.current = true;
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
                {reviewFx.undo && (
                  <div className="undo-bar undo-bar-modal">
                    <span>{reviewFx.undo.label}.</span>
                    <button
                      type="button"
                      className="tab undo-btn"
                      onClick={() => {
                        // Same reconciliation focus handling as a review
                        // action: the refetch unmounts this button and may
                        // drop focus outside the dialog.
                        reviewActedRef.current = true;
                        void reviewFx.undoNow();
                      }}
                      disabled={reviewFx.pending}
                      aria-label={`Undo ${reviewFx.undo.label}`}
                    >
                      Undo
                    </button>
                  </div>
                )}
              </section>
            )}
            <section aria-labelledby="detail-why">
              <h3 id="detail-why">
                {job.relevance ? "Why ranked here" : "Why this appears"}
              </h3>
              <dl className="kv">
                <dt>Workplace (shared verdict)</dt>
                <dd title={job.workplace?.evidence ?? ""}>
                  {workplaceLabel(job.workplace)}
                  {job.workplace?.field && job.workplace?.source_key
                    ? ` — via ${job.workplace.field}, source ${job.workplace.source_key}`
                    : ""}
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
                    <dt>Relevance · reasons</dt>
                    <dd>{job.relevance.reasons.join(" · ") || "none"}</dd>
                  </>
                )}
              </dl>
            </section>
            <details className="disclosure">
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
                <dd>
                  {job.first_discovered_at ? formatDateTime(job.first_discovered_at) : "unknown"}
                </dd>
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
            <details className="disclosure">
              <summary>Source occurrences — raw retained evidence ({job.occurrences.length})</summary>
              {job.occurrences.map((o) => (
                <OccurrenceCard key={`${o.source.key}:${o.external_id}`} occurrence={o} />
              ))}
            </details>
          </div>
        )}
      </div>
    </div>
  );
}
