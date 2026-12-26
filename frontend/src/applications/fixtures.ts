/**
 * M07B synthetic fixtures (task 01, ADR 0010).
 *
 * Typed TypeScript equivalents of the shared JSON examples in
 * `tests/fixtures/m07b/`. Those JSON files are the SINGLE source of truth:
 * the Python contract tests round-trip them through the Pydantic models and
 * `contracts.test.ts` reads the same files and asserts these constants
 * deep-equal them. All data is synthetic — no real profile, CV, provider or
 * personal content. Downstream tasks (07-12) use these as typed doubles.
 */

import type {
    ApplicationDetail,
    ApplicationList,
    ApplicationErrorBody,
    CareerProfile,
    TargetIdentity,
} from "./contracts";

export const PROFILE_NORMAL: CareerProfile = {
    revision: 3,
    display_name: "Ada Example",
    contact_email: "ada@example.test",
    contact_phone: "+45 00 00 00 00",
    summary: "Backend engineer with a focus on Python services. Synthetic example profile.",
    education: [
        {
            fact_id: "edu-01",
            institution: "Example University",
            credential: "BSc Computer Science",
            start_date: "2015-09-01",
            end_date: "2019-06-30",
            note: null,
        },
    ],
    experience: [
        {
            fact_id: "exp-01",
            role: "Backend Engineer",
            organization: "Example ApS",
            start_date: "2019-08-01",
            end_date: "2023-12-31",
            skills: ["Python", "PostgreSQL"],
            cv_line: "Built and operated Python backend services.",
            evidence: "Designed a PostgreSQL-backed ingestion pipeline handling daily batch runs.",
        },
        {
            fact_id: "exp-02",
            role: "Software Engineer",
            organization: "Sample Studio",
            start_date: "2024-01-15",
            end_date: null,
            skills: ["TypeScript", "React"],
            cv_line: "Frontend and tooling work in TypeScript.",
            evidence: "Maintained a React component library and its build tooling.",
        },
    ],
    skills: ["Python", "PostgreSQL", "TypeScript"],
    updated_at: "2026-12-20T10:00:00Z",
    cleared_at: null,
};

export const PROFILE_EMPTY: CareerProfile = {
    revision: 1,
    display_name: null,
    contact_email: null,
    contact_phone: null,
    summary: null,
    education: [],
    experience: [],
    skills: [],
    updated_at: "2026-12-20T09:00:00Z",
    cleared_at: null,
};

export const IDENTITY_RESOLVED: TargetIdentity = {
    state: "resolved",
    target_handle: 5001,
    current_vacancy_id: 5001,
    anchor_occurrence_id: 9001,
    reason: "",
    basis: "v1.eyJ2IjoxfQ.examplebasisvalue",
};

export const IDENTITY_STALE: TargetIdentity = {
    state: "stale",
    target_handle: 5001,
    current_vacancy_id: 5001,
    anchor_occurrence_id: 9001,
    reason: "the vacancy identity or membership changed since the basis was issued; refresh",
    basis: null,
};

export const IDENTITY_UNAVAILABLE: TargetIdentity = {
    state: "unavailable",
    target_handle: 5004,
    current_vacancy_id: null,
    anchor_occurrence_id: 9004,
    reason: "this target is withheld by the private read boundary and cannot take a write",
    basis: null,
};

export const IDENTITY_CONFLICT: TargetIdentity = {
    state: "conflict",
    target_handle: 5005,
    current_vacancy_id: 5005,
    anchor_occurrence_id: 9005,
    reason: "several applications now resolve to this target; choose a record explicitly",
    basis: null,
};

