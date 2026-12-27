/**
 * Task 08 — Application tracker tests. Synthetic data only, built from the
 * frozen contracts and fixtures; no HTTP (all callbacks are vitest doubles).
 *
 * Covers: role-context header, unlinked private-ID labeling with tracking
 * still usable, history order and displayed dates, first-submission
 * confirmation, submitted lock (no regression to preparing), corrections
 * (cancellation, reopening), transition errors, notes commit/recoverability
 * on stale revision, reminder commits, read-only submitted documents via
 * callback, honest missing documents, conflict banner, keyboard and
 * destructive delete confirmation.
 */

import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  ApplicationDetail,
  ApplicationTrackerProps,
} from "../contracts";
import {
  APPLICATION_NORMAL,
  APPLICATION_UNLINKED,
  ERROR_STALE_REVISION,
} from "../fixtures";
import { ApplicationTracker } from "./ApplicationTracker";

function makeDetail(
  overrides: Partial<ApplicationDetail> = {},
): ApplicationDetail {
  return {
    ...APPLICATION_NORMAL,
    ...overrides,
  };
}

function makeProps(
  overrides: Partial<ApplicationTrackerProps> = {},
): ApplicationTrackerProps {
  return {
    application: makeDetail(),
    onTransition: vi.fn(),
    onEditNotes: vi.fn(),
    onEditReminder: vi.fn(),
    onDelete: vi.fn(),
    onViewDocument: vi.fn(),
    transitionError: null,
    ...overrides,
  };
}

function statusSelect(): HTMLSelectElement {
  return screen.getByLabelText("Update status") as HTMLSelectElement;
}

