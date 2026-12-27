/**
 * M07B task 10 — deterministic document drafting and export (pure functions).
 *
 * Everything here is a pure function of the frozen `Draft` contract
 * (`../contracts`). No network, no storage, no randomness, no dates beyond
 * the owner-authored snapshot content.
 *
 * Ground rules (ADR 0010, wave-2 decisions):
 * - Documents are built ONLY from the draft's own evidence snapshot
 *   (owner-authored profile facts captured at a validated profile revision)
 *   plus the owner's per-fact overrides and selected order. The live profile
 *   is never read here, so a submitted document stays reconstructable after
 *   the profile is edited or cleared.
 * - Nothing is invented: no outcomes, skills, seniority or boilerplate
 *   assertions. Proposed lines default to the exact owner-written text
 *   (`cv_line`, falling back to the owner-written `evidence`/`note`).
 * - Employer names, role titles from the catalog, listing/apply URLs and
 *   provider text are NEVER read or emitted by these functions.
 * - Preview and export share one plain-text source: `documentText` returns
 *   the saved `cv_text` / `letter_text` (blank means missing) and
 *   `renderDocumentHtml` renders exactly that text. A missing document is
 *   reported as missing, never regenerated from the snapshot.
 * - Override semantics: `FactOverride.cv_line === null` means "no override —
 *   fall back to the snapshot wording"; a non-null value (including "") is
 *   the owner's deliberate wording for the proposal. The snapshot itself is
 *   never mutated.
 */

import type {
  DocumentExport,
  Draft,
  FactOverride,
  ProfileFactKind,
  ProfileFactSnapshot,
} from "../contracts";
import { MAX_TEXT } from "../contracts";

// --- Small helpers ------------------------------------------------------------

