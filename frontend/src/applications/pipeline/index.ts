/**
 * Task 08 — applications board and submitted-application tracker (M07B,
 * ADR 0010). Named exports through the feature index, per the wave contract.
 *
 * Wiring notes for task 14 (integration):
 * - ApplicationBoard implements ApplicationBoardProps exactly. The controller
 *   (task 12) owns fetching: pass listApplications() items/counts/total,
 *   loading and error state, the active statusFilter, and callbacks that
 *   re-query with ApplicationListQuery { status, limit, offset }. Paging is
 *   offset-based and parent-driven: hasMore = offset + items.length < total;
 *   onLoadMore advances the offset. onOpen(id) navigates to
 *   { kind: "application"; id }; onDelete(id) runs the confirmed deletion
 *   (DeleteApplicationRequest { revision, confirm: true }) — the board already
 *   asked through its consequence dialog.
 * - ApplicationTracker implements ApplicationTrackerProps exactly. Pass the
 *   getApplication() detail. onTransition(to, confirmSubmit) maps to
 *   transitionStatus: confirmSubmit=true only ever arrives for the confirmed
 *   first submission (preparing → applied), where the controller must supply
 *   the fresh basis and any missing-document acknowledgments; corrections
 *   among submitted statuses arrive with confirmSubmit=false and use the
 *   application revision with a null basis. onEditNotes/onEditReminder map to
 *   updateApplication (omitted fields preserve data); unsent edits survive
 *   stale_revision inside the tracker, so on stale_revision re-fetch the
 *   detail and let the owner retry. onViewDocument(kind) opens the read-only
 *   submitted document (task 10 DocumentsPreview over the frozen draft).
 *   onDelete runs the confirmed deletion.
 * - Both components render their own headings (board h1, tracker h2 with h3
 *   panels); keep a single page h1 in the host shell.
 * - Styles are scoped to .rr-pipeline-* and consume the shared --rr-* tokens
 *   with fallbacks; light, dark and system appearances are handled inside
 *   pipeline.css. No global rules are added.
 */

export { ApplicationBoard } from "./ApplicationBoard";
export { ApplicationTracker } from "./ApplicationTracker";
export type { ApplicationBoardProps, ApplicationTrackerProps } from "../contracts";

import "./pipeline.css";
