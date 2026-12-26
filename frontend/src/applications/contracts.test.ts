/**
 * M07B contract cross-verification tests (task 01, ADR 0010).
 *
 * The JSON files in `tests/fixtures/m07b/` are the SINGLE shared example set.
 * The Python tests (tests/test_m07b_contract_serialization.py) round-trip them
 * through the Pydantic wire models; these tests read the SAME files from disk
 * and (a) validate their runtime shapes against the TypeScript wire types in
 * `contracts.ts`, and (b) assert the typed constants in `fixtures.ts`
 * deep-equal them. Python serialization is therefore verified against the
 * exact examples the frontend consumes.
 *
 * All data is synthetic.
 */

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import type {
    ApplicationDetail,
    ApplicationErrorBody,
    ApplicationList,
    CareerProfile,
    TargetIdentity,
} from "./contracts";
import {
    APPLICATION_LIST,
    APPLICATION_NORMAL,
    APPLICATION_UNLINKED,
    ERROR_STALE_REVISION,
    ERROR_WRITER_BUSY,
    IDENTITY_CONFLICT,
    IDENTITY_STALE,
    IDENTITY_UNAVAILABLE,
    PROFILE_EMPTY,
    PROFILE_NORMAL,
} from "./fixtures";

// Resolve the shared fixtures relative to this test file:
// frontend/src/applications/ -> <repo>/tests/fixtures/m07b/
const HERE = dirname(fileURLToPath(import.meta.url));
const FIXTURES = resolve(HERE, "../../../tests/fixtures/m07b");

function loadJson(name: string): unknown {
    return JSON.parse(readFileSync(resolve(FIXTURES, name), "utf-8"));
}

// --- Runtime shape guards (the wire types are compile-time; these check the
// --- actual JSON the Python side serializes) -----------------------------------

function isRecord(v: unknown): v is Record<string, unknown> {
    return typeof v === "object" && v !== null && !Array.isArray(v);
}

function assertCareerProfile(v: unknown): asserts v is CareerProfile {
    expect(isRecord(v)).toBe(true);
    const o = v as Record<string, unknown>;
    expect(typeof o.revision).toBe("number");
    expect("display_name" in o).toBe(true);
    expect(Array.isArray(o.education)).toBe(true);
    expect(Array.isArray(o.experience)).toBe(true);
    expect(Array.isArray(o.skills)).toBe(true);
    expect(typeof o.updated_at).toBe("string");
    expect("cleared_at" in o).toBe(true);
}

function assertTargetIdentity(v: unknown): asserts v is TargetIdentity {
    expect(isRecord(v)).toBe(true);
    const o = v as Record<string, unknown>;
    expect(
        ["resolved", "unlinked", "stale", "ambiguous", "unavailable", "missing", "conflict"],
    ).toContain(o.state);
    expect(typeof o.target_handle).toBe("number");
    expect("current_vacancy_id" in o).toBe(true);
    expect("anchor_occurrence_id" in o).toBe(true);
    expect(typeof o.reason).toBe("string");
    expect("basis" in o).toBe(true);
}

function assertApplicationDetail(v: unknown): asserts v is ApplicationDetail {
    expect(isRecord(v)).toBe(true);
    const o = v as Record<string, unknown>;
    expect(typeof o.id).toBe("number");
    expect(typeof o.revision).toBe("number");
    expect(
        ["preparing", "applied", "interview", "offer", "rejected", "withdrawn"],
    ).toContain(o.status);
    assertTargetIdentity(o.identity);
    expect("notes" in o).toBe(true);
    expect("reminder_date" in o).toBe(true);
    expect("draft" in o).toBe(true);
    expect(Array.isArray(o.history)).toBe(true);
    expect(typeof o.created_at).toBe("string");
    expect(typeof o.updated_at).toBe("string");
}

function assertApplicationList(v: unknown): asserts v is ApplicationList {
    expect(isRecord(v)).toBe(true);
    const o = v as Record<string, unknown>;
    expect(Array.isArray(o.items)).toBe(true);
    expect(typeof o.total).toBe("number");
    expect(typeof o.limit).toBe("number");
    expect(typeof o.offset).toBe("number");
    expect(isRecord(o.counts)).toBe(true);
    for (const item of o.items as unknown[]) {
        expect(isRecord(item)).toBe(true);
        const it = item as Record<string, unknown>;
        // List rows never carry full CV/letter text, snapshots or notes text.
        expect("cv_text" in it).toBe(false);
        expect("letter_text" in it).toBe(false);
        expect("snapshot" in it).toBe(false);
        expect("draft" in it).toBe(false);
        expect("notes" in it).toBe(false);
        expect(typeof it.notes_present).toBe("boolean");
    }
}

function assertErrorBody(v: unknown): asserts v is ApplicationErrorBody {
    expect(isRecord(v)).toBe(true);
    const o = v as Record<string, unknown>;
    expect(typeof o.error).toBe("string");
    expect(typeof o.message).toBe("string");
    expect((o.message as string).length).toBeLessThanOrEqual(300);
}

