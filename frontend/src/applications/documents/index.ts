/**
 * M07B task 10 — CV, letter and document export feature exports.
 *
 * Named exports through this index (per the wave-2 wiring contract):
 * - Components: CvEditor, LetterEditor, DocumentsPreview (slot props from
 *   ../contracts; bound by the task-12 workspace controller, injected by 14).
 * - DocumentExport: `renderDocumentHtml` (named function matching the frozen
 *   signature) plus a ready-made `documentExport` binding for injection.
 * - Pure drafting helpers shared with tests and (potentially) other steps.
 */

export { CvEditor } from "./CvEditor";
export { LetterEditor } from "./LetterEditor";
export { DocumentsPreview } from "./DocumentsPreview";
export {
  buildCvText,
  buildLetterScaffold,
  documentExport,
  documentFileName,
  documentText,
  effectiveLine,
  escapeHtml,
  exceedsTextLimit,
  formatFactDates,
  renderDocumentHtml,
  resolvedFacts,
} from "./drafting";
export type { ResolvedFact } from "./drafting";

import "./documents.css";
