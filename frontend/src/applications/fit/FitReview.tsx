import { useMemo } from "react";
import { formatDateTime } from "../../format";
import type {
  ApplicationDetail,
  CareerProfile,
  DraftChangeEvent,
  FitReviewProps,
  ProfileFactKind,
  RoleContext,
} from "../contracts";
import { permittedApplyUrl, safeListingUrl } from "./links";
import { suggestFactIds } from "./suggestions";

/**
 * M07B task 11 — role fit and review-before-apply surface.
 *
 * Renders ONLY what the read projections actually serve: the RoleContext
 * (title, employer label, work mode, Denmark eligibility, availability and
 * per-occurrence attribution with separate listing vs apply links) and the
 * owner's career-profile facts. There is no job description, no requirements
 * list and no inferred content — unknowns are shown as unknowns.
 *
 * Evidence is grouped by fact (experience / education / skill) with explicit
 * owner selection via `selected_order` change events. `suggestFactIds`
 * proposes facts whose explicit phrases appear in the role title; suggestions
 * are labeled as suggestions, never a score, and are only applied when the
 * owner asks. When evidence is sparse the surface says so and supports manual
 * selection and manual document tailoring.
 *
 * The deliberate "Capture evidence" action emits `capture_evidence` with the
 * current profile revision and the selected fact IDs; the workspace
 * controller persists it through the shared draft contract. Private notes are
 * never rendered here (they belong to the NotesReminder slot) and provider
 * inputs stay in memory only.
 *
 * `onConfirmApply` is the owner-confirmed transition to the review & apply
 * step. It records nothing by itself.
 */

