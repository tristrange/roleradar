import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { NotesReminder } from "./NotesReminder";

/**
 * Task 11 — NotesReminder tests. Covers the shared save-contract event
 * emission, date-only validation, disabled state, external re-sync, failed-
 * save edit preservation and the private/excluded-from-exports labeling.
 * Synthetic data only; no storage is used.
 */

function setup(overrides: Partial<Parameters<typeof NotesReminder>[0]> = {}) {
  const onChange = vi.fn();
  const props = {
    notes: null as string | null,
    reminderDate: null as string | null,
    disabled: false,
    onChange,
    ...overrides,
  };
  const utils = render(<NotesReminder {...props} />);
  return { onChange, props, ...utils };
}

describe("NotesReminder", () => {
  it("renders the current notes and reminder date", () => {
    setup({ notes: "Referred by a colleague.", reminderDate: "2027-01-15" });
    expect(screen.getByLabelText("Private notes")).toHaveValue("Referred by a colleague.");
    expect(screen.getByLabelText(/Reminder date/)).toHaveValue("2027-01-15");
  });

  it("labels notes as private and excluded from exports, date as notification-free", () => {
    setup();
    expect(screen.getByText(/Excluded from the CV, letter and every export/)).toBeInTheDocument();
    expect(screen.getByText(/No notifications are sent/)).toBeInTheDocument();
  });

  it("emits notes change events and null when cleared", async () => {
    const user = userEvent.setup();
    const { onChange } = setup();
    const textarea = screen.getByLabelText("Private notes");
    await user.type(textarea, "hi");
    expect(onChange).toHaveBeenCalledWith({ kind: "notes", value: "h" });
    expect(onChange).toHaveBeenLastCalledWith({ kind: "notes", value: "hi" });
    await user.clear(textarea);
    expect(onChange).toHaveBeenLastCalledWith({ kind: "notes", value: null });
  });

  it("emits date-only reminder events and rejects malformed dates", () => {
    const { onChange } = setup();
    const input = screen.getByLabelText(/Reminder date/);
    fireEvent.change(input, { target: { value: "2027-01-15" } });
    expect(onChange).toHaveBeenCalledWith({ kind: "reminder_date", value: "2027-01-15" });
    fireEvent.change(input, { target: { value: "" } });
    expect(onChange).toHaveBeenLastCalledWith({ kind: "reminder_date", value: null });
    onChange.mockClear();
    fireEvent.change(input, { target: { value: "15/01/2027" } });
    fireEvent.change(input, { target: { value: "2027-1-5" } });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("disables both fields when disabled", () => {
    setup({ disabled: true });
    expect(screen.getByLabelText("Private notes")).toBeDisabled();
    expect(screen.getByLabelText(/Reminder date/)).toBeDisabled();
  });

  it("bounds notes to the shared MAX_TEXT limit", () => {
    setup();
    expect(screen.getByLabelText("Private notes")).toHaveAttribute("maxlength", "5000");
  });

  it("re-syncs from an external prop change", () => {
    const { rerender, props } = setup({ notes: "old" });
    rerender(<NotesReminder {...props} notes="new server value" />);
    expect(screen.getByLabelText("Private notes")).toHaveValue("new server value");
  });

  it("preserves unsent local edits when the prop has not changed (failed save)", async () => {
    const user = userEvent.setup();
    const { rerender, props } = setup({ notes: null });
    const textarea = screen.getByLabelText("Private notes");
    await user.type(textarea, "unsent draft");
    // Parent re-renders with the same (unchanged) prop after a failed save:
    rerender(<NotesReminder {...props} notes={null} />);
    expect(screen.getByLabelText("Private notes")).toHaveValue("unsent draft");
    // An actual external change still wins:
    rerender(<NotesReminder {...props} notes="server value" />);
    expect(screen.getByLabelText("Private notes")).toHaveValue("server value");
  });

  it("writes nothing to browser storage", async () => {
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByLabelText("Private notes"), "private");
    fireEvent.change(screen.getByLabelText(/Reminder date/), { target: { value: "2027-01-15" } });
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });
});