export const APPLICATION_NORMAL: ApplicationDetail = {
    id: 101,
    revision: 2,
    status: "preparing",
    status_updated_at: "2026-12-21T09:30:00Z",
    identity: IDENTITY_RESOLVED,
    notes: "Referred by a former colleague. Synthetic note.",
    reminder_date: "2027-01-15",
    draft: {
        revision: 2,
        snapshot: {
            profile_revision: 3,
            captured_at: "2026-12-21T09:35:00Z",
            facts: [
                {
                    fact_id: "exp-01",
                    kind: "experience",
                    role: "Backend Engineer",
                    organization: "Example ApS",
                    institution: null,
                    credential: null,
                    start_date: "2019-08-01",
                    end_date: "2023-12-31",
                    skills: ["Python", "PostgreSQL"],
                    cv_line: "Built and operated Python backend services.",
                    evidence:
                        "Designed a PostgreSQL-backed ingestion pipeline handling daily batch runs.",
                    note: null,
                    skill: null,
                },
                {
                    fact_id: "skill-python",
                    kind: "skill",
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
                    skill: "Python",
                },
            ],
        },
        overrides: {
            "exp-01": {
                included: true,
                cv_line: "Built and operated Python backend services at scale.",
                evidence: null,
            },
        },
        selected_order: ["exp-01", "skill-python"],
        cv_text:
            "Ada Example — Backend Engineer\n\nExperience\nBackend Engineer, Example ApS (2019-08 - 2023-12)\nBuilt and operated Python backend services at scale.\n\nSkills\nPython, PostgreSQL, TypeScript",
        letter_text:
            "Dear Hiring Team,\n\nI am writing to apply for the advertised role. Synthetic letter body.\n\nKind regards,\nAda Example",
        letter_template: "standard",
        progress: "documents",
        updated_at: "2026-12-21T10:05:00Z",
        frozen: false,
    },
    history: [
        {
            from_status: null,
            to_status: "preparing",
            recorded_at: "2026-12-21T09:30:00Z",
        },
    ],
    created_at: "2026-12-21T09:30:00Z",
    updated_at: "2026-12-21T10:05:00Z",
};

export const APPLICATION_UNLINKED: ApplicationDetail = {
    id: 102,
    revision: 4,
    status: "applied",
    status_updated_at: "2026-12-22T14:00:00Z",
    identity: {
        state: "unlinked",
        target_handle: 5002,
        current_vacancy_id: null,
        anchor_occurrence_id: null,
        reason: "the captured occurrence was erased; the record is kept without retained content",
        basis: null,
    },
    notes: "Applied through the employer site before the listing was removed.",
    reminder_date: null,
    draft: {
        revision: 3,
        snapshot: {
            profile_revision: 3,
            captured_at: "2026-12-21T16:00:00Z",
            facts: [
                {
                    fact_id: "exp-02",
                    kind: "experience",
                    role: "Software Engineer",
                    organization: "Sample Studio",
                    institution: null,
                    credential: null,
                    start_date: "2024-01-15",
                    end_date: null,
                    skills: ["TypeScript", "React"],
                    cv_line: "Frontend and tooling work in TypeScript.",
                    evidence: "Maintained a React component library and its build tooling.",
                    note: null,
                    skill: null,
                },
            ],
        },
        overrides: {},
        selected_order: ["exp-02"],
        cv_text:
            "Ada Example — Software Engineer\n\nExperience\nSoftware Engineer, Sample Studio (2024-01 - present)\nFrontend and tooling work in TypeScript.",
        letter_text:
            "Dear Hiring Team,\n\nPlease find my application attached. Synthetic submitted letter.\n\nKind regards,\nAda Example",
        letter_template: "standard",
        progress: "review",
        updated_at: "2026-12-22T13:55:00Z",
        frozen: true,
    },
    history: [
        {
            from_status: null,
            to_status: "preparing",
            recorded_at: "2026-12-21T15:50:00Z",
        },
        {
            from_status: "preparing",
            to_status: "applied",
            recorded_at: "2026-12-22T14:00:00Z",
        },
    ],
    created_at: "2026-12-21T15:50:00Z",
    updated_at: "2026-12-22T14:00:00Z",
};

export const APPLICATION_LIST: ApplicationList = {
    items: [
        {
            id: 102,
            revision: 4,
            status: "applied",
            status_updated_at: "2026-12-22T14:00:00Z",
            identity_state: "unlinked",
            has_draft: true,
            progress: "review",
            notes_present: true,
            reminder_date: null,
            updated_at: "2026-12-22T14:00:00Z",
        },
        {
            id: 101,
            revision: 2,
            status: "preparing",
            status_updated_at: "2026-12-21T09:30:00Z",
            identity_state: "resolved",
            has_draft: true,
            progress: "documents",
            notes_present: true,
            reminder_date: "2027-01-15",
            updated_at: "2026-12-21T10:05:00Z",
        },
        {
            id: 103,
            revision: 1,
            status: "preparing",
            status_updated_at: "2026-12-20T08:00:00Z",
            identity_state: "resolved",
            has_draft: false,
            progress: null,
            notes_present: false,
            reminder_date: null,
            updated_at: "2026-12-20T08:00:00Z",
        },
    ],
    total: 3,
    limit: 20,
    offset: 0,
    counts: {
        preparing: 2,
        applied: 1,
    },
};

export const ERROR_STALE_REVISION: ApplicationErrorBody = {
    error: "stale_revision",
    message: "the record changed since it was read; refresh and retry",
};

export const ERROR_WRITER_BUSY: ApplicationErrorBody = {
    error: "writer_busy",
    message: "another catalog writer holds the database lock; retry shortly",
};
