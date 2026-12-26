/**
 * Task 10 — LetterEditor interaction tests: deliberate scaffold generation,
 * stale-letter keep/regenerate resolution, manual-text preservation, limits.
 * Synthetic data only.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { DraftChangeEvent } from "../contracts";
import { buildLetterScaffold } from "./drafting";
import { LetterEditor } from "./LetterEditor";
import { DraftHarness, makeDraft, makeFact, makeSnapshot } from "./harness";

const EXP_A = makeFact({
  fact_id: "exp-a",
  kind: "experience",
  role: "Backend Engineer",
  organization: "Example ApS",
  cv_line: "Built and operated Python backend services.",
});

const SKILL_A = makeFact({ fact_id: "skill-a", kind: "skill", skill: "Python" });

function renderEditor(
  initialDraft: ReturnType<typeof makeDraft>,
  options: {
    disabled?: boolean;
    stale?: boolean;
    onPreview?: () => void;
    onResolveStale?: (keep: boolean) => void;
  } = {},
) {
  const onPreview = options.onPreview ?? vi.fn();
  const onResolveStale = options.onResolveStale ?? vi.fn();
  render(
    <DraftHarness initialDraft={initialDraft}>
      {({ draft, events, onChange }) => (
        <>
          <LetterEditor
            draft={draft}
            disabled={options.disabled ?? false}
            onChange={onChange}
            onPreview={onPreview}
            stale={options.stale ?? draft.letter_stale}
            onResolveStale={onResolveStale}
          />
          <output data-testid="events">{JSON.stringify(events)}</output>
        </>
      )}
    </DraftHarness>,
  );
  const readEvents = (): DraftChangeEvent[] =>
    JSON.parse(screen.getByTestId("events").textContent ?? "[]") as DraftChangeEvent[];
  return { onPreview, onResolveStale, readEvents };
}

const SELECTION = makeDraft({
  snapshot: makeSnapshot([EXP_A, SKILL_A], { display_name: "Ada Example" }),
  selected_order: ["exp-a", "skill-a"],
});

describe("LetterEditor", () => {
  it("emits letter_text events as the owner types", () => {
    const { readEvents } = renderEditor(SELECTION);
    fireEvent.change(screen.getByLabelText("Letter text"), {
      target: { value: "Dear team,\n\nMy letter." },
    });
    expect(readEvents()).toEqual([
      { kind: "letter_text", value: "Dear team,\n\nMy letter." },
    ]);
    expect(screen.getByLabelText("Letter text")).toHaveValue("Dear team,\n\nMy letter.");
  });

  it("builds a scaffold only on deliberate action, grounded in selected facts", () => {
    const { readEvents } = renderEditor(SELECTION);
    expect(readEvents()).toEqual([]);
    fireEvent.click(
      screen.getByRole("button", { name: "Build scaffold from selected facts" }),
    );
    const events = readEvents();
    expect(events).toHaveLength(1);
    expect(events[0]).toEqual({
      kind: "letter_text",
      value: buildLetterScaffold(SELECTION, ""),
    });
    const value = (events[0] as { value: string }).value;
    expect(value).toContain("Dear Hiring Team,");
    expect(value).toContain(
      "Backend Engineer at Example ApS: Built and operated Python backend services.",
    );
    expect(value).toContain("Kind regards,\nAda Example");
    expect(screen.getByLabelText("Letter text")).toHaveValue(value);
  });

  it("uses the owner-entered salutation in the scaffold", () => {
    const { readEvents } = renderEditor(SELECTION);
    fireEvent.change(screen.getByLabelText(/Salutation/), {
      target: { value: "Dear Example ApS team," },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Build scaffold from selected facts" }),
    );
    const events = readEvents();
    expect((events[0] as { value: string }).value.startsWith("Dear Example ApS team,")).toBe(
      true,
    );
  });

  it("labels scaffold generation as an explicit replace when text exists", () => {
    renderEditor({ ...SELECTION, letter_text: "My own words." });
    expect(
      screen.getByRole("button", { name: "Replace current letter with scaffold" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/replaces the current letter text/)).toBeInTheDocument();
    // The existing text is untouched until the button is pressed.
    expect(screen.getByLabelText("Letter text")).toHaveValue("My own words.");
  });

  it("shows the stale warning and keeps the current letter on explicit keep", () => {
    const onResolveStale = vi.fn();
    const { readEvents } = renderEditor(
      { ...SELECTION, letter_text: "My edited letter." },
      { stale: true, onResolveStale },
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      /changed after this letter was last saved/,
    );
    fireEvent.click(screen.getByRole("button", { name: "Keep current letter" }));
    expect(onResolveStale).toHaveBeenCalledWith(true);
    // No text event: the manual text is preserved untouched.
    expect(readEvents()).toEqual([]);
    expect(screen.getByLabelText("Letter text")).toHaveValue("My edited letter.");
  });

  it("regenerates only on deliberate action: emits new text + resolves stale", () => {
    const onResolveStale = vi.fn();
    const { readEvents } = renderEditor(
      { ...SELECTION, letter_text: "My edited letter." },
      { stale: true, onResolveStale },
    );
    fireEvent.click(
      screen.getByRole("button", {
        name: "Regenerate from selection (replaces current text)",
      }),
    );
    expect(onResolveStale).toHaveBeenCalledWith(false);
    const events = readEvents();
    expect(events).toEqual([
      { kind: "letter_text", value: buildLetterScaffold(SELECTION, "") },
    ]);
    expect(screen.getByLabelText("Letter text")).toHaveValue(
      buildLetterScaffold(SELECTION, ""),
    );
  });

  it("preserves manual text when the stale flag changes without an action", () => {
    const onResolveStale = vi.fn();
    const { rerender } = render(
      <LetterEditor
        draft={{ ...SELECTION, letter_text: "Manual text stays." }}
        disabled={false}
        onChange={vi.fn()}
        onPreview={vi.fn()}
        stale={false}
        onResolveStale={onResolveStale}
      />,
    );
    rerender(
      <LetterEditor
        draft={{ ...SELECTION, letter_text: "Manual text stays." }}
        disabled={false}
        onChange={vi.fn()}
        onPreview={vi.fn()}
        stale={true}
        onResolveStale={onResolveStale}
      />,
    );
    expect(screen.getByLabelText("Letter text")).toHaveValue("Manual text stays.");
    expect(onResolveStale).not.toHaveBeenCalled();
  });

  it("warns when the text exceeds the per-document limit", () => {
    renderEditor({ ...SELECTION, letter_text: "w".repeat(5001) });
    expect(screen.getByRole("alert")).toHaveTextContent(/over the limit/);
  });

  it("is read-only when disabled or frozen", () => {
    renderEditor(
      { ...SELECTION, letter_text: "Frozen letter.", frozen: true },
      { disabled: true, stale: true },
    );
    expect(screen.getByLabelText("Letter text")).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "Keep current letter" }),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/frozen submitted document/)).toBeInTheDocument();
  });

  it("calls onPreview from the preview button", () => {
    const onPreview = vi.fn();
    renderEditor(SELECTION, { onPreview });
    fireEvent.click(screen.getByRole("button", { name: "Preview letter" }));
    expect(onPreview).toHaveBeenCalledTimes(1);
  });
});
