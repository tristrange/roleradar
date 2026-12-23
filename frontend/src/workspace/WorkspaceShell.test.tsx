import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Appearance, Destination } from "../types";
import { WorkspaceShell } from "./WorkspaceShell";
import type { WorkspaceShellProps } from "./WorkspaceShell";

/** Mock matchMedia so tests can drive the responsive breakpoints. */
interface MqlRecord {
  query: string;
  listeners: Set<(e: { matches: boolean; media: string }) => void>;
}

function installMatchMedia(initialWidth: number) {
  let width = initialWidth;
  const records: MqlRecord[] = [];

  const evalQuery = (query: string): boolean => {
    const minMatch = /min-width:\s*(\d+)px/.exec(query);
    const maxMatch = /max-width:\s*(\d+)px/.exec(query);
    if (minMatch) return width >= Number(minMatch[1]);
    if (maxMatch) return width <= Number(maxMatch[1]);
    return false;
  };

  const mql = (query: string) => {
    const record: MqlRecord = { query, listeners: new Set() };
    records.push(record);
    return {
      get matches() {
        return evalQuery(query);
      },
      media: query,
      addEventListener: (_: string, cb: (e: { matches: boolean; media: string }) => void) =>
        record.listeners.add(cb),
      removeEventListener: (_: string, cb: (e: { matches: boolean; media: string }) => void) =>
        record.listeners.delete(cb),
      addListener: (cb: (e: { matches: boolean; media: string }) => void) => record.listeners.add(cb),
      removeListener: (cb: (e: { matches: boolean; media: string }) => void) =>
        record.listeners.delete(cb),
      onchange: null,
      dispatchEvent: () => true,
    };
  };
  vi.stubGlobal("matchMedia", mql);

  return {
    resize(nextWidth: number) {
      width = nextWidth;
      for (const record of records) {
        const matches = evalQuery(record.query);
        for (const cb of record.listeners) {
          cb({ matches, media: record.query });
        }
      }
    },
  };
}

function makeProps(overrides: Partial<WorkspaceShellProps> = {}): WorkspaceShellProps {
  const params = new URLSearchParams(window.location.search);
  return {
    dest: "browse",
    hrefFor: (d: Destination) => {
      const p = new URLSearchParams(params);
      if (d === "browse") p.delete("dest");
      else p.set("dest", d);
      const qs = p.toString();
      return qs ? `/?${qs}` : "/";
    },
    onNavigate: vi.fn(),
    appearance: "system" as Appearance,
    onAppearanceChange: vi.fn(),
    children: null,
    ...overrides,
  };
}

