/**
 * Task 10 — CvEditor interaction tests (unbound slice; harness applies the
 * emitted DraftChangeEvents the way the task-12 controller must). Synthetic
 * data only.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { DraftChangeEvent } from "../contracts";
import { CvEditor } from "./CvEditor";
import { buildCvText } from "./drafting";
import { DraftHarness, makeDraft, makeFact, makeSnapshot } from "./harness";

const EXP_A = makeFact({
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

const EXP_B = makeFact({
  fact_id: "exp-b",
  kind: "experience",
  role: "Software Engineer",
  organization: "Sample Studio",
  start_date: "2024-01-15",
  end_date: null,
  cv_line: "Frontend and tooling work in TypeScript.",
});

const SKILL_A = makeFact({ fact_id: "skill-a", kind: "skill", skill: "Python" });

function renderEditor(
  initialDraft: ReturnType<typeof makeDraft>,
  options: { disabled?: boolean; onPreview?: () => void } = {},
) {
  const onPreview = options.onPreview ?? vi.fn();
  render(
    <DraftHarness initialDraft={initialDraft}>
      {({ draft, events, onChange }) => (
        <>
          <CvEditor
            draft={draft}
            disabled={options.disabled ?? false}
            onChange={onChange}
            onPreview={onPreview}
          />
          <output data-testid="events">{JSON.stringify(events)}</output>
        </>
      )}
    </DraftHarness>,
  );
  const readEvents = (): DraftChangeEvent[] =>
    JSON.parse(screen.getByTestId("events").textContent ?? "[]") as DraftChangeEvent[];
  return { onPreview, readEvents };
}

describe("CvEditor", () => {
  it("renders every captured fact with its owner-authored wording", () => {
    renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A, EXP_B]),
        selected_order: ["exp-a"],
      }),
    );
    expect(screen.getByText("Backend Engineer, Example ApS")).toBeInTheDocument();
    expect(screen.getByText("Software Engineer, Sample Studio")).toBeInTheDocument();
    expect(
      screen.getByText("Built and operated Python backend services."),
    ).toBeInTheDocument();
  });

  it("includes an unselected fact: emits selected_order append + override", () => {
    const { readEvents } = renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A, EXP_B]),
        selected_order: ["exp-a"],
      }),
    );
    fireEvent.click(
      screen.getByRole("checkbox", { name: "Include Software Engineer, Sample Studio in the CV" }),
    );
    const events = readEvents();
    expect(events).toEqual([
      { kind: "selected_order", value: ["exp-a", "exp-b"] },
      {
        kind: "override",
        fact_id: "exp-b",
        override: { included: true, cv_line: null, evidence: null },
      },
    ]);
    // The proposal now contains the newly included fact.
    expect(screen.getByTestId("events")).toBeInTheDocument();
    expect(
      screen.getByText(/Proposed CV text/).parentElement?.textContent,
    ).toContain("Software Engineer");
  });

  it("excludes an included fact: emits override included=false preserving wording", () => {
    const { readEvents } = renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
        overrides: {
          "exp-a": {
            included: true,
            cv_line: "My edited wording.",
            evidence: "kept evidence",
          },
        },
      }),
    );
    fireEvent.click(
      screen.getByRole("checkbox", { name: "Include Backend Engineer, Example ApS in the CV" }),
    );
    expect(readEvents()).toEqual([
      {
        kind: "override",
        fact_id: "exp-a",
        override: { included: false, cv_line: "My edited wording.", evidence: "kept evidence" },
      },
    ]);
  });

  it("edits wording: shows original vs proposed and emits the override on save", () => {
    const { readEvents } = renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const textarea = screen.getByLabelText("Proposed wording for this fact");
    fireEvent.change(textarea, { target: { value: "Rewritten line." } });
    fireEvent.click(screen.getByRole("button", { name: "Save wording" }));
    expect(readEvents()).toEqual([
      {
        kind: "override",
        fact_id: "exp-a",
        override: { included: true, cv_line: "Rewritten line.", evidence: null },
      },
    ]);
    // Comparison rendering: original struck through, proposed shown.
    expect(screen.getByText("Original:")).toBeInTheDocument();
    expect(screen.getByText("Built and operated Python backend services.")).toBeInTheDocument();
    expect(screen.getByText("Rewritten line.")).toBeInTheDocument();
  });

  it("reverts to the captured wording with an explicit null override", () => {
    const { readEvents } = renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
        overrides: {
          "exp-a": { included: true, cv_line: "Edited.", evidence: null },
        },
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Use captured wording" }));
    expect(readEvents()).toEqual([
      {
        kind: "override",
        fact_id: "exp-a",
        override: { included: true, cv_line: null, evidence: null },
      },
    ]);
  });

  it("cancelling an edit emits nothing and preserves the current wording", () => {
    const { readEvents } = renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Proposed wording for this fact"), {
      target: { value: "Unsaved change." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Cancel edit" }));
    expect(readEvents()).toEqual([]);
    expect(
      screen.getByText("Built and operated Python backend services."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Unsaved change.")).not.toBeInTheDocument();
  });

  it("reorders the selection and preserves unknown IDs in the array", () => {
    const { readEvents } = renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A, EXP_B]),
        selected_order: ["exp-a", "ghost-id", "exp-b"],
      }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Move Backend Engineer, Example ApS down" }),
    );
    expect(readEvents()).toEqual([
      { kind: "selected_order", value: ["ghost-id", "exp-a", "exp-b"] },
    ]);
  });

  it("shows the full supporting record on demand", () => {
    renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Evidence" }));
    expect(screen.getByText("Full supporting record", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("Designed a PostgreSQL-backed ingestion pipeline for daily batch runs.")).toBeInTheDocument();
    expect(screen.getByText("Python, PostgreSQL")).toBeInTheDocument();
    expect(screen.getByText("2019-08-01")).toBeInTheDocument();
    expect(screen.getByText("2023-12-31")).toBeInTheDocument();
  });

  it("materializes cv_text only when the proposal is accepted", () => {
    const initial = makeDraft({
      snapshot: makeSnapshot([EXP_A, SKILL_A], {
        display_name: "Ada Example",
        contact_email: "ada@example.test",
      }),
      selected_order: ["exp-a", "skill-a"],
    });
    const { readEvents } = renderEditor(initial);
    expect(readEvents()).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Accept proposal as CV text" }));
    expect(readEvents()).toEqual([{ kind: "cv_text", value: buildCvText(initial) }]);
    // The saved-text area now shows the materialized text.
    expect(screen.getByLabelText("CV text")).toHaveValue(buildCvText(initial));
  });

  it("labels the accept action as an explicit replace when saved text differs", () => {
    renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
        cv_text: "My manually written CV text.",
      }),
    );
    const replace = screen.getByRole("button", {
      name: "Replace saved CV text with proposal",
    });
    expect(
      screen.getByText(/Replacing overwrites your manual edits/), 
    ).toBeInTheDocument();
    fireEvent.click(replace);
    expect(screen.getByLabelText("CV text")).toHaveValue(
      buildCvText(
        makeDraft({
          snapshot: makeSnapshot([EXP_A]),
          selected_order: ["exp-a"],
        }),
      ),
    );
  });

  it("emits cv_text events when the owner types in the saved-text area", () => {
    const { readEvents } = renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
      }),
    );
    fireEvent.change(screen.getByLabelText("CV text"), {
      target: { value: "Manual line" },
    });
    expect(readEvents()).toEqual([{ kind: "cv_text", value: "Manual line" }]);
  });

  it("blocks accepting an over-limit proposal with an explanation", () => {
    const longLine = "z".repeat(5000);
    renderEditor(
      makeDraft({
        snapshot: makeSnapshot([
          makeFact({ fact_id: "exp-l", role: "R", cv_line: longLine }),
        ]),
        selected_order: ["exp-l"],
      }),
    );
    expect(screen.getByRole("alert")).toHaveTextContent(/per-document limit is 5000/);
    expect(
      screen.getByRole("button", { name: "Accept proposal as CV text" }),
    ).toBeDisabled();
  });

  it("offers a manual path with no snapshot and never fabricates a proposal", () => {
    const { readEvents } = renderEditor(makeDraft());
    expect(
      screen.getByText(/No profile evidence has been captured/),
    ).toBeInTheDocument();
    expect(screen.getByText("Nothing selected yet.")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Accept proposal as CV text" }),
    ).toBeDisabled();
    fireEvent.change(screen.getByLabelText("CV text"), {
      target: { value: "Hand-written CV." },
    });
    expect(readEvents()).toEqual([{ kind: "cv_text", value: "Hand-written CV." }]);
  });

  it("disables all editing controls when disabled", () => {
    renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
      }),
      { disabled: true },
    );
    expect(
      screen.getByRole("checkbox", { name: /Include Backend Engineer/ }),
    ).toBeDisabled();
    expect(screen.getByRole("button", { name: "Edit" })).toBeDisabled();
    expect(screen.getByLabelText("CV text")).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Accept proposal as CV text" }),
    ).toBeDisabled();
  });

  it("marks a frozen draft read-only with an explicit notice", () => {
    renderEditor(
      makeDraft({
        snapshot: makeSnapshot([EXP_A]),
        selected_order: ["exp-a"],
        cv_text: "Frozen text.",
        frozen: true,
      }),
    );
    expect(screen.getByText(/frozen submitted document/)).toBeInTheDocument();
    expect(screen.getByLabelText("CV text")).toBeDisabled();
  });

  it("calls onPreview from the preview button", () => {
    const onPreview = vi.fn();
    renderEditor(makeDraft(), { onPreview });
    fireEvent.click(screen.getByRole("button", { name: "Preview CV" }));
    expect(onPreview).toHaveBeenCalledTimes(1);
  });
});