// --- Shared JSON fixtures validate against the wire shapes ----------------------

describe("shared JSON fixtures validate against the TS wire shapes", () => {
    it("profile_normal.json", () => {
        assertCareerProfile(loadJson("profile_normal.json"));
    });
    it("profile_empty.json (genuine empty profile)", () => {
        const raw = loadJson("profile_empty.json");
        assertCareerProfile(raw);
        const p = raw as CareerProfile;
        expect(p.display_name).toBeNull();
        expect(p.education).toEqual([]);
        expect(p.experience).toEqual([]);
        expect(p.skills).toEqual([]);
    });
    it("application_normal.json", () => {
        assertApplicationDetail(loadJson("application_normal.json"));
    });
    it("application_unlinked.json (private record, no catalog content)", () => {
        const raw = loadJson("application_unlinked.json");
        assertApplicationDetail(raw);
        const d = raw as ApplicationDetail;
        expect(d.identity.state).toBe("unlinked");
        expect(d.identity.current_vacancy_id).toBeNull();
        expect(d.identity.anchor_occurrence_id).toBeNull();
        expect(d.identity.basis).toBeNull();
        // Owner-authored material survives source disappearance:
        expect(d.notes).not.toBeNull();
        expect(d.draft?.frozen).toBe(true);
        expect(d.draft?.cv_text).not.toBeNull();
        expect(d.history).toHaveLength(2);
    });
    it("application_list.json (bounded, minimal rows)", () => {
        assertApplicationList(loadJson("application_list.json"));
    });
    it("identity_stale.json", () => {
        assertTargetIdentity(loadJson("identity_stale.json"));
    });
    it("identity_unavailable.json (no basis issued)", () => {
        const raw = loadJson("identity_unavailable.json");
        assertTargetIdentity(raw);
        expect((raw as TargetIdentity).basis).toBeNull();
    });
    it("identity_conflict.json", () => {
        assertTargetIdentity(loadJson("identity_conflict.json"));
    });
    it("error_stale_revision.json (redacted)", () => {
        assertErrorBody(loadJson("error_stale_revision.json"));
    });
    it("error_writer_busy.json (redacted)", () => {
        assertErrorBody(loadJson("error_writer_busy.json"));
    });
});

// --- fixtures.ts constants deep-equal the shared JSON files ---------------------

describe("fixtures.ts constants match the shared JSON examples", () => {
    it("PROFILE_NORMAL == profile_normal.json", () => {
        expect(PROFILE_NORMAL).toEqual(loadJson("profile_normal.json"));
    });
    it("PROFILE_EMPTY == profile_empty.json", () => {
        expect(PROFILE_EMPTY).toEqual(loadJson("profile_empty.json"));
    });
    it("APPLICATION_NORMAL == application_normal.json", () => {
        expect(APPLICATION_NORMAL).toEqual(loadJson("application_normal.json"));
    });
    it("APPLICATION_UNLINKED == application_unlinked.json", () => {
        expect(APPLICATION_UNLINKED).toEqual(loadJson("application_unlinked.json"));
    });
    it("APPLICATION_LIST == application_list.json", () => {
        expect(APPLICATION_LIST).toEqual(loadJson("application_list.json"));
    });
    it("IDENTITY_STALE == identity_stale.json", () => {
        expect(IDENTITY_STALE).toEqual(loadJson("identity_stale.json"));
    });
    it("IDENTITY_UNAVAILABLE == identity_unavailable.json", () => {
        expect(IDENTITY_UNAVAILABLE).toEqual(loadJson("identity_unavailable.json"));
    });
    it("IDENTITY_CONFLICT == identity_conflict.json", () => {
        expect(IDENTITY_CONFLICT).toEqual(loadJson("identity_conflict.json"));
    });
    it("ERROR_STALE_REVISION == error_stale_revision.json", () => {
        expect(ERROR_STALE_REVISION).toEqual(loadJson("error_stale_revision.json"));
    });
    it("ERROR_WRITER_BUSY == error_writer_busy.json", () => {
        expect(ERROR_WRITER_BUSY).toEqual(loadJson("error_writer_busy.json"));
    });
});

// --- Snapshot facts never carry catalog fields -----------------------------------

describe("evidence snapshots contain only user-authored profile facts", () => {
    it("snapshot fact keys are exactly the profile-fact shape", () => {
        const detail = loadJson("application_normal.json") as ApplicationDetail;
        const facts = detail.draft?.snapshot?.facts ?? [];
        expect(facts.length).toBeGreaterThan(0);
        for (const fact of facts) {
            expect(Object.keys(fact).sort()).toEqual(
                [
                    "fact_id",
                    "kind",
                    "role",
                    "organization",
                    "institution",
                    "credential",
                    "start_date",
                    "end_date",
                    "skills",
                    "cv_line",
                    "evidence",
                    "note",
                    "skill",
                ].sort(),
            );
        }
    });
});
