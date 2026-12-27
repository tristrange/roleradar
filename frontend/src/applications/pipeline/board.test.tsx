/**
 * Task 08 — Applications board tests. Synthetic data only, built from the
 * frozen contracts; no HTTP (all callbacks are vitest doubles).
 *
 * Covers: newest-activity ordering with stable ties, filter pills with
 * accurate totals, archive filters, no-match filters, paging display,
 * loading/error/empty states, long titles, missing metadata, unlinked
 * fallback labels (never previous provider data), two records for one merged
 * role, conflict attention, due dates vs updated dates, keyboard open,
 * accessible delete with consequence warning, and focus return.
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  ApplicationBoardProps,
  ApplicationListItem,
} from "../contracts";
import { ApplicationBoard } from "./ApplicationBoard";

function makeItem(
  overrides: Partial<ApplicationListItem> & { id: number },
): ApplicationListItem {
  return {
    revision: 1,
    status: "preparing",
    status_updated_at: "2026-12-21T09:30:00Z",
    identity_state: "resolved",
    current_title: "Backend Engineer",
    current_employer: "Example ApS",
    has_draft: true,
    progress: "cv",
    notes_present: false,
    reminder_date: null,
    updated_at: "2026-12-21T10:05:00Z",
    ...overrides,
  };
}

function makeProps(
  overrides: Partial<ApplicationBoardProps> = {},
): ApplicationBoardProps {
  return {
    items: [],
    counts: {},
    total: 0,
    loading: false,
    error: null,
    statusFilter: null,
    onFilterChange: vi.fn(),
    onOpen: vi.fn(),
    onDelete: vi.fn(),
    onLoadMore: vi.fn(),
    hasMore: false,
    ...overrides,
  };
}

function cardTitles(): string[] {
  const list = screen.getByRole("list");
  return within(list)
    .getAllByRole("listitem")
    .map((li) => li.querySelector(".rr-pipeline-card-title")?.textContent ?? "");
}

function filterGroup(): HTMLElement {
  return screen.getByRole("group", { name: "Filter by status" });
}

describe("ApplicationBoard ordering", () => {
  it("renders newest activity first with deterministic ties", () => {
    const items = [
      makeItem({ id: 1, current_title: "Oldest", updated_at: "2026-12-20T08:00:00Z" }),
      makeItem({ id: 2, current_title: "Tie low id", updated_at: "2026-12-22T14:00:00Z" }),
      makeItem({ id: 3, current_title: "Tie high id", updated_at: "2026-12-22T14:00:00Z" }),
      makeItem({ id: 4, current_title: "Newest", updated_at: "2026-12-23T09:00:00Z" }),
    ];
    render(<ApplicationBoard {...makeProps({ items, total: 4 })} />);
    // updated_at desc; the 2026-12-22 tie breaks by private ID descending.
    expect(cardTitles()).toEqual(["Newest", "Tie high id", "Tie low id", "Oldest"]);
  });

  it("keeps two records separate even when both resolve to one merged role", () => {
    const items = [
      makeItem({ id: 11, current_title: "Backend Engineer", current_employer: "Example ApS" }),
      makeItem({ id: 12, current_title: "Backend Engineer", current_employer: "Example ApS" }),
    ];
    render(<ApplicationBoard {...makeProps({ items, total: 2 })} />);
    expect(screen.getByTestId("application-card-11")).toBeInTheDocument();
    expect(screen.getByTestId("application-card-12")).toBeInTheDocument();
    expect(cardTitles()).toEqual(["Backend Engineer", "Backend Engineer"]);
  });
});

describe("ApplicationBoard filters and totals", () => {
  it("shows accurate counts on filter pills and reports filter changes", async () => {
    const user = userEvent.setup();
    const onFilterChange = vi.fn();
    const items = [makeItem({ id: 1 })];
    render(
      <ApplicationBoard
        {...makeProps({
          items,
          total: 4,
          counts: { preparing: 2, applied: 1, interview: 1 },
          onFilterChange,
        })}
      />,
    );
    const filters = within(filterGroup());
    const all = filters.getByRole("button", { name: /All/ });
    expect(all).toHaveTextContent("All 4");
    expect(filters.getByRole("button", { name: /Preparing/ })).toHaveTextContent("Preparing 2");
    expect(filters.getByRole("button", { name: /Applied/ })).toHaveTextContent("Applied 1");
    expect(filters.getByRole("button", { name: /Interview/ })).toHaveTextContent("Interview 1");
    // Zero-count statuses are hidden until selected.
    expect(filters.queryByRole("button", { name: /Offer/ })).not.toBeInTheDocument();

    await user.click(filters.getByRole("button", { name: /Applied/ }));
    expect(onFilterChange).toHaveBeenCalledWith("applied");
    await user.click(all);
    expect(onFilterChange).toHaveBeenCalledWith(null);
  });

  it("offers archive filters (rejected, withdrawn) when they hold records", async () => {
    const user = userEvent.setup();
    const onFilterChange = vi.fn();
    render(
      <ApplicationBoard
        {...makeProps({
          items: [makeItem({ id: 1, status: "withdrawn" })],
          total: 3,
          counts: { rejected: 1, withdrawn: 2 },
          onFilterChange,
        })}
      />,
    );
    const filters = within(filterGroup());
    await user.click(filters.getByRole("button", { name: /Rejected/ }));
    expect(onFilterChange).toHaveBeenCalledWith("rejected");
    await user.click(filters.getByRole("button", { name: /Withdrawn/ }));
    expect(onFilterChange).toHaveBeenCalledWith("withdrawn");
  });

  it("keeps the active filter visible at zero count and offers a way back", async () => {
    const user = userEvent.setup();
    const onFilterChange = vi.fn();
    render(
      <ApplicationBoard
        {...makeProps({
          items: [],
          total: 2,
          counts: { preparing: 2 },
          statusFilter: "offer",
          onFilterChange,
        })}
      />,
    );
    const filters = within(filterGroup());
    const offerPill = filters.getByRole("button", { name: /Offer/ });
    expect(offerPill).toHaveTextContent("Offer 0");
    expect(offerPill).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/No applications match the “Offer” filter/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show all applications" }));
    expect(onFilterChange).toHaveBeenCalledWith(null);
  });

  it("marks the active filter as pressed", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          items: [makeItem({ id: 1, status: "applied" })],
          total: 1,
          counts: { applied: 1 },
          statusFilter: "applied",
        })}
      />,
    );
    const filters = within(filterGroup());
    expect(filters.getByRole("button", { name: /Applied/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(filters.getByRole("button", { name: /All/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });
});

describe("ApplicationBoard paging", () => {
  it("shows accurate totals and a load-more control while hasMore holds", async () => {
    const user = userEvent.setup();
    const onLoadMore = vi.fn();
    const items = [makeItem({ id: 1 }), makeItem({ id: 2 })];
    render(
      <ApplicationBoard
        {...makeProps({ items, total: 5, hasMore: true, onLoadMore })}
      />,
    );
    expect(screen.getByText("Showing 2 of 5")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Load more" }));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it("hides load more when the page is complete", () => {
    render(
      <ApplicationBoard
        {...makeProps({ items: [makeItem({ id: 1 })], total: 1, hasMore: false })}
      />,
    );
    expect(screen.getByText("Showing 1 of 1")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  it("keeps the list visible and disables the button while loading more", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          items: [makeItem({ id: 1 })],
          total: 3,
          hasMore: true,
          loading: true,
        })}
      />,
    );
    expect(screen.getByTestId("application-card-1")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Loading…" })).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("Loading more applications…");
  });
});

describe("ApplicationBoard states", () => {
  it("shows a loading state before the first page arrives", () => {
    render(<ApplicationBoard {...makeProps({ loading: true })} />);
    expect(screen.getByRole("status")).toHaveTextContent("Loading applications…");
  });

  it("shows a full error state when the first page fails", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          error: { error: "unavailable", message: "the service is unavailable; retry shortly" },
        })}
      />,
    );
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Applications could not be loaded.");
    expect(alert).toHaveTextContent("the service is unavailable; retry shortly");
  });

  it("shows an error banner above the list when a later page fails", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          items: [makeItem({ id: 1 })],
          total: 1,
          error: { error: "writer_busy", message: "another writer holds the lock; retry shortly" },
        })}
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      "another writer holds the lock; retry shortly",
    );
    expect(screen.getByTestId("application-card-1")).toBeInTheDocument();
  });

  it("shows a genuine empty state without a filter", () => {
    render(<ApplicationBoard {...makeProps()} />);
    expect(screen.getByText("No applications yet.")).toBeInTheDocument();
    expect(
      screen.getByText("Applications you prepare from a retained role appear here."),
    ).toBeInTheDocument();
  });

  it("summarizes counts in the header", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          items: [makeItem({ id: 1 })],
          total: 3,
          counts: { preparing: 2, applied: 1 },
        })}
      />,
    );
    expect(screen.getByText("2 preparing · 1 applied")).toBeInTheDocument();
  });
});

describe("ApplicationBoard cards", () => {
  it("renders long titles in full", () => {
    const longTitle =
      "Senior Backend Engineer, Payments Infrastructure and Developer Experience Platforms (Copenhagen Hybrid)";
    render(
      <ApplicationBoard
        {...makeProps({
          items: [makeItem({ id: 1, current_title: longTitle })],
          total: 1,
        })}
      />,
    );
    const title = screen.getByText(longTitle);
    expect(title).toBeInTheDocument();
    expect(title).toHaveClass("rr-pipeline-card-title");
  });

  it("labels fallback records by private application ID", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          items: [
            makeItem({
              id: 102,
              identity_state: "unlinked",
              current_title: null,
              current_employer: null,
            }),
          ],
          total: 1,
        })}
      />,
    );
    const card = screen.getByTestId("application-card-102");
    expect(within(card).getByText("Application #102")).toBeInTheDocument();
    expect(within(card).getByText("No linked listing")).toBeInTheDocument();
  });

  it("never displays previous provider data on unlinked cards", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          items: [
            makeItem({
              id: 102,
              identity_state: "unlinked",
              current_title: null,
              current_employer: null,
              has_draft: true,
              progress: "apply",
              notes_present: true,
            }),
            makeItem({
              id: 103,
              identity_state: "missing",
              current_title: null,
              current_employer: null,
            }),
            makeItem({
              id: 104,
              identity_state: "unavailable",
              current_title: null,
              current_employer: null,
            }),
          ],
          total: 3,
        })}
      />,
    );
    for (const id of [102, 103, 104]) {
      const card = screen.getByTestId(`application-card-${id}`);
      expect(card.textContent).not.toMatch(/https?:/);
      expect(card.textContent).toContain(`Application #${id}`);
      expect(within(card).queryByText("Example ApS")).not.toBeInTheDocument();
      expect(within(card).queryByText("Backend Engineer")).not.toBeInTheDocument();
    }
    expect(screen.getByText("Listing missing")).toBeInTheDocument();
    expect(screen.getByText("Withheld")).toBeInTheDocument();
  });

  it("flags conflict records for explicit selection", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          items: [makeItem({ id: 105, identity_state: "conflict" })],
          total: 1,
        })}
      />,
    );
    expect(screen.getByText("Choose record explicitly")).toBeInTheDocument();
  });

  it("shows the reminder due date when present, else the updated date", () => {
    render(
      <ApplicationBoard
        {...makeProps({
          items: [
            makeItem({ id: 1, reminder_date: "2027-01-15", updated_at: "2026-12-21T10:05:00Z" }),
            makeItem({ id: 2, reminder_date: null, updated_at: "2026-12-20T08:00:00Z" }),
          ],
          total: 2,
        })}
      />,
    );
    const withReminder = screen.getByTestId("application-card-1");
    expect(within(withReminder).getByText("15 Jan 2027")).toBeInTheDocument();
    expect(within(withReminder).getByText("Reminder due")).toBeInTheDocument();
    const withoutReminder = screen.getByTestId("application-card-2");
    expect(within(withoutReminder).getByText("Updated 20 Dec 2026")).toBeInTheDocument();
  });

  it("opens a record from the card via mouse and keyboard", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(
      <ApplicationBoard
        {...makeProps({ items: [makeItem({ id: 101 })], total: 1, onOpen })}
      />,
    );
    const card = screen.getByTestId("application-card-101");
    const mainButton = within(card).getByRole("button", { name: /Backend Engineer/ });
    await user.click(mainButton);
    expect(onOpen).toHaveBeenCalledWith(101);

    mainButton.focus();
    await user.keyboard("{Enter}");
    expect(onOpen).toHaveBeenCalledTimes(2);
    expect(onOpen).toHaveBeenLastCalledWith(101);
  });
});

describe("ApplicationBoard delete confirmation", () => {
  it("warns about the consequence and only deletes on explicit confirm", async () => {
    const user = userEvent.setup();
    const onDelete = vi.fn();
    render(
      <ApplicationBoard
        {...makeProps({ items: [makeItem({ id: 101 })], total: 1, onDelete })}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Delete application #101" }));

    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("Delete application #101?");
    expect(dialog).toHaveTextContent("permanently removes the application record");
    expect(dialog).toHaveTextContent("This cannot be undone.");
    expect(onDelete).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Keep application" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(onDelete).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Delete application #101" }));
    await user.click(screen.getByRole("button", { name: "Delete permanently" }));
    expect(onDelete).toHaveBeenCalledTimes(1);
    expect(onDelete).toHaveBeenCalledWith(101);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("moves focus to the safe action, traps Tab, and returns focus on Escape", async () => {
    const user = userEvent.setup();
    render(
      <ApplicationBoard
        {...makeProps({ items: [makeItem({ id: 101 })], total: 1 })}
      />,
    );
    const deleteButton = screen.getByRole("button", { name: "Delete application #101" });
    deleteButton.focus();
    await user.keyboard("{Enter}");

    const dialog = screen.getByRole("alertdialog");
    const cancel = within(dialog).getByRole("button", { name: "Keep application" });
    const confirm = within(dialog).getByRole("button", { name: "Delete permanently" });
    expect(cancel).toHaveFocus();

    // Tab cycles inside the dialog.
    await user.keyboard("{Tab}");
    expect(confirm).toHaveFocus();
    await user.keyboard("{Tab}");
    expect(cancel).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(deleteButton).toHaveFocus();
  });

  it("keeps focus stable across parent re-renders while the dialog is open", async () => {
    const user = userEvent.setup();
    const props = makeProps({ items: [makeItem({ id: 101 })], total: 1 });
    const { rerender } = render(<ApplicationBoard {...props} />);
    const deleteButton = screen.getByRole("button", { name: "Delete application #101" });
    await user.click(deleteButton);

    const dialog = screen.getByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", { name: "Delete permanently" });
    await user.keyboard("{Tab}"); // move to the confirm action
    expect(confirm).toHaveFocus();

    // A parent re-render (new callback identities, new items array) must not
    // re-steal focus or break focus restoration.
    rerender(<ApplicationBoard {...makeProps({ items: [makeItem({ id: 101 })], total: 1 })} />);
    expect(confirm).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(deleteButton).toHaveFocus();
  });
});