describe("ApplicationTracker header and role context", () => {
  it("consumes role_context for the header", () => {
    render(<ApplicationTracker {...makeProps()} />);
    expect(
      screen.getByRole("heading", { name: "Backend Engineer" }),
    ).toBeInTheDocument();
    const subtitle = document.querySelector(".rr-pipeline-tracker-subtitle");
    expect(subtitle).toHaveTextContent("Example ApS · Hybrid");
  });

  it("falls back to the private application ID when the title is missing", () => {
    render(
      <ApplicationTracker
        {...makeProps({
          application: makeDetail({
            role_context: { ...APPLICATION_NORMAL.role_context!, title: null },
          }),
        })}
      />,
    );
    expect(
      screen.getByRole("heading", { name: "Application #101" }),
    ).toBeInTheDocument();
  });

  it("labels unlinked records by private ID and never shows provider data", () => {
    render(
      <ApplicationTracker
        {...makeProps({ application: APPLICATION_UNLINKED })}
      />,
    );
    expect(
      screen.getByRole("heading", { name: "Application #102" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/no longer linked to a listing/)).toBeInTheDocument();
    expect(screen.getByText(/Local record:/)).toHaveTextContent("Application #102");
    // No role details, no links, no previous provider title anywhere.
    expect(screen.queryByText(/View listing/)).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/https?:\/\//);
  });

  it("keeps tracking fully usable without current role context", () => {
    render(
      <ApplicationTracker
        {...makeProps({ application: APPLICATION_UNLINKED })}
      />,
    );
    // Status corrections, history, notes and reminder all remain available.
    expect(statusSelect()).toBeEnabled();
    expect(screen.getByText("History")).toBeInTheDocument();
    expect(screen.getByLabelText(/Notes · excluded from exports/)).toBeEnabled();
    expect(screen.getByLabelText("Reminder date")).toBeEnabled();
  });

  it("shows a conflict banner while keeping records separate", () => {
    render(
      <ApplicationTracker
        {...makeProps({
          application: makeDetail({
            identity: {
              ...APPLICATION_NORMAL.identity,
              state: "conflict",
              reason: "several applications now resolve to this target",
            },
          }),
        })}
      />,
    );
    expect(
      screen.getByText(/Several applications resolve to this role/),
    ).toBeInTheDocument();
    expect(screen.getByText(/this is application #101/)).toBeInTheDocument();
  });

  it("renders occurrence attribution with safe links only", () => {
    render(<ApplicationTracker {...makeProps()} />);
    expect(screen.getByText("Freehire")).toBeInTheDocument();
    const listing = screen.getByRole("link", { name: /View listing/ });
    expect(listing).toHaveAttribute("href", "https://freehire.example/jobs/synth-1");
    const apply = screen.getByRole("link", { name: /Apply page/ });
    expect(apply).toHaveAttribute("href", "https://freehire.example/apply/synth-1");
  });
});

describe("ApplicationTracker history and dates", () => {
  it("renders history newest first with deterministic UTC dates", () => {
    render(
      <ApplicationTracker
        {...makeProps({
          application: makeDetail({
            status: "interview",
            history: [
              {
                from_status: null,
                to_status: "preparing",
                recorded_at: "2026-12-21T09:30:00Z",
              },
              {
                from_status: "preparing",
                to_status: "applied",
                recorded_at: "2026-12-22T14:00:00Z",
              },
              {
                from_status: "applied",
                to_status: "interview",
                recorded_at: "2026-12-24T10:15:00Z",
              },
            ],
          }),
        })}
      />,
    );
    const items = screen.getByRole("list", { name: "Status history" });
    const rows = within(items).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("Applied → Interview");
    expect(rows[0]).toHaveTextContent("24 Dec 2026");
    expect(rows[1]).toHaveTextContent("Preparing → Applied");
    expect(rows[1]).toHaveTextContent("22 Dec 2026");
    expect(rows[2]).toHaveTextContent("Preparing");
    expect(rows[2]).toHaveTextContent("21 Dec 2026");
    // Full UTC stamp stays available on hover.
    expect(rows[0].querySelector("time")).toHaveAttribute(
      "title",
      "2026-12-24 10:15 UTC",
    );
  });

  it("shows an honest empty history", () => {
    render(
      <ApplicationTracker
        {...makeProps({ application: makeDetail({ history: [] }) })}
      />,
    );
    expect(screen.getByText("No status events recorded yet.")).toBeInTheDocument();
  });
});

describe("ApplicationTracker status transitions", () => {
  it("requires explicit confirmation for the first submission (preparing → applied)", async () => {
    const user = userEvent.setup();
    const onTransition = vi.fn();
    render(<ApplicationTracker {...makeProps({ onTransition })} />);

    await user.selectOptions(statusSelect(), "applied");
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("Mark as applied?");
    expect(dialog).toHaveTextContent("freeze as the submitted documents");
    expect(dialog).toHaveTextContent("never returns to an editable draft");
    expect(onTransition).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Keep preparing" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(onTransition).not.toHaveBeenCalled();

    await user.selectOptions(statusSelect(), "applied");
    await user.click(screen.getByRole("button", { name: "Mark as applied" }));
    expect(onTransition).toHaveBeenCalledTimes(1);
    expect(onTransition).toHaveBeenCalledWith("applied", true);
  });

  it("never offers a regression from a submitted status to preparing", () => {
    render(
      <ApplicationTracker
        {...makeProps({ application: APPLICATION_UNLINKED })}
      />,
    );
    const options = Array.from(statusSelect().options).map((option) => option.value);
    expect(options).toContain("interview");
    expect(options).toContain("offer");
    expect(options).toContain("rejected");
    expect(options).toContain("withdrawn");
    expect(options).not.toContain("preparing");
    expect(options).not.toContain("applied"); // current status is not re-offered
  });

  it("records a cancellation (applied → withdrawn) without a submission confirmation", async () => {
    const user = userEvent.setup();
    const onTransition = vi.fn();
    render(
      <ApplicationTracker
        {...makeProps({ application: APPLICATION_UNLINKED, onTransition })}
      />,
    );
    await user.selectOptions(statusSelect(), "withdrawn");
    expect(onTransition).toHaveBeenCalledWith("withdrawn", false);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("records a reopening (withdrawn → applied) as a plain correction", async () => {
    const user = userEvent.setup();
    const onTransition = vi.fn();
    render(
      <ApplicationTracker
        {...makeProps({
          application: makeDetail({ status: "withdrawn" }),
          onTransition,
        })}
      />,
    );
    await user.selectOptions(statusSelect(), "applied");
    expect(onTransition).toHaveBeenCalledWith("applied", false);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("surfaces transition errors, preserving the recoverable edit hint on stale revision", () => {
    render(
      <ApplicationTracker
        {...makeProps({ transitionError: ERROR_STALE_REVISION })}
      />,
    );
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "the record changed since it was read; refresh and retry",
    );
    expect(alert).toHaveTextContent("Your unsent notes edit is preserved");
  });
});

describe("ApplicationTracker notes and reminder", () => {
  it("commits notes on blur and maps an emptied field to null", async () => {
    const user = userEvent.setup();
    const onEditNotes = vi.fn();
    render(<ApplicationTracker {...makeProps({ onEditNotes })} />);
    const notes = screen.getByLabelText(/Notes · excluded from exports/);
    expect(notes).toHaveValue("Referred by a former colleague. Synthetic note.");

    await user.clear(notes);
    await user.type(notes, "Updated synthetic note.");
    await user.tab(); // blur commits
    expect(onEditNotes).toHaveBeenCalledWith("Updated synthetic note.");

    await user.clear(notes);
    await user.tab();
    expect(onEditNotes).toHaveBeenLastCalledWith(null);
  });

  it("does not commit unchanged notes on blur", async () => {
    const user = userEvent.setup();
    const onEditNotes = vi.fn();
    render(<ApplicationTracker {...makeProps({ onEditNotes })} />);
    const notes = screen.getByLabelText(/Notes · excluded from exports/);
    await user.click(notes);
    await user.tab();
    expect(onEditNotes).not.toHaveBeenCalled();
  });

  it("never clobbers an unsent notes edit when props repeat or change (stale-revision recoverability)", async () => {
    const user = userEvent.setup();
    const props = makeProps();
    const { rerender } = render(<ApplicationTracker {...props} />);
    const notes = screen.getByLabelText(/Notes · excluded from exports/);
    await user.clear(notes);
    await user.type(notes, "Unsent edit kept safe.");

    // Same props again (e.g. a failed save re-render): the edit survives.
    rerender(<ApplicationTracker {...makeProps()} />);
    expect(screen.getByLabelText(/Notes · excluded from exports/)).toHaveValue(
      "Unsent edit kept safe.",
    );

    // A different server value arrives while the edit is unsent: still kept.
    rerender(
      <ApplicationTracker
        {...makeProps({
          application: makeDetail({ notes: "Server-side value." }),
          transitionError: ERROR_STALE_REVISION,
        })}
      />,
    );
    expect(screen.getByLabelText(/Notes · excluded from exports/)).toHaveValue(
      "Unsent edit kept safe.",
    );
  });

  it("adopts a new notes prop when the field is clean", () => {
    const props = makeProps();
    const { rerender } = render(<ApplicationTracker {...props} />);
    rerender(
      <ApplicationTracker
        {...makeProps({ application: makeDetail({ notes: "Fresh value." }) })}
      />,
    );
    expect(screen.getByLabelText(/Notes · excluded from exports/)).toHaveValue(
      "Fresh value.",
    );
  });

  it("commits reminder date changes and clears to null; states no notifications", () => {
    const onEditReminder = vi.fn();
    render(<ApplicationTracker {...makeProps({ onEditReminder })} />);
    const reminder = screen.getByLabelText("Reminder date");
    expect(reminder).toHaveValue("2027-01-15");

    fireEvent.change(reminder, { target: { value: "" } });
    expect(onEditReminder).toHaveBeenLastCalledWith(null);

    fireEvent.change(reminder, { target: { value: "2027-02-01" } });
    expect(onEditReminder).toHaveBeenLastCalledWith("2027-02-01");
    expect(screen.getByText(/date-only — no notifications/)).toBeInTheDocument();
  });
});

describe("ApplicationTracker documents", () => {
  it("exposes read-only submitted documents via callback when frozen", async () => {
    const user = userEvent.setup();
    const onViewDocument = vi.fn();
    render(
      <ApplicationTracker
        {...makeProps({ application: APPLICATION_UNLINKED, onViewDocument })}
      />,
    );
    expect(screen.getByText(/Submitted documents are read-only/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "View CV" }));
    expect(onViewDocument).toHaveBeenCalledWith("cv");
    await user.click(screen.getByRole("button", { name: "View Cover letter" }));
    expect(onViewDocument).toHaveBeenCalledWith("letter");
  });

  it("shows honest missingness for blank documents on a frozen record", () => {
    render(
      <ApplicationTracker
        {...makeProps({
          application: makeDetail({
            status: "applied",
            draft: {
              ...APPLICATION_NORMAL.draft!,
              frozen: true,
              cv_text: null,
              letter_text: "   ",
            },
          }),
        })}
      />,
    );
    const missing = screen.getAllByText("Not included in the submission");
    expect(missing).toHaveLength(2);
    expect(screen.queryByRole("button", { name: /View CV/ })).not.toBeInTheDocument();
  });

  it("marks draft documents as previewable, not read-only, while preparing", async () => {
    const user = userEvent.setup();
    const onViewDocument = vi.fn();
    render(<ApplicationTracker {...makeProps({ onViewDocument })} />);
    expect(screen.queryByText(/Submitted documents are read-only/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Preview CV" }));
    expect(onViewDocument).toHaveBeenCalledWith("cv");
  });

  it("shows 'Not added yet' for missing documents while preparing", () => {
    render(
      <ApplicationTracker
        {...makeProps({
          application: makeDetail({
            draft: { ...APPLICATION_NORMAL.draft!, cv_text: null, letter_text: null },
          }),
        })}
      />,
    );
    expect(screen.getAllByText("Not added yet")).toHaveLength(2);
  });

  it("handles a missing draft honestly", () => {
    render(
      <ApplicationTracker
        {...makeProps({ application: makeDetail({ draft: null }) })}
      />,
    );
    expect(screen.getAllByText("Not added yet")).toHaveLength(2);
  });
});

describe("ApplicationTracker delete confirmation", () => {
  it("warns about the consequence and only deletes on explicit confirm", async () => {
    const user = userEvent.setup();
    const onDelete = vi.fn();
    render(<ApplicationTracker {...makeProps({ onDelete })} />);

    await user.click(screen.getByRole("button", { name: /Delete application/ }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("Delete application #101?");
    expect(dialog).toHaveTextContent("permanently removes the application record");
    expect(dialog).toHaveTextContent("This cannot be undone.");
    expect(onDelete).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Keep application" }));
    expect(onDelete).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: /Delete application/ }));
    await user.click(screen.getByRole("button", { name: "Delete permanently" }));
    expect(onDelete).toHaveBeenCalledTimes(1);
  });

  it("closes the submit confirmation with Escape and returns focus", async () => {
    const user = userEvent.setup();
    render(<ApplicationTracker {...makeProps()} />);
    const select = statusSelect();
    select.focus();
    await user.selectOptions(select, "applied");
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByRole("button", { name: "Keep preparing" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(select).toHaveFocus();
  });
});