function renderShell(props: Partial<WorkspaceShellProps> = {}) {
  return render(
    <WorkspaceShell {...makeProps(props)}>
      <p>Synthetic content</p>
    </WorkspaceShell>,
  );
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("desktop sidebar (>1150px)", () => {
  beforeEach(() => installMatchMedia(1440));

  it("renders the sidebar navigation with all destinations", () => {
    renderShell();
    const nav = screen.getByRole("navigation", { name: "Destinations" });
    expect(nav).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Browse" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "For You" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Saved" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live search" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Operations" })).toBeInTheDocument();
  });

  it("groups Browse and For You under a Discover label", () => {
    renderShell();
    expect(screen.getByText("Discover")).toBeInTheDocument();
  });

  it("marks the active destination with aria-current", () => {
    renderShell({ dest: "review" });
    expect(screen.getByRole("link", { name: "Saved" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Browse" })).not.toHaveAttribute("aria-current");
  });

  it("renders the appearance select", () => {
    renderShell({ appearance: "dark" });
    const select = screen.getByRole("combobox", { name: "Appearance" });
    expect(select).toHaveValue("dark");
  });

  it("does not render the phone masthead or bottom navigation", () => {
    renderShell();
    expect(screen.queryByRole("button", { name: "More destinations and settings" })).toBeNull();
    expect(document.querySelector(".rr-ws-bottomnav")).toBeNull();
  });

  it("does not render the tablet topbar", () => {
    renderShell();
    expect(document.querySelector(".rr-ws-topbar")).toBeNull();
  });
});

describe("tablet top bar (781–1150px)", () => {
  beforeEach(() => installMatchMedia(900));

  it("renders the topbar navigation with all destinations", () => {
    renderShell();
    expect(document.querySelector(".rr-ws-topbar")).not.toBeNull();
    expect(screen.getByRole("link", { name: "Browse" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "For You" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Saved" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live search" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Operations" })).toBeInTheDocument();
  });

  it("does not render the sidebar", () => {
    renderShell();
    expect(document.querySelector(".rr-ws-sidebar")).toBeNull();
  });

  it("does not render the phone masthead or bottom navigation", () => {
    renderShell();
    expect(document.querySelector(".rr-ws-masthead")).toBeNull();
    expect(document.querySelector(".rr-ws-bottomnav")).toBeNull();
  });
});

describe("phone (<=780px)", () => {
  beforeEach(() => installMatchMedia(390));

  it("renders the illustrated masthead and bottom navigation", () => {
    renderShell();
    expect(document.querySelector(".rr-ws-masthead")).not.toBeNull();
    expect(document.querySelector(".rr-ws-bottomnav")).not.toBeNull();
    expect(document.querySelector(".rr-ws-masthead-scene svg")).not.toBeNull();
  });

  it("bottom navigation exposes Discover, For You, Saved and More", () => {
    renderShell();
    const bottomnav = document.querySelector(".rr-ws-bottomnav");
    expect(bottomnav).not.toBeNull();
    expect(screen.getByRole("link", { name: "Discover" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "For You" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Saved" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "More" })).toBeInTheDocument();
  });

  it("does not render the sidebar or topbar", () => {
    renderShell();
    expect(document.querySelector(".rr-ws-sidebar")).toBeNull();
    expect(document.querySelector(".rr-ws-topbar")).toBeNull();
  });

  it("opens the More menu with Live search, Operations and Appearance", async () => {
    renderShell();
    const user = userEvent.setup();
    const moreButton = screen.getByRole("button", { name: "More" });
    expect(screen.queryByRole("menu")).toBeNull();
    await user.click(moreButton);
    expect(screen.getByRole("menu", { name: "More" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live search" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Operations" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Appearance" })).toBeInTheDocument();
  });

  it("closes the More menu on Escape and restores focus to the More button", async () => {
    renderShell();
    const user = userEvent.setup();
    const moreButton = screen.getByRole("button", { name: "More" });
    await user.click(moreButton);
    expect(screen.getByRole("menu")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(moreButton).toHaveFocus();
  });

  it("closes the More menu after navigating", async () => {
    const onNavigate = vi.fn();
    renderShell({ onNavigate });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Live search" }));
    expect(onNavigate).toHaveBeenCalledWith("live");
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("marks the More button as current when Live or Operations is active", () => {
    renderShell({ dest: "live" });
    const moreButton = screen.getByRole("button", { name: "More" });
    expect(moreButton).toHaveAttribute("aria-current", "page");
  });

  it("masthead More trigger toggles the menu closed (not treated as outside click)", async () => {
    renderShell();
    const user = userEvent.setup();
    const mastheadTrigger = screen.getByRole("button", { name: "More destinations and settings" });
    const bottomnavTrigger = screen.getByRole("button", { name: "More" });

    // Open via the bottom-nav trigger.
    await user.click(bottomnavTrigger);
    expect(screen.getByRole("menu", { name: "More" })).toBeInTheDocument();

    // Tapping the masthead trigger must close the menu (toggle), not be
    // treated as an outside click that closes-then-reopens.
    await user.click(mastheadTrigger);
    expect(screen.queryByRole("menu")).toBeNull();

    // Open via the masthead trigger, then tap it again to close.
    await user.click(mastheadTrigger);
    expect(screen.getByRole("menu", { name: "More" })).toBeInTheDocument();
    await user.click(mastheadTrigger);
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("Escape restores focus to the trigger that opened the menu", async () => {
    renderShell();
    const user = userEvent.setup();
    const mastheadTrigger = screen.getByRole("button", { name: "More destinations and settings" });
    const bottomnavTrigger = screen.getByRole("button", { name: "More" });

    // Open via masthead, Escape restores focus to masthead.
    await user.click(mastheadTrigger);
    expect(screen.getByRole("menu")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(mastheadTrigger).toHaveFocus();

    // Open via bottom-nav, Escape restores focus to bottom-nav.
    await user.click(bottomnavTrigger);
    expect(screen.getByRole("menu")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(bottomnavTrigger).toHaveFocus();
  });
});

describe("responsive switching", () => {
  it("switches from desktop sidebar to phone layout on resize", () => {
    const media = installMatchMedia(1440);
    renderShell();
    expect(document.querySelector(".rr-ws-sidebar")).not.toBeNull();
    expect(document.querySelector(".rr-ws-bottomnav")).toBeNull();

    act(() => {
      media.resize(390);
    });
    expect(document.querySelector(".rr-ws-sidebar")).toBeNull();
    expect(document.querySelector(".rr-ws-bottomnav")).not.toBeNull();
    expect(document.querySelector(".rr-ws-masthead")).not.toBeNull();
  });

  it("switches from phone to tablet topbar on resize", () => {
    const media = installMatchMedia(390);
    renderShell();
    expect(document.querySelector(".rr-ws-bottomnav")).not.toBeNull();
    expect(document.querySelector(".rr-ws-topbar")).toBeNull();

    act(() => {
      media.resize(900);
    });
    expect(document.querySelector(".rr-ws-bottomnav")).toBeNull();
    expect(document.querySelector(".rr-ws-topbar")).not.toBeNull();
    expect(document.querySelector(".rr-ws-sidebar")).toBeNull();
  });
});

describe("navigation behavior", () => {
  beforeEach(() => installMatchMedia(1440));

  it("calls onNavigate with the destination when a link is clicked", async () => {
    const onNavigate = vi.fn();
    renderShell({ onNavigate });
    const user = userEvent.setup();
    await user.click(screen.getByRole("link", { name: "Saved" }));
    expect(onNavigate).toHaveBeenCalledWith("review");
  });

  it("preserves query parameters in hrefs (deep links)", () => {
    window.history.replaceState(null, "", "/?view=local&q=synthetic&page=2");
    renderShell();
    const browseHref = screen.getByRole("link", { name: "Browse" }).getAttribute("href");
    const reviewHref = screen.getByRole("link", { name: "Saved" }).getAttribute("href");
    // Browse is the bare URL: dest is removed but other params remain.
    expect(browseHref).toContain("view=local");
    expect(browseHref).toContain("q=synthetic");
    expect(browseHref).not.toContain("dest=");
    // Review adds dest=review.
    expect(reviewHref).toContain("dest=review");
    expect(reviewHref).toContain("view=local");
  });

  it("renders a skip link for keyboard users", () => {
    renderShell();
    const skip = screen.getByRole("link", { name: "Skip to content" });
    expect(skip).toHaveAttribute("href", "#rr-ws-content");
  });

  it("calls onAppearanceChange when the appearance select changes", async () => {
    const onAppearanceChange = vi.fn();
    renderShell({ onAppearanceChange });
    const user = userEvent.setup();
    await user.selectOptions(screen.getByRole("combobox", { name: "Appearance" }), "dark");
    expect(onAppearanceChange).toHaveBeenCalledWith("dark");
  });
});

describe("detail pane integration point", () => {
  beforeEach(() => installMatchMedia(1440));

  it("does not render a detail pane in modal mode (default)", () => {
    renderShell({ detailPane: <p>Detail content</p> });
    expect(document.querySelector(".rr-ws-detail-pane")).toBeNull();
    expect(screen.queryByText("Detail content")).toBeNull();
  });

  it("renders the detail pane as a sibling of the list in panel mode", () => {
    renderShell({ detailMode: "panel", detailPane: <p>Detail content</p> });
    const pane = document.querySelector(".rr-ws-detail-pane");
    expect(pane).not.toBeNull();
    expect(screen.getByText("Detail content")).toBeInTheDocument();
    // The main area gets the split class.
    expect(document.querySelector(".rr-ws-main-split")).not.toBeNull();
    // The list content is still present and NOT inert.
    expect(screen.getByText("Synthetic content")).toBeInTheDocument();
    const content = document.querySelector(".rr-ws-content");
    expect(content?.closest("[inert]")).toBeNull();
  });

  it("does not render the detail pane on phone even in panel mode", () => {
    installMatchMedia(390);
    renderShell({ detailMode: "panel", detailPane: <p>Detail content</p> });
    expect(document.querySelector(".rr-ws-detail-pane")).toBeNull();
  });

  it("does not render the detail pane when detailPane is undefined in panel mode", () => {
    renderShell({ detailMode: "panel" });
    expect(document.querySelector(".rr-ws-detail-pane")).toBeNull();
    expect(document.querySelector(".rr-ws-main-split")).toBeNull();
  });
});