/** Escape every HTML-significant character. Used for ALL exported text. */
export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** Trimmed non-empty string or null. Blank owner input is treated as absent. */
function clean(value: string | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

/** Format a contract date-only value (YYYY-MM-DD) as YYYY-MM when well-formed. */
function monthOf(date: string): string {
  const match = /^(\d{4}-\d{2})/.exec(date);
  return match ? match[1] : date;
}

/**
 * Deterministic date-range label for a fact: "2019-08 – 2023-12",
 * "2024-01 – present", "until 2023-12", or "" when both ends are absent.
 */
export function formatFactDates(
  startDate: string | null,
  endDate: string | null,
): string {
  const start = clean(startDate);
  const end = clean(endDate);
  if (start && end) return `${monthOf(start)} – ${monthOf(end)}`;
  if (start) return `${monthOf(start)} – present`;
  if (end) return `until ${monthOf(end)}`;
  return "";
}

// --- Resolved fact views --------------------------------------------------------

/** One snapshot fact combined with its override and selection state. */
export interface ResolvedFact {
  fact: ProfileFactSnapshot;
  /** The owner's override for this fact, when one exists. */
  override: FactOverride | null;
  /** True when the fact_id appears in the draft's selected_order. */
  selected: boolean;
  /** True when selected AND not excluded by the override (default included). */
  included: boolean;
}

/**
 * Resolve every snapshot fact against the draft's overrides and selection.
 * Result order: selected facts in selected_order order (IDs missing from the
 * snapshot are skipped — their content cannot be reconstructed and is never
 * invented), then unselected facts in snapshot order.
 */
export function resolvedFacts(draft: Draft): ResolvedFact[] {
  const snapshot = draft.snapshot;
  if (!snapshot) return [];
  const byId = new Map(snapshot.facts.map((fact) => [fact.fact_id, fact]));
  const resolved: ResolvedFact[] = [];
  const seen = new Set<string>();
  for (const factId of draft.selected_order) {
    const fact = byId.get(factId);
    if (!fact || seen.has(factId)) continue;
    seen.add(factId);
    const override = draft.overrides[factId] ?? null;
    resolved.push({
      fact,
      override,
      selected: true,
      included: override?.included ?? true,
    });
  }
  for (const fact of snapshot.facts) {
    if (seen.has(fact.fact_id)) continue;
    seen.add(fact.fact_id);
    const override = draft.overrides[fact.fact_id] ?? null;
    resolved.push({ fact, override, selected: false, included: false });
  }
  return resolved;
}

/**
 * The effective proposal line for a fact: the owner's override wording when
 * set (non-null), otherwise the exact owner-written snapshot text —
 * `cv_line`, then `evidence`, then (education) `note`. Never invented.
 */
export function effectiveLine(
  fact: ProfileFactSnapshot,
  override: FactOverride | null | undefined,
): string | null {
  if (override && override.cv_line !== null && override.cv_line !== undefined) {
    return override.cv_line;
  }
  if (fact.cv_line !== null && fact.cv_line !== undefined) return fact.cv_line;
  if (fact.evidence !== null && fact.evidence !== undefined) return fact.evidence;
  if (fact.kind === "education" && fact.note !== null && fact.note !== undefined) {
    return fact.note;
  }
  return null;
}

/** Heading line for an experience/education fact (no dates). */
function factHeading(fact: ProfileFactSnapshot): string {
  if (fact.kind === "experience") {
    return [clean(fact.role), clean(fact.organization)].filter(Boolean).join(", ");
  }
  if (fact.kind === "education") {
    return [clean(fact.credential), clean(fact.institution)].filter(Boolean).join(", ");
  }
  return clean(fact.skill) ?? "";
}

const SECTION_HEADER: Record<ProfileFactKind, string> = {
  experience: "Experience",
  education: "Education",
  skill: "Skills",
};

// --- CV proposal -----------------------------------------------------------------

/**
 * Build the deterministic plain-text CV proposal from the draft's snapshot,
 * overrides and selected order. Included facts render in selected order with
 * a section header whenever the fact kind changes; consecutive skill facts
 * join onto one comma-separated line. Identity lines (name, contact,
 * summary) come from the snapshot's captured profile identity.
 *
 * Returns "" when there is no snapshot or nothing renderable — the caller
 * must treat that as "no proposal", not as an empty document.
 */
export function buildCvText(draft: Draft): string {
  const snapshot = draft.snapshot;
  if (!snapshot) return "";

  interface Renderable {
    kind: ProfileFactKind;
    heading: string;
    line: string | null;
  }

  const renderable: Renderable[] = [];
  for (const resolved of resolvedFacts(draft)) {
    if (!resolved.included) continue;
    const { fact } = resolved;
    if (fact.kind === "skill") {
      const name = clean(fact.skill);
      if (name) renderable.push({ kind: "skill", heading: name, line: null });
      continue;
    }
    const heading = factHeading(fact);
    const dates = formatFactDates(fact.start_date, fact.end_date);
    const headed = dates ? (heading ? `${heading} (${dates})` : `(${dates})`) : heading;
    const line = clean(effectiveLine(fact, resolved.override));
    if (!headed && !line) continue; // nothing owner-authored to render
    renderable.push({ kind: fact.kind, heading: headed, line });
  }

  const lines: string[] = [];
  const name = clean(snapshot.display_name);
  const contact = [clean(snapshot.contact_email), clean(snapshot.contact_phone)]
    .filter(Boolean)
    .join(" · ");
  const summary = clean(snapshot.summary);
  if (name) lines.push(name);
  if (contact) lines.push(contact);
  if (summary) lines.push(summary);

  let lastKind: ProfileFactKind | null = null;
  let skillRun: string[] = [];
  const flushSkills = () => {
    if (skillRun.length > 0) {
      lines.push(skillRun.join(", "));
      skillRun = [];
    }
  };
  for (const item of renderable) {
    if (item.kind !== lastKind) {
      flushSkills();
      if (lines.length > 0 && lines[lines.length - 1] !== "") lines.push("");
      lines.push(SECTION_HEADER[item.kind]);
      lastKind = item.kind;
    }
    if (item.kind === "skill") {
      skillRun.push(item.heading);
      continue;
    }
    flushSkills();
    if (item.heading) lines.push(item.heading);
    if (item.line) lines.push(item.line);
    lines.push("");
  }
  flushSkills();

  // Collapse trailing blank lines; keep interior spacing deterministic.
  while (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
  return lines.join("\n");
}

// --- Letter scaffold ---------------------------------------------------------------

/**
 * Build a deterministic, editable cover-letter scaffold grounded only in the
 * draft's selected, included snapshot material. This is a starting point the
 * owner edits — it is not a claim that any AI or inference ran.
 *
 * - `salutation` is the owner-entered greeting; when absent the generic
 *   "Dear Hiring Team," greeting is used.
 * - Body paragraphs recombine only owner-authored snapshot text (role,
 *   organization, proposal line) and selected skill names.
 * - Catalog role titles, employer labels and URLs are never read, so nothing
 *   provider-derived is auto-saved into the letter.
 */
export function buildLetterScaffold(draft: Draft, salutation?: string | null): string {
  const greeting = clean(salutation) ?? "Dear Hiring Team,";
  const name = draft.snapshot ? clean(draft.snapshot.display_name) : null;
  const included = draft.snapshot ? resolvedFacts(draft).filter((r) => r.included) : [];

  const paragraphs: string[] = [greeting, "", "I am writing to apply for the advertised role."];

  for (const resolved of included) {
    if (resolved.fact.kind !== "experience") continue;
    const who = [clean(resolved.fact.role), clean(resolved.fact.organization)]
      .filter(Boolean)
      .join(" at ");
    const line = clean(effectiveLine(resolved.fact, resolved.override));
    if (who && line) paragraphs.push("", `${who}: ${line}`);
    else if (who) paragraphs.push("", who);
    else if (line) paragraphs.push("", line);
  }

  const skills = included
    .filter((r) => r.fact.kind === "skill")
    .map((r) => clean(r.fact.skill))
    .filter((s): s is string => s !== null);
  if (skills.length > 0) {
    paragraphs.push("", `My skills include ${skills.join(", ")}.`);
  }

  paragraphs.push("", "I would welcome a conversation about the role.", "", "Kind regards,");
  if (name) paragraphs.push(name);
  return paragraphs.join("\n");
}

// --- Shared plain-text source + standalone HTML export ------------------------------

/**
 * The single plain-text source for both preview and export: the saved
 * `cv_text` / `letter_text`. Blank or absent means the document is MISSING —
 * callers must omit the document rather than regenerate it from the snapshot.
 * Returns the exact stored text (untrimmed) when present.
 */
export function documentText(draft: Draft, kind: "cv" | "letter"): string | null {
  const text = kind === "cv" ? draft.cv_text : draft.letter_text;
  if (text === null || text === undefined) return null;
  return text.trim() === "" ? null : text;
}

/** Local download file name for a document kind (no internal IDs). */
export function documentFileName(kind: "cv" | "letter"): string {
  return kind === "cv" ? "cv.html" : "cover-letter.html";
}

const EXPORT_STYLE = `
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 2rem 1.25rem;
  background: #ffffff;
  color: #1c2b26;
  font-family: Georgia, "Times New Roman", serif;
  font-size: 11pt;
  line-height: 1.55;
}
.document { max-width: 46rem; margin: 0 auto; }
.document-text { white-space: pre-wrap; overflow-wrap: break-word; }
.missing { font-style: italic; color: #60726b; }
@page { margin: 2cm; }
@media print {
  body { padding: 0; }
  .document { max-width: none; }
  h1, h2, h3 { page-break-after: avoid; }
  p { page-break-inside: avoid; }
}
`.trim();

/**
 * Render a standalone local HTML document for print-to-PDF, implementing the
 * frozen `DocumentExport` port. The body is exactly `documentText(draft,
 * kind)` — HTML-escaped, multiline preserved via `white-space: pre-wrap`.
 *
 * Privacy boundary for downloads: no scripts, no remote resources (no
 * http(s) references, fonts, images or telemetry), no internal IDs, no
 * evidence metadata, no snapshot content beyond the saved text itself.
 *
 * When the document text is missing the output is a standalone notice page
 * with no fabricated content; callers should prefer `documentText` to detect
 * missingness and omit the download action entirely.
 */
export function renderDocumentHtml(draft: Draft, kind: "cv" | "letter"): string {
  const text = documentText(draft, kind);
  const title = kind === "cv" ? "Curriculum Vitae" : "Cover Letter";
  const body =
    text === null
      ? `<p class="missing">No ${kind === "cv" ? "CV" : "cover letter"} text is saved for this application.</p>`
      : `<div class="document-text">${escapeHtml(text)}</div>`;
  return [
    "<!doctype html>",
    '<html lang="en">',
    "<head>",
    '<meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    `<title>${title}</title>`,
    `<style>${EXPORT_STYLE}</style>`,
    "</head>",
    "<body>",
    '<main class="document">',
    body,
    "</main>",
    "</body>",
    "</html>",
    "",
  ].join("\n");
}

/** Ready-to-inject `DocumentExport` binding (task 12/14 wiring). */
export const documentExport: DocumentExport = { renderDocumentHtml };

/**
 * True when a text exceeds the contract's per-field cap (MAX_TEXT characters,
 * matching the server's Pydantic `max_length` on cv_text/letter_text). The
 * separate 16 KiB UTF-8 request-byte budget is preflighted by the client
 * (task 12), not here.
 */
export function exceedsTextLimit(text: string): boolean {
  return text.length > MAX_TEXT;
}
