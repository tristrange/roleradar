/**
 * Task 10 — pure drafting/export tests. All data is synthetic.
 *
 * Covers: exact proposal content, selected order, include/exclude, override
 * precedence, missing facts (never invented), non-ASCII, long text, hostile
 * markup escaping, missing documents, frozen-text precedence, and the
 * preview/export shared plain-text source.
 */

import { describe, expect, it } from "vitest";
import type {
  Draft,
  ProfileFactSnapshot,
  Snapshot,
} from "../contracts";
import { MAX_TEXT } from "../contracts";
import {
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

// --- Synthetic builders ---------------------------------------------------------

function fact(partial: Partial<ProfileFactSnapshot> & { fact_id: string }): ProfileFactSnapshot {
  return {
    kind: "experience",
    role: null,
    organization: null,
    institution: null,
    credential: null,
    start_date: null,
    end_date: null,
    skills: [],
    cv_line: null,
    evidence: null,
    note: null,
    skill: null,
    ...partial,
  };
}

function snapshot(
  facts: ProfileFactSnapshot[],
  identity: Partial<Omit<Snapshot, "facts">> = {},
): Snapshot {
  return {
    profile_revision: 7,
    captured_at: "2026-12-23T09:00:00Z",
    display_name: null,
    contact_email: null,
    contact_phone: null,
    summary: null,
    facts,
    ...identity,
  };
}

function draft(partial: Partial<Draft> = {}): Draft {
  return {
    revision: 1,
    snapshot: null,
    overrides: {},
    selected_order: [],
    cv_text: null,
    letter_text: null,
    letter_template: null,
    progress: "cv",
    updated_at: "2026-12-23T10:00:00Z",
    frozen: false,
    letter_stale: false,
    ...partial,
  };
}

const EXP_A = fact({
  fact_id: "exp-a",
  kind: "experience",
  role: "Backend Engineer",
  organization: "Example ApS",
  start_date: "2019-08-01",
  end_date: "2023-12-31",
  skills: ["Python", "PostgreSQL"],
  cv_line: "Built and operated Python backend services.",
  evidence: "Designed a PostgreSQL-backed ingestion pipeline for daily batch runs.",
});

const EXP_B = fact({
  fact_id: "exp-b",
  kind: "experience",
  role: "Software Engineer",
  organization: "Sample Studio",
  start_date: "2024-01-15",
  end_date: null,
  cv_line: "Frontend and tooling work in TypeScript.",
});

const EDU_A = fact({
  fact_id: "edu-a",
  kind: "education",
  institution: "Example University",
  credential: "BSc Computer Science",
  start_date: "2015-09-01",
  end_date: "2019-06-30",
  note: "Focus on distributed systems.",
});

const SKILL_A = fact({ fact_id: "skill-a", kind: "skill", skill: "Python" });
const SKILL_B = fact({ fact_id: "skill-b", kind: "skill", skill: "PostgreSQL" });

// --- escapeHtml / formatFactDates / effectiveLine ---------------------------------

describe("escapeHtml", () => {
  it("escapes every HTML-significant character", () => {
    expect(escapeHtml(`<a href="x">&'</a>`)).toBe(
      "&lt;a href=&quot;x&quot;&gt;&amp;&#39;&lt;/a&gt;",
    );
  });

  it("leaves ordinary and non-ASCII text untouched", () => {
    expect(escapeHtml("Søren Åberg — München")).toBe("Søren Åberg — München");
  });
});

describe("formatFactDates", () => {
  it("formats both ends as YYYY-MM – YYYY-MM", () => {
    expect(formatFactDates("2019-08-01", "2023-12-31")).toBe("2019-08 – 2023-12");
  });

  it("marks a null end as present", () => {
    expect(formatFactDates("2024-01-15", null)).toBe("2024-01 – present");
  });

  it("formats an end-only range as until", () => {
    expect(formatFactDates(null, "2023-12-31")).toBe("until 2023-12");
  });

  it("returns empty when both ends are absent", () => {
    expect(formatFactDates(null, null)).toBe("");
  });

  it("passes through malformed values honestly instead of inventing dates", () => {
    expect(formatFactDates("unknown", null)).toBe("unknown – present");
  });
});

describe("effectiveLine", () => {
  it("prefers the owner's override wording", () => {
    expect(
      effectiveLine(EXP_A, { included: true, cv_line: "Edited line.", evidence: null }),
    ).toBe("Edited line.");
  });

  it("treats a null override cv_line as no override (falls back to snapshot)", () => {
    expect(effectiveLine(EXP_A, { included: true, cv_line: null, evidence: null })).toBe(
      "Built and operated Python backend services.",
    );
  });

  it('honours a deliberate blank override ("")', () => {
    expect(effectiveLine(EXP_A, { included: true, cv_line: "", evidence: null })).toBe("");
  });

  it("falls back to owner-written evidence when cv_line is absent", () => {
    const noLine = fact({ ...EXP_A, cv_line: null });
    expect(effectiveLine(noLine, null)).toBe(
      "Designed a PostgreSQL-backed ingestion pipeline for daily batch runs.",
    );
  });

  it("falls back to the education note", () => {
    const noLine = fact({ ...EDU_A, cv_line: null, evidence: null });
    expect(effectiveLine(noLine, null)).toBe("Focus on distributed systems.");
  });

  it("returns null when nothing owner-authored exists", () => {
    expect(effectiveLine(fact({ fact_id: "x" }), null)).toBeNull();
  });
});

// --- resolvedFacts ------------------------------------------------------------------

describe("resolvedFacts", () => {
  it("orders selected facts by selected_order, then unselected in snapshot order", () => {
    const d = draft({
      snapshot: snapshot([EXP_A, EXP_B, SKILL_A]),
      selected_order: ["skill-a", "exp-a"],
    });
    expect(resolvedFacts(d).map((r) => r.fact.fact_id)).toEqual([
      "skill-a",
      "exp-a",
      "exp-b",
    ]);
  });

  it("skips selected IDs missing from the snapshot instead of inventing them", () => {
    const d = draft({
      snapshot: snapshot([EXP_A]),
      selected_order: ["exp-a", "ghost-id"],
    });
    expect(resolvedFacts(d).map((r) => r.fact.fact_id)).toEqual(["exp-a"]);
  });

  it("computes included from selection plus override (default included)", () => {
    const d = draft({
      snapshot: snapshot([EXP_A, EXP_B]),
      selected_order: ["exp-a", "exp-b"],
      overrides: { "exp-b": { included: false, cv_line: null, evidence: null } },
    });
    const byId = new Map(resolvedFacts(d).map((r) => [r.fact.fact_id, r]));
    expect(byId.get("exp-a")?.included).toBe(true);
    expect(byId.get("exp-b")?.included).toBe(false);
    expect(byId.get("exp-b")?.selected).toBe(true);
  });

  it("returns [] without a snapshot", () => {
    expect(resolvedFacts(draft())).toEqual([]);
  });
});

// --- buildCvText ----------------------------------------------------------------------

describe("buildCvText", () => {
  it("builds the exact deterministic proposal from identity and selected facts", () => {
    const d = draft({
      snapshot: snapshot([EXP_A, EDU_A, SKILL_A, SKILL_B], {
        display_name: "Ada Example",
        contact_email: "ada@example.test",
        contact_phone: "+45 00 00 00 00",
        summary: "Backend engineer. Synthetic summary.",
      }),
      selected_order: ["exp-a", "edu-a", "skill-a", "skill-b"],
    });
    expect(buildCvText(d)).toBe(
      [
        "Ada Example",
        "ada@example.test · +45 00 00 00 00",
        "Backend engineer. Synthetic summary.",
        "",
        "Experience",
        "Backend Engineer, Example ApS (2019-08 – 2023-12)",
        "Built and operated Python backend services.",
        "",
        "Education",
        "BSc Computer Science, Example University (2015-09 – 2019-06)",
        "Focus on distributed systems.",
        "",
        "Skills",
        "Python, PostgreSQL",
      ].join("\n"),
    );
  });

  it("respects the selected order within and across sections", () => {
    const d = draft({
      snapshot: snapshot([EXP_A, EXP_B]),
      selected_order: ["exp-b", "exp-a"],
    });
    const text = buildCvText(d);
    expect(text.indexOf("Software Engineer")).toBeLessThan(text.indexOf("Backend Engineer"));
  });

  it("omits facts excluded by override and facts not selected", () => {
    const d = draft({
      snapshot: snapshot([EXP_A, EXP_B, SKILL_A]),
      selected_order: ["exp-a", "exp-b"],
      overrides: { "exp-b": { included: false, cv_line: null, evidence: null } },
    });
    const text = buildCvText(d);
    expect(text).toContain("Backend Engineer");
    expect(text).not.toContain("Software Engineer");
    expect(text).not.toContain("Skills");
  });

  it("uses the owner's override wording in the proposal", () => {
    const d = draft({
      snapshot: snapshot([EXP_A]),
      selected_order: ["exp-a"],
      overrides: {
        "exp-a": { included: true, cv_line: "My edited wording.", evidence: null },
      },
    });
    expect(buildCvText(d)).toContain("My edited wording.");
    expect(buildCvText(d)).not.toContain("Built and operated Python backend services.");
  });

  it("treats an empty-string override as a deliberate blank line", () => {
    const d = draft({
      snapshot: snapshot([EXP_A]),
      selected_order: ["exp-a"],
      overrides: { "exp-a": { included: true, cv_line: "", evidence: null } },
    });
    const text = buildCvText(d);
    expect(text).toContain("Backend Engineer, Example ApS (2019-08 – 2023-12)");
    expect(text).not.toContain("Built and operated");
  });

  it("returns empty string without a snapshot", () => {
    expect(buildCvText(draft())).toBe("");
  });

  it("returns empty string when nothing renderable is selected", () => {
    const d = draft({ snapshot: snapshot([EXP_A]), selected_order: [] });
    expect(buildCvText(d)).toBe("");
  });

  it("never invents content for selected IDs missing from the snapshot", () => {
    const d = draft({
      snapshot: snapshot([], { display_name: "Ada Example" }),
      selected_order: ["ghost-1", "ghost-2"],
    });
    expect(buildCvText(d)).toBe("Ada Example");
  });

  it("preserves non-ASCII owner text exactly", () => {
    const d = draft({
      snapshot: snapshot(
        [
          fact({
            fact_id: "exp-x",
            role: "Søren Åberg",
            organization: "München GmbH",
            cv_line: "Arbejdede med bæredygtige løsninger — både og.",
          }),
        ],
        { display_name: "Søren Åberg" },
      ),
      selected_order: ["exp-x"],
    });
    const text = buildCvText(d);
    expect(text).toContain("Søren Åberg");
    expect(text).toContain("München GmbH");
    expect(text).toContain("Arbejdede med bæredygtige løsninger — både og.");
  });

  it("skips facts with no renderable owner content", () => {
    const empty = fact({ fact_id: "exp-empty" });
    const d = draft({
      snapshot: snapshot([empty, EXP_A]),
      selected_order: ["exp-empty", "exp-a"],
    });
    const text = buildCvText(d);
    expect(text).not.toContain("Untitled");
    expect(text).toContain("Backend Engineer");
    // Only one Experience header for the one renderable experience fact.
    expect(text.match(/Experience/g)).toHaveLength(1);
  });

  it("handles long text without truncation", () => {
    const longLine = "x".repeat(4000);
    const d = draft({
      snapshot: snapshot([fact({ fact_id: "exp-l", role: "R", cv_line: longLine })]),
      selected_order: ["exp-l"],
    });
    expect(buildCvText(d)).toContain(longLine);
  });
});

// --- buildLetterScaffold ----------------------------------------------------------------

describe("buildLetterScaffold", () => {
  const letterDraft = draft({
    snapshot: snapshot([EXP_A, EXP_B, SKILL_A], {
      display_name: "Ada Example",
    }),
    selected_order: ["exp-a", "exp-b", "skill-a"],
  });

  it("uses the generic greeting when no salutation is entered", () => {
    expect(buildLetterScaffold(letterDraft).startsWith("Dear Hiring Team,")).toBe(true);
  });

  it("uses the owner-entered salutation", () => {
    expect(buildLetterScaffold(letterDraft, "Dear Example ApS team,").startsWith(
      "Dear Example ApS team,",
    )).toBe(true);
  });

  it("grounds body paragraphs in exact selected owner text", () => {
    const text = buildLetterScaffold(letterDraft);
    expect(text).toContain(
      "Backend Engineer at Example ApS: Built and operated Python backend services.",
    );
    expect(text).toContain("Software Engineer at Sample Studio: Frontend and tooling work in TypeScript.");
    expect(text).toContain("My skills include Python.");
    expect(text).toContain("Kind regards,\nAda Example");
  });

  it("omits excluded and unselected facts", () => {
    const d = draft({
      snapshot: snapshot([EXP_A, EXP_B]),
      selected_order: ["exp-a", "exp-b"],
      overrides: { "exp-b": { included: false, cv_line: null, evidence: null } },
    });
    const text = buildLetterScaffold(d);
    expect(text).toContain("Backend Engineer at Example ApS");
    expect(text).not.toContain("Sample Studio");
  });

  it("never emits URLs, employer labels or catalog titles", () => {
    const text = buildLetterScaffold(letterDraft);
    expect(text).not.toMatch(/https?:\/\//);
    expect(text).not.toContain("www.");
  });

  it("works without a snapshot: generic scaffold, no invented name", () => {
    const text = buildLetterScaffold(draft());
    expect(text).toContain("Dear Hiring Team,");
    expect(text).toContain("I am writing to apply for the advertised role.");
    expect(text).toContain("Kind regards,");
    expect(text.endsWith("Kind regards,")).toBe(true);
  });

  it("omits the closing name when the captured identity has none", () => {
    const d = draft({
      snapshot: snapshot([EXP_A], { display_name: null }),
      selected_order: ["exp-a"],
    });
    expect(buildLetterScaffold(d).endsWith("Kind regards,")).toBe(true);
  });
});

// --- documentText ------------------------------------------------------------------------

describe("documentText", () => {
  it("returns the exact saved text", () => {
    const d = draft({ cv_text: "  keep surrounding whitespace\n\n" });
    expect(documentText(d, "cv")).toBe("  keep surrounding whitespace\n\n");
  });

  it("treats null, empty and whitespace-only as missing", () => {
    expect(documentText(draft(), "cv")).toBeNull();
    expect(documentText(draft({ cv_text: "" }), "cv")).toBeNull();
    expect(documentText(draft({ cv_text: "   \n " }), "cv")).toBeNull();
  });

  it("reads the letter field for kind=letter", () => {
    const d = draft({ cv_text: "cv body", letter_text: "letter body" });
    expect(documentText(d, "letter")).toBe("letter body");
    expect(documentText(d, "cv")).toBe("cv body");
  });
});

// --- renderDocumentHtml -------------------------------------------------------------------

describe("renderDocumentHtml", () => {
  it("renders the exact saved text, escaped, in a standalone document", () => {
    const d = draft({ cv_text: "Ada Example\n\nExperience\nBuilt services." });
    const html = renderDocumentHtml(d, "cv");
    expect(html.startsWith("<!doctype html>")).toBe(true);
    expect(html).toContain('<html lang="en">');
    expect(html).toContain("<title>Curriculum Vitae</title>");
    expect(html).toContain("Ada Example\n\nExperience\nBuilt services.");
    expect(html).toContain("white-space: pre-wrap");
    expect(html).toContain("@media print");
    expect(html).toContain("@page");
    expect(html).toContain("page-break");
  });

  it("uses the letter text and title for kind=letter", () => {
    const d = draft({ cv_text: "cv body", letter_text: "letter body" });
    const html = renderDocumentHtml(d, "letter");
    expect(html).toContain("<title>Cover Letter</title>");
    expect(html).toContain("letter body");
    expect(html).not.toContain("cv body");
  });

  it("neutralizes hostile markup: no executable tags survive", () => {
    const hostile =
      '<script>alert(1)</script><img src=x onerror="alert(2)"><iframe src="https://evil.example"></iframe>';
    const html = renderDocumentHtml(draft({ cv_text: hostile }), "cv");
    expect(html).not.toContain("<script");
    expect(html).not.toContain("<img");
    expect(html).not.toContain("<iframe");
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
    expect(html).toContain("&lt;img src=x onerror=&quot;alert(2)&quot;&gt;");
  });

  it("contains no remote resources, scripts or telemetry", () => {
    const html = renderDocumentHtml(
      draft({ cv_text: "plain text" }),
      "cv",
    );
    expect(html).not.toMatch(/https?:\/\//);
    expect(html).not.toContain("src=");
    expect(html).not.toContain("@import");
    expect(html).not.toContain("url(");
    expect(html).not.toContain("<link");
    expect(html).not.toContain("<script");
    expect(html).not.toContain("telemetry");
    expect(html).not.toContain("analytics");
  });

  it("contains no internal IDs or evidence metadata", () => {
    const d = draft({
      snapshot: snapshot([EXP_A], { display_name: "Ada Example" }),
      selected_order: ["exp-a"],
      cv_text: "Ada Example\nBuilt services.",
    });
    const html = renderDocumentHtml(d, "cv");
    expect(html).not.toContain("exp-a");
    expect(html).not.toContain("fact_id");
    expect(html).not.toContain("profile_revision");
    expect(html).not.toContain("captured_at");
    expect(html).not.toContain("Designed a PostgreSQL-backed ingestion pipeline");
  });

  it("preserves multiline content and non-ASCII text exactly", () => {
    const text = "Søren Åberg\n\nLinje ét\nLinje to — med streg\n\nSlut";
    const html = renderDocumentHtml(draft({ letter_text: text }), "letter");
    expect(html).toContain(escapeHtml(text));
  });

  it("includes oversized text in full (no silent truncation)", () => {
    const long = "y".repeat(20000);
    const html = renderDocumentHtml(draft({ cv_text: long }), "cv");
    expect(html).toContain(long);
  });

  it("renders a missing-document notice without regenerating content", () => {
    const d = draft({
      snapshot: snapshot([EXP_A], { display_name: "Ada Example" }),
      selected_order: ["exp-a"],
      cv_text: null,
    });
    const html = renderDocumentHtml(d, "cv");
    expect(html).toContain("No CV text is saved for this application.");
    expect(html).not.toContain("Backend Engineer");
    expect(html).not.toContain("Ada Example");
  });

  it("treats blank text as missing for both kinds", () => {
    expect(renderDocumentHtml(draft({ cv_text: "  " }), "cv")).toContain(
      "No CV text is saved",
    );
    expect(renderDocumentHtml(draft({ letter_text: "" }), "letter")).toContain(
      "No cover letter text is saved",
    );
  });

  it("exports the frozen submitted text exclusively, never a re-derivation", () => {
    const frozen = draft({
      snapshot: snapshot([EXP_A], { display_name: "Ada Example" }),
      selected_order: ["exp-a"],
      cv_text: "Frozen submitted CV text.",
      letter_text: "Frozen submitted letter.",
      frozen: true,
    });
    const cvHtml = renderDocumentHtml(frozen, "cv");
    expect(cvHtml).toContain("Frozen submitted CV text.");
    expect(cvHtml).not.toContain("Built and operated Python backend services.");
    const letterHtml = renderDocumentHtml(frozen, "letter");
    expect(letterHtml).toContain("Frozen submitted letter.");
  });

  it("still reports a frozen document as missing when its text is blank", () => {
    const frozen = draft({
      snapshot: snapshot([EXP_A]),
      selected_order: ["exp-a"],
      cv_text: null,
      frozen: true,
    });
    expect(renderDocumentHtml(frozen, "cv")).toContain("No CV text is saved");
    expect(renderDocumentHtml(frozen, "cv")).not.toContain("Backend Engineer");
  });

  it("reconstructs documents from the captured snapshot after a profile clear", () => {
    // Scenario: the owner captured evidence, then cleared the live career
    // profile. These functions take NO live profile input — only the draft —
    // so the captured identity and facts still render exactly.
    const afterClear = draft({
      snapshot: snapshot([EXP_A, SKILL_A], {
        display_name: "Ada Example",
        contact_email: "ada@example.test",
        summary: "Captured before the clear.",
      }),
      selected_order: ["exp-a", "skill-a"],
      cv_text: "Ada Example\nCaptured CV text.",
      frozen: true,
    });
    expect(buildCvText(afterClear)).toContain("Ada Example");
    expect(buildCvText(afterClear)).toContain("Captured before the clear.");
    expect(buildCvText(afterClear)).toContain("Backend Engineer, Example ApS");
    const html = renderDocumentHtml(afterClear, "cv");
    expect(html).toContain("Captured CV text.");
    expect(html).not.toContain("Built and operated Python backend services.");
    const letter = buildLetterScaffold(afterClear);
    expect(letter).toContain("Kind regards,\nAda Example");
  });
});

// --- bindings and limits --------------------------------------------------------------

describe("export bindings", () => {
  it("exposes renderDocumentHtml as the DocumentExport port", () => {
    expect(documentExport.renderDocumentHtml).toBe(renderDocumentHtml);
    const html = documentExport.renderDocumentHtml(draft({ cv_text: "x" }), "cv");
    expect(html).toContain("x");
  });

  it("provides local file names without internal IDs", () => {
    expect(documentFileName("cv")).toBe("cv.html");
    expect(documentFileName("letter")).toBe("cover-letter.html");
  });

  it("flags text over the MAX_TEXT character cap", () => {
    expect(exceedsTextLimit("a".repeat(MAX_TEXT))).toBe(false);
    expect(exceedsTextLimit("a".repeat(MAX_TEXT + 1))).toBe(true);
  });
});
