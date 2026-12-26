import { describe, expect, it } from "vitest";
import type { CareerProfile, RoleContext } from "../contracts";
import { PROFILE_EMPTY, PROFILE_NORMAL, ROLE_CONTEXT_RESOLVED } from "../fixtures";
import { phraseMatchesTitle, suggestFactIds } from "./suggestions";

/**
 * Task 11 — deterministic evidence suggestion tests. All data synthetic.
 * Covers: exact-phrase matching with word boundaries, the single permissible
 * evidence field (role title), employer-derived exclusion, ambiguity guards,
 * stable ordering/dedupe, and sparse-evidence empty results.
 */

function profileWith(overrides: Partial<CareerProfile>): CareerProfile {
  return { ...PROFILE_EMPTY, ...overrides };
}

function roleContextWith(overrides: Partial<RoleContext>): RoleContext {
  return { ...ROLE_CONTEXT_RESOLVED, ...overrides };
}

describe("suggestFactIds", () => {
  it("returns [] when the role context is null", () => {
    expect(suggestFactIds(PROFILE_NORMAL, null)).toEqual([]);
  });

  it("returns [] when the title is null, empty or blank", () => {
    expect(suggestFactIds(PROFILE_NORMAL, roleContextWith({ title: null }))).toEqual([]);
    expect(suggestFactIds(PROFILE_NORMAL, roleContextWith({ title: "" }))).toEqual([]);
    expect(suggestFactIds(PROFILE_NORMAL, roleContextWith({ title: "   " }))).toEqual([]);
  });

  it("returns [] for an empty profile", () => {
    expect(suggestFactIds(PROFILE_EMPTY, ROLE_CONTEXT_RESOLVED)).toEqual([]);
  });

  it("matches a skill name appearing in the title", () => {
    const profile = profileWith({ skills: [{ fact_id: "skill-01", name: "Python" }] });
    expect(suggestFactIds(profile, roleContextWith({ title: "Python Developer" }))).toEqual([
      "skill-01",
    ]);
  });

  it("is case-insensitive", () => {
    const profile = profileWith({ skills: [{ fact_id: "skill-01", name: "python" }] });
    expect(suggestFactIds(profile, roleContextWith({ title: "Python Developer" }))).toEqual([
      "skill-01",
    ]);
  });

  it("respects word boundaries: no substring false positives", () => {
    const profile = profileWith({
      skills: [
        { fact_id: "skill-net", name: "Net" },
        { fact_id: "skill-r", name: "R" },
      ],
    });
    // "Net" must not match "Internet"; single-letter "R" is skipped entirely.
    expect(suggestFactIds(profile, roleContextWith({ title: "Internet Engineer" }))).toEqual([]);
    expect(suggestFactIds(profile, roleContextWith({ title: "R Developer" }))).toEqual([]);
  });

  it("handles phrases with non-alphanumeric edges", () => {
    const profile = profileWith({
      skills: [
        { fact_id: "skill-cpp", name: "C++" },
        { fact_id: "skill-cs", name: "C#" },
      ],
    });
    expect(suggestFactIds(profile, roleContextWith({ title: "C++ Developer" }))).toEqual([
      "skill-cpp",
    ]);
    expect(suggestFactIds(profile, roleContextWith({ title: "C# Developer" }))).toEqual([
      "skill-cs",
    ]);
    // "C++" must not match a "C#" title and vice versa.
    expect(suggestFactIds(profile, roleContextWith({ title: "C Developer" }))).toEqual([]);
  });

  it("matches multi-word phrases only in full", () => {
    const profile = profileWith({
      skills: [{ fact_id: "skill-ml", name: "Machine Learning" }],
    });
    expect(
      suggestFactIds(profile, roleContextWith({ title: "Machine Learning Engineer" })),
    ).toEqual(["skill-ml"]);
    expect(
      suggestFactIds(profile, roleContextWith({ title: "Machine Engineer Learning" })),
    ).toEqual([]);
  });

  it("matches experience roles and experience skill entries", () => {
    const profile = profileWith({
      experience: [
        {
          fact_id: "exp-01",
          role: "Backend Engineer",
          organization: null,
          start_date: null,
          end_date: null,
          skills: ["PostgreSQL"],
          cv_line: null,
          evidence: null,
        },
      ],
    });
    expect(suggestFactIds(profile, roleContextWith({ title: "Backend Engineer" }))).toEqual([
      "exp-01",
    ]);
    expect(suggestFactIds(profile, roleContextWith({ title: "PostgreSQL Wrangler" }))).toEqual([
      "exp-01",
    ]);
    expect(suggestFactIds(profile, roleContextWith({ title: "Frontend Engineer" }))).toEqual([]);
  });

  it("matches education credentials", () => {
    const profile = profileWith({
      education: [
        {
          fact_id: "edu-01",
          institution: "Example University",
          credential: "Computer Science",
          start_date: null,
          end_date: null,
          note: null,
        },
      ],
    });
    expect(
      suggestFactIds(profile, roleContextWith({ title: "Computer Science Lecturer" })),
    ).toEqual(["edu-01"]);
  });

  it("never matches employer-derived or occurrence fields", () => {
    const profile = profileWith({ skills: [{ fact_id: "skill-01", name: "Python" }] });
    const context = roleContextWith({
      title: "Software Engineer",
      employer_label: "Python Labs",
      occurrences: [
        {
          source_key: "python-source",
          source_name: "Python",
          listing_url: "https://python.example/jobs/1",
          apply_url: "https://python.example/apply/1",
          observed_at: "2026-12-21T08:00:00Z",
        },
      ],
    });
    expect(suggestFactIds(profile, context)).toEqual([]);
  });

  it("returns stable order (experience, education, skills) and dedupes", () => {
    const profile = profileWith({
      experience: [
        {
          fact_id: "exp-01",
          role: "Python Developer",
          organization: null,
          start_date: null,
          end_date: null,
          skills: ["Python"],
          cv_line: null,
          evidence: null,
        },
      ],
      education: [
        {
          fact_id: "edu-01",
          institution: "Example University",
          credential: "Python",
          start_date: null,
          end_date: null,
          note: null,
        },
      ],
      skills: [{ fact_id: "skill-01", name: "Python" }],
    });
    // exp-01 matches via both role and skills but appears exactly once, first.
    expect(suggestFactIds(profile, roleContextWith({ title: "Python Developer" }))).toEqual([
      "exp-01",
      "edu-01",
      "skill-01",
    ]);
  });

  it("only ever returns fact IDs that exist in the profile", () => {
    const ids = suggestFactIds(PROFILE_NORMAL, roleContextWith({ title: "Python Developer" }));
    const existing = new Set([
      ...PROFILE_NORMAL.experience.map((f) => f.fact_id),
      ...PROFILE_NORMAL.education.map((f) => f.fact_id),
      ...PROFILE_NORMAL.skills.map((f) => f.fact_id),
    ]);
    for (const id of ids) expect(existing.has(id)).toBe(true);
  });

  it("suggests exp-01 for the shared synthetic fixture pair", () => {
    expect(suggestFactIds(PROFILE_NORMAL, ROLE_CONTEXT_RESOLVED)).toEqual(["exp-01"]);
  });

  it("prefers manual selection when evidence is sparse (no exact phrase)", () => {
    expect(suggestFactIds(PROFILE_NORMAL, roleContextWith({ title: "Astronaut" }))).toEqual([]);
  });
});

describe("phraseMatchesTitle", () => {
  it("matches bounded phrases and rejects unbounded ones", () => {
    expect(phraseMatchesTitle("Python", "python developer")).toBe(true);
    expect(phraseMatchesTitle("Python", "pythonista")).toBe(false);
    expect(phraseMatchesTitle("Net", "internet")).toBe(false);
    expect(phraseMatchesTitle("R", "r developer")).toBe(false);
    expect(phraseMatchesTitle("", "anything")).toBe(false);
  });
});
