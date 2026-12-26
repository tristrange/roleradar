/**
 * M07B task 14 — human-facing labels for server read-projection tokens.
 *
 * The read projections carry frozen machine tokens (identity states like
 * "unlinked", availability like "no_eligible_link", eligibility like
 * "unknown"). These must NEVER render raw in the UI — the integration review
 * flagged exposed values such as `no_eligible_link` and `unknown`. Every token
 * is mapped to a plain-language label here; unknown future tokens fall back to
 * a humanized form, never the raw snake_case value.
 *
 * Pure functions, no side effects.
 */

import type { ApplicationStatus, TargetIdentityState } from "../contracts";

/** General fallback: snake_case / kebab token -> "Sentence case" words. */
export function humanizeToken(value: string | null | undefined): string {
  if (!value) return "Not stated";
  const spaced = value.replace(/[_-]+/g, " ").trim();
  if (spaced.length === 0) return "Not stated";
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

const IDENTITY_STATE_TEXT: Record<TargetIdentityState, string> = {
  resolved: "Current",
  unlinked: "No longer linked to a catalog entry",
  stale: "Changed since it was saved",
  ambiguous: "Matches several records",
  unavailable: "Currently unavailable",
  missing: "No longer present",
  conflict: "Conflicting records",
};

/** Human label for a target-identity state; never the raw token. */
export function identityStateText(state: TargetIdentityState): string {
  return IDENTITY_STATE_TEXT[state] ?? humanizeToken(state);
}

const AVAILABILITY_TEXT: Record<string, string> = {
  active: "Open",
  verified_active: "Open (verified)",
  observed: "Seen recently",
  no_eligible_link: "No usable application link",
  closed: "Closed",
  expired: "Expired",
  unknown: "Availability unverified",
};

/** Human label for an availability state; never the raw token. */
export function availabilityText(value: string | null): string {
  if (!value) return "Availability unverified";
  return AVAILABILITY_TEXT[value] ?? humanizeToken(value);
}

const STATUS_TEXT: Record<ApplicationStatus, string> = {
  preparing: "preparing",
  applied: "applied",
  interview: "interview",
  offer: "offer",
  rejected: "rejected",
  withdrawn: "withdrawn",
};

/** Human label for an application status (lowercase, for inline sentences). */
export function statusText(status: ApplicationStatus): string {
  return STATUS_TEXT[status] ?? humanizeToken(status);
}
