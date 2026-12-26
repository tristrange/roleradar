import { describe, expect, it } from "vitest";
import { FitReview, Handoff, NotesReminder, suggestFactIds } from "./index";

/** Task 11 — the feature index exposes the named exports task 12/14 bind. */
describe("fit index exports", () => {
  it("exposes FitReview, NotesReminder, Handoff and suggestFactIds", () => {
    expect(typeof FitReview).toBe("function");
    expect(typeof NotesReminder).toBe("function");
    expect(typeof Handoff).toBe("function");
    expect(typeof suggestFactIds).toBe("function");
  });
});
