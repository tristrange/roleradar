/**
 * M07B task 11 — role fit and employer handoff (public exports).
 *
 * Named exports consumed by the workspace controller (task 12) and the
 * integrator (task 14) through this index, per the frozen contracts in
 * `../contracts.ts`:
 * - `FitReview`      — role fit + review-before-apply surface (FitReviewProps)
 * - `NotesReminder`  — shared private notes / reminder date (NotesReminderProps)
 * - `Handoff`        — employer handoff + return confirmation (HandoffProps)
 * - `suggestFactIds` — pure deterministic evidence suggestions
 *                      (EvidenceSuggestions)
 *
 * The link helpers and `phraseMatchesTitle` are exported for tests and for
 * the controller's own preflight checks; they are pure and side-effect free.
 */

export { FitReview } from "./FitReview";
export { NotesReminder } from "./NotesReminder";
export { Handoff } from "./Handoff";
export { suggestFactIds, phraseMatchesTitle } from "./suggestions";
export { permittedApplyUrl, safeListingUrl, urlHost } from "./links";

import "./fit.css";
