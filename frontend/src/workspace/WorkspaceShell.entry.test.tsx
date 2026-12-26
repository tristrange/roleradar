import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Appearance, Destination } from "../types";
import { WorkspaceShell } from "./WorkspaceShell";
import type { WorkspaceShellProps } from "./WorkspaceShell";

/**
 * M07B task 07 — shell navigation for the application workspace destinations.
 * The Applications / Career profile items render ONLY while the host binds
 * the workspace (showApplicationNav); unbound, the shell is byte-identical
 * to the pre-M07B navigation (no dead controls).
 */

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

describe("unbound (showApplicationNav absent) — no dead controls", () => {
  beforeEach(() => installMatchMedia(1440));

  it("renders no Applications or Career profile items anywhere", () => {
    renderShell();
    expect(screen.queryByRole("link", { name: "Applications" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Career profile" })).toBeNull();
  });

  it("keeps the phone bottom navigation at four items", () => {
    installMatchMedia(390);
    renderShell();
    const bottomnav = document.querySelector(".rr-ws-bottomnav");
    expect(bottomnav).not.toBeNull();
    expect(bottomnav?.querySelectorAll("a, button")).toHaveLength(4);
    expect(screen.queryByRole("link", { name: "Applications" })).toBeNull();
  });
});

describe("bound desktop sidebar (>1150px)", () => {
  beforeEach(() => installMatchMedia(1440));

  it("renders Applications beside Saved and Career profile in the More group", () => {
    renderShell({ showApplicationNav: true });
    const nav = screen.getByRole("navigation", { name: "Destinations" });
    expect(screen.getByRole("link", { name: "Applications" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Career profile" })).toBeInTheDocument();
    // Existing destinations are preserved.
    for (const name of ["Browse", "For You", "Saved", "Live search", "Operations"]) {
      expect(within(nav).getByRole("link", { name })).toBeInTheDocument();
    }
  });

  it("marks Applications active with aria-current", () => {
    renderShell({ showApplicationNav: true, dest: "applications" });
    expect(screen.getByRole("link", { name: "Applications" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(screen.getByRole("link", { name: "Browse" })).not.toHaveAttribute("aria-current");
  });

  it("marks Career profile active with aria-current", () => {
    renderShell({ showApplicationNav: true, dest: "profile" });
    expect(screen.getByRole("link", { name: "Career profile" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("navigates to the workspace destinations through onNavigate", async () => {
    const onNavigate = vi.fn();
    renderShell({ showApplicationNav: true, onNavigate });
    const user = userEvent.setup();
    await user.click(screen.getByRole("link", { name: "Applications" }));
    expect(onNavigate).toHaveBeenCalledWith("applications");
    await user.click(screen.getByRole("link", { name: "Career profile" }));
    expect(onNavigate).toHaveBeenCalledWith("profile");
  });

  it("builds deep-link hrefs for the workspace destinations", () => {
    renderShell({ showApplicationNav: true });
    expect(screen.getByRole("link", { name: "Applications" }).getAttribute("href")).toContain(
      "dest=applications",
    );
    expect(screen.getByRole("link", { name: "Career profile" }).getAttribute("href")).toContain(
      "dest=profile",
    );
  });
});

describe("bound tablet top bar (781–1150px)", () => {
  beforeEach(() => installMatchMedia(900));

  it("renders all destinations including the workspace ones", () => {
    renderShell({ showApplicationNav: true });
    expect(document.querySelector(".rr-ws-topbar")).not.toBeNull();
    for (const name of [
      "Browse",
      "For You",
      "Saved",
      "Applications",
      "Career profile",
      "Live search",
      "Operations",
    ]) {
      expect(screen.getByRole("link", { name })).toBeInTheDocument();
    }
  });
});

describe("bound phone (<=780px)", () => {
  beforeEach(() => installMatchMedia(390));

  it("balances the bottom navigation at five items with Applications", () => {
    renderShell({ showApplicationNav: true });
    const bottomnav = document.querySelector(".rr-ws-bottomnav");
    expect(bottomnav).not.toBeNull();
    expect(bottomnav?.querySelectorAll("a, button")).toHaveLength(5);
    expect(screen.getByRole("link", { name: "Discover" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "For You" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Saved" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Applications" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "More" })).toBeInTheDocument();
  });

  it("places Career profile in the More menu with Live search and Operations", async () => {
    renderShell({ showApplicationNav: true });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "More" }));
    const menu = screen.getByRole("menu", { name: "More" });
    expect(menu).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Career profile" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live search" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Operations" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Appearance" })).toBeInTheDocument();
  });

  it("marks the More trigger current when Career profile is active", () => {
    renderShell({ showApplicationNav: true, dest: "profile" });
    expect(screen.getByRole("button", { name: "More" })).toHaveAttribute("aria-current", "page");
  });

  it("does not mark the More trigger current when Applications is active", () => {
    renderShell({ showApplicationNav: true, dest: "applications" });
    expect(screen.getByRole("button", { name: "More" })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("link", { name: "Applications" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("keeps five balanced items at 320px (smallest supported width)", () => {
    installMatchMedia(320);
    renderShell({ showApplicationNav: true });
    const bottomnav = document.querySelector(".rr-ws-bottomnav");
    expect(bottomnav).not.toBeNull();
    expect(bottomnav?.querySelectorAll("a, button")).toHaveLength(5);
    expect(screen.getByRole("link", { name: "Applications" })).toBeInTheDocument();
  });

  it("keeps keyboard access: Escape closes the More menu and restores focus", async () => {
    renderShell({ showApplicationNav: true });
    const user = userEvent.setup();
    const moreButton = screen.getByRole("button", { name: "More" });
    await user.click(moreButton);
    expect(screen.getByRole("menu")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(moreButton).toHaveFocus();
  });

  it("closes the More menu after navigating to Career profile", async () => {
    const onNavigate = vi.fn();
    renderShell({ showApplicationNav: true, onNavigate });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "More" }));
    await user.click(screen.getByRole("link", { name: "Career profile" }));
    expect(onNavigate).toHaveBeenCalledWith("profile");
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("keeps the Applications bottom-nav link keyboard focusable and activatable", () => {
    const onNavigate = vi.fn();
    renderShell({ showApplicationNav: true, onNavigate });
    const link = screen.getByRole("link", { name: "Applications" });
    link.focus();
    expect(link).toHaveFocus();
    fireEvent.click(link);
    expect(onNavigate).toHaveBeenCalledWith("applications");
  });
});

describe("responsive switching while bound", () => {
  it("moves Applications from the sidebar into the bottom navigation on resize", () => {
    const media = installMatchMedia(1440);
    renderShell({ showApplicationNav: true });
    expect(document.querySelector(".rr-ws-sidebar")).not.toBeNull();
    expect(document.querySelector(".rr-ws-bottomnav")).toBeNull();

    act(() => {
      media.resize(390);
    });
    expect(document.querySelector(".rr-ws-sidebar")).toBeNull();
    const bottomnav = document.querySelector(".rr-ws-bottomnav");
    expect(bottomnav).not.toBeNull();
    expect(bottomnav?.querySelectorAll("a, button")).toHaveLength(5);
  });
});