function humanize(value: string | null, fallback: string): string {
  if (!value || value.trim().length === 0) return fallback;
  return value.replace(/[_-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function eligibilityLabel(value: string | null): { text: string; uncertain: boolean } {
  switch (value) {
    case "eligible":
      return { text: "Denmark-eligible", uncertain: false };
    case "ineligible":
      return { text: "Not Denmark-eligible", uncertain: false };
    default:
      return { text: "Denmark eligibility unverified", uncertain: true };
  }
}

function factDateRange(start: string | null, end: string | null): string | null {
  if (!start && !end) return null;
  const from = start ?? "?";
  const to = end ?? "present";
  return `${from} – ${to}`;
}

interface FactRow {
  factId: string;
  kind: ProfileFactKind;
  heading: string;
  detail: string | null;
  skills: string[];
}

function profileFactRows(profile: CareerProfile): FactRow[] {
  const rows: FactRow[] = [];
  for (const fact of profile.experience) {
    rows.push({
      factId: fact.fact_id,
      kind: "experience",
      heading: fact.role,
      detail: [fact.organization, factDateRange(fact.start_date, fact.end_date)]
        .filter((part): part is string => Boolean(part))
        .join(" · ") || null,
      skills: fact.skills,
    });
  }
  for (const fact of profile.education) {
    rows.push({
      factId: fact.fact_id,
      kind: "education",
      heading: fact.credential ?? fact.institution,
      detail: [fact.credential ? fact.institution : null, factDateRange(fact.start_date, fact.end_date)]
        .filter((part): part is string => Boolean(part))
        .join(" · ") || null,
      skills: [],
    });
  }
  for (const fact of profile.skills) {
    rows.push({ factId: fact.fact_id, kind: "skill", heading: fact.name, detail: null, skills: [] });
  }
  return rows;
}

const GROUP_LABELS: Record<ProfileFactKind, string> = {
  experience: "Experience",
  education: "Education",
  skill: "Skills",
};

function RolePanel({
  application,
  roleContext,
  onRefreshEvidence,
  readOnly,
}: {
  application: ApplicationDetail;
  roleContext: RoleContext | null;
  onRefreshEvidence: () => void;
  readOnly: boolean;
}) {
  if (!roleContext) {
    const unlinked = application.identity.state === "unlinked";
    return (
      <section className="rr-fit-panel" aria-labelledby="rr-fit-role-heading">
        <h2 id="rr-fit-role-heading" className="rr-fit-heading">
          The role
        </h2>
        <p className="rr-fit-notice" role="status">
          {unlinked
            ? "This record is no longer linked to a catalog entry, so role evidence is unavailable. Your private notes, documents and status history are kept."
            : `Role evidence is currently unavailable (identity state: ${application.identity.state}). ${
                application.identity.reason || "Refresh to re-check the target."
              }`}
        </p>
        <button
          type="button"
          className="rr-fit-button"
          onClick={onRefreshEvidence}
          disabled={readOnly}
        >
          Refresh role evidence
        </button>
      </section>
    );
  }

  const eligibility = eligibilityLabel(roleContext.denmark_eligibility);
  const availabilityKnown = Boolean(roleContext.availability_state);
  const availabilityActive = roleContext.availability_state === "active";

  return (
    <section className="rr-fit-panel" aria-labelledby="rr-fit-role-heading">
      <h2 id="rr-fit-role-heading" className="rr-fit-heading">
        The role
      </h2>
      <p className="rr-fit-role-title">{roleContext.title ?? "Title not available"}</p>
      <p className="rr-fit-role-employer">{roleContext.employer_label ?? "Employer not shown"}</p>
      <ul className="rr-fit-factlist">
        <li>Work mode: {humanize(roleContext.work_mode, "Not stated")}</li>
        <li className={eligibility.uncertain ? "rr-fit-uncertain" : undefined}>
          {eligibility.text}
        </li>
        <li className={!availabilityActive ? "rr-fit-uncertain" : undefined}>
          Availability: {humanize(roleContext.availability_state, "Unknown")}
          {roleContext.availability_reason ? ` — ${roleContext.availability_reason}` : ""}
        </li>
      </ul>
      {availabilityKnown && !availabilityActive && (
        <p className="rr-fit-warn">
          This listing is not currently marked active. Verify it is still open on the
          employer site before applying.
        </p>
      )}
      <h3 className="rr-fit-subheading">Sources</h3>
      {roleContext.occurrences.length === 0 ? (
        <p className="rr-fit-hint">No source occurrences are currently visible.</p>
      ) : (
        <ul className="rr-fit-occurrences">
          {roleContext.occurrences.map((occurrence, index) => {
            const listing = safeListingUrl(occurrence.listing_url);
            const apply = permittedApplyUrl(occurrence.apply_url);
            return (
              <li key={`${occurrence.source_key}-${index}`} className="rr-fit-occurrence">
                <span className="rr-fit-occurrence-source">{occurrence.source_name}</span>
                <span className="rr-fit-hint">
                  observed {formatDateTime(occurrence.observed_at)}
                </span>
                {listing ? (
                  <a href={listing} target="_blank" rel="noreferrer noopener">
                    Original listing
                  </a>
                ) : (
                  <span className="rr-fit-hint">No listing link</span>
                )}
                <span className="rr-fit-hint">
                  {apply
                    ? "Application link handled at the review & apply step"
                    : occurrence.apply_url
                      ? "Application link present but not usable"
                      : "No application link"}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      <p className="rr-fit-hint">
        Original listing links open the job posting. Application links are kept
        separate and are only used at the review &amp; apply step.
      </p>
      <button
        type="button"
        className="rr-fit-button"
        onClick={onRefreshEvidence}
        disabled={readOnly}
      >
        Refresh role evidence
      </button>
    </section>
  );
}

export function FitReview({
  application,
  roleContext,
  profile,
  onChange,
  onRefreshEvidence,
  onConfirmApply,
  error,
}: FitReviewProps) {
  const readOnly = application.status !== "preparing" || (application.draft?.frozen ?? false);
  const draft = application.draft;
  const selectedOrder = useMemo(() => draft?.selected_order ?? [], [draft]);
  const suggestions = useMemo(
    () => suggestFactIds(profile, roleContext),
    [profile, roleContext],
  );
  const rows = useMemo(() => profileFactRows(profile), [profile]);
  const profileFactIds = useMemo(() => new Set(rows.map((row) => row.factId)), [rows]);
  const unknownSelected = selectedOrder.filter((id) => !profileFactIds.has(id));
  const snapshot = draft?.snapshot ?? null;
  const profileEmpty =
    profile.experience.length === 0 &&
    profile.education.length === 0 &&
    profile.skills.length === 0;

  const emit = (event: DraftChangeEvent): void => onChange(event);

  const toggleFact = (factId: string): void => {
    if (readOnly) return;
    const next = selectedOrder.includes(factId)
      ? selectedOrder.filter((id) => id !== factId)
      : [...selectedOrder, factId];
    emit({ kind: "selected_order", value: next });
  };

  const addSuggested = (): void => {
    if (readOnly) return;
    const next = [...selectedOrder];
    for (const id of suggestions) {
      if (!next.includes(id)) next.push(id);
    }
    emit({ kind: "selected_order", value: next });
  };

  const captureEvidence = (): void => {
    if (readOnly) return;
    emit({
      kind: "capture_evidence",
      profile_revision: profile.revision,
      fact_ids: selectedOrder,
    });
  };

  const groups: ProfileFactKind[] = ["experience", "education", "skill"];

  return (
    <section className="rr-fit" aria-label="Role fit">
      {error && (
        <div className="rr-fit-error" role="alert">
          {error.message}
        </div>
      )}
      {readOnly && (
        <p className="rr-fit-notice" role="status">
          This application has been submitted. The fit evidence is read-only; status
          corrections happen in the application tracker.
        </p>
      )}
      <div className="rr-fit-grid">
        <RolePanel
          application={application}
          roleContext={roleContext}
          onRefreshEvidence={onRefreshEvidence}
          readOnly={readOnly}
        />
        <section className="rr-fit-panel" aria-labelledby="rr-fit-evidence-heading">
          <h2 id="rr-fit-evidence-heading" className="rr-fit-heading">
            What you bring
          </h2>
          <p className="rr-fit-hint">
            From your career profile (revision {profile.revision}). Select the facts this
            application should draw on. Suggestions come only from exact phrases in the
            role title — they are not a score.
          </p>
          {profileEmpty ? (
            <p className="rr-fit-notice" role="status">
              Your career profile is empty. Add facts in the career profile, or continue
              and tailor the documents manually — an empty profile never blocks the
              workflow.
            </p>
          ) : (
            <>
              {suggestions.length > 0 && (
                <div className="rr-fit-suggest">
                  <p className="rr-fit-hint">
                    {suggestions.length} suggested fact{suggestions.length === 1 ? "" : "s"}{" "}
                    — exact phrase matches from the role title, not a score.
                  </p>
                  <button
                    type="button"
                    className="rr-fit-button"
                    onClick={addSuggested}
                    disabled={readOnly || suggestions.every((id) => selectedOrder.includes(id))}
                  >
                    Add suggested facts
                  </button>
                </div>
              )}
              {suggestions.length === 0 && (
                <p className="rr-fit-hint">
                  No profile phrase exactly matches the visible role evidence. Select facts
                  manually, or continue and tailor the documents by hand.
                </p>
              )}
              {unknownSelected.length > 0 && (
                <p className="rr-fit-warn" role="status">
                  {unknownSelected.length} selected fact{unknownSelected.length === 1 ? "" : "s"}{" "}
                  no longer exist in the current profile. Review the selection before
                  capturing evidence.
                </p>
              )}
              {groups.map((kind) => {
                const groupRows = rows.filter((row) => row.kind === kind);
                if (groupRows.length === 0) return null;
                return (
                  <fieldset key={kind} className="rr-fit-group" disabled={readOnly}>
                    <legend className="rr-fit-subheading">{GROUP_LABELS[kind]}</legend>
                    <ul className="rr-fit-facts">
                      {groupRows.map((row) => {
                        const checked = selectedOrder.includes(row.factId);
                        const suggested = suggestions.includes(row.factId);
                        return (
                          <li key={row.factId} className="rr-fit-fact">
                            <label className="rr-fit-fact-label">
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => toggleFact(row.factId)}
                              />
                              <span className="rr-fit-fact-body">
                                <span className="rr-fit-fact-heading">
                                  {row.heading}
                                  {suggested && (
                                    <span className="rr-fit-badge">Suggested</span>
                                  )}
                                </span>
                                {row.detail && (
                                  <span className="rr-fit-hint">{row.detail}</span>
                                )}
                                {row.skills.length > 0 && (
                                  <span className="rr-fit-hint">
                                    Skills: {row.skills.join(", ")}
                                  </span>
                                )}
                              </span>
                            </label>
                          </li>
                        );
                      })}
                    </ul>
                  </fieldset>
                );
              })}
            </>
          )}
          <div className="rr-fit-capture">
            {snapshot ? (
              <p className="rr-fit-hint">
                Evidence captured from profile revision {snapshot.profile_revision} at{" "}
                {formatDateTime(snapshot.captured_at)} · {snapshot.facts.length} fact
                {snapshot.facts.length === 1 ? "" : "s"}
                {snapshot.profile_revision !== profile.revision && (
                  <span className="rr-fit-warn">
                    {" "}
                    Your profile has changed since (now revision {profile.revision}). Capture
                    again to refresh the evidence.
                  </span>
                )}
              </p>
            ) : (
              <p className="rr-fit-hint">No evidence snapshot captured yet.</p>
            )}
            <button
              type="button"
              className="rr-fit-button"
              onClick={captureEvidence}
              disabled={readOnly}
            >
              Capture evidence ({selectedOrder.length} selected, profile r{profile.revision})
            </button>
          </div>
        </section>
      </div>
      <div className="rr-fit-actions">
        <p className="rr-fit-hint">
          {selectedOrder.length === 0
            ? "No facts selected — you can still continue and tailor the documents manually."
            : `${selectedOrder.length} fact${selectedOrder.length === 1 ? "" : "s"} selected for this application.`}
        </p>
        {!readOnly && (
          <button type="button" className="rr-fit-primary" onClick={onConfirmApply}>
            Review &amp; apply
          </button>
        )}
      </div>
    </section>
  );
}
