import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { useState } from "react";
import type { ReactNode } from "react";
import { FocusMode } from "./FocusMode";

/**
 * Local test harness for FocusMode. It plays the integrator: it owns
 * index/saved/pending, implements the callbacks the way the mounting code
 * will (request → pending → await write confirmation → reconcile), and
 * records every callback invocation for assertions. All data is synthetic.
 */

interface Rec {
  moves: number[];
  saves: number;
  exits: number;
}

const newRec = (): Rec => ({ moves: [], saves: 0, exits: 0 });

interface HarnessOptions {
  rec: Rec;
  count?: number;
  initialIndex?: number;
  initiallySaved?: number[];
  canSave?: boolean;
  /** ms before the integrator marks the write pending (race window) */
  deferPendingMs?: number;
  /** ms the write confirmation takes once pending */
  confirmMs?: number;
  /** the write fails: pending clears with no save and no advance */
  failSave?: boolean;
  /** reject a move without changing the controlled index; the owner resets the request latch */
  rejectMove?: boolean;
  /** ms a move takes to load the next body (children absent meanwhile) */
  reloadMs?: number;
  childrenFor?: (index: number) => ReactNode;
  afterExit?: () => void;
}

function Harness({
  rec,
  count = 3,
  initialIndex = 0,
  initiallySaved = [],
  canSave = true,
  deferPendingMs = 0,
  confirmMs = 0,
  failSave = false,
  rejectMove = false,
  reloadMs = 0,
  childrenFor,
  afterExit,
}: HarnessOptions) {
  const [index, setIndex] = useState(initialIndex);
  const [savedIdx, setSavedIdx] = useState<number[]>(initiallySaved);
  const [pending, setPending] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [requestReset, setRequestReset] = useState(0);
  const saved = savedIdx.includes(index);

  const onMove = (delta: -1 | 1) => {
    rec.moves.push(delta);
    if (rejectMove) {
      setRequestReset((value) => value + 1);
      return;
    }
    const next = Math.min(Math.max(index + delta, 0), count - 1);
    if (reloadMs > 0) {
      setPending(true);
      setReloading(true);
      setTimeout(() => {
        setIndex(next);
        setReloading(false);
        setPending(false);
      }, reloadMs);
    } else {
      setIndex(next);
    }
  };

  const onExit = () => {
    rec.exits += 1;
    afterExit?.();
  };

  const onSaveNext = () => {
    rec.saves += 1;
    const finish = () => {
      if (failSave) {
        setPending(false);
        return;
      }
      setSavedIdx((s) => (s.includes(index) ? s : [...s, index]));
      setIndex((i) => Math.min(i + 1, count - 1));
      setPending(false);
    };
    const start = () => {
      setPending(true);
      if (confirmMs > 0) setTimeout(finish, confirmMs);
      else finish();
    };
    if (deferPendingMs > 0) setTimeout(start, deferPendingMs);
    else start();
  };

  return (
    <FocusMode
      index={index}
      count={count}
      pending={pending}
      saved={saved}
      canSave={canSave}
      onMove={onMove}
      onExit={onExit}
      onSaveNext={onSaveNext}
      requestReset={requestReset}
    >
      {reloading ? null : childrenFor ? childrenFor(index) : <p>Role body {index}</p>}
    </FocusMode>
  );
}

const settle = (ms: number) =>
  new Promise<void>((resolve) => {
    setTimeout(resolve, ms);
  });

afterEach(() => {
  cleanup();
});

describe("FocusMode rendering", () => {
  it("renders one accessible modal with the page position, meter and body", () => {
    const rec = newRec();
    const { container } = render(<Harness rec={rec} count={4} />);

    const dialogs = screen.getAllByRole("dialog");
    expect(dialogs).toHaveLength(1);
    expect(dialogs[0]).toHaveAttribute("aria-modal", "true");
    expect(dialogs[0]).toHaveAccessibleName("Focus mode");

    expect(screen.getByText("1 of 4")).toBeInTheDocument();
    expect(screen.getByText("Role body 0")).toBeInTheDocument();
    const fill = container.querySelector<HTMLElement>(".rr-focus-meter-fill");
    expect(fill).not.toBeNull();
    expect(parseFloat(fill!.style.width)).toBeCloseTo(25, 5);

    // Fixed controls live outside the scrolling content.
    const scroll = container.querySelector(".rr-focus-scroll");
    expect(scroll).not.toBeNull();
    expect(scroll!.contains(screen.getByRole("button", { name: /^Skip/ }))).toBe(false);
    expect(scroll!.contains(screen.getByRole("button", { name: "Save & next" }))).toBe(false);
    expect(screen.getByRole("button", { name: /Exit focus/ })).toBeInTheDocument();
  });

  it("renders long Danish and English content inside the scroll region", () => {
    const rec = newRec();
    const danish =
      "Backend-udvikler til platformen bag vindmølleparker".repeat(20) +
      " — søges til København Ø med hybrid arbejdsform og fuld tid.";
    const { container } = render(
      <Harness rec={rec} count={2} childrenFor={() => <p>{danish}</p>} />,
    );
    const scroll = container.querySelector(".rr-focus-scroll");
    expect(scroll).not.toBeNull();
    expect(scroll!.textContent).toContain(danish.slice(0, 40));
  });
});

describe("FocusMode navigation", () => {
  it("moves with the arrow shortcuts and the prev/next buttons", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} />);
    const dialog = screen.getByRole("dialog");

    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    expect(rec.moves).toEqual([1]);
    expect(screen.getByText("2 of 3")).toBeInTheDocument();

    fireEvent.keyDown(dialog, { key: "ArrowLeft" });
    expect(rec.moves).toEqual([1, -1]);
    expect(screen.getByText("1 of 3")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Next role" }));
    expect(rec.moves).toEqual([1, -1, 1]);
    expect(screen.getByText("2 of 3")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Previous role" }));
    expect(rec.moves).toEqual([1, -1, 1, -1]);
    expect(screen.getByText("1 of 3")).toBeInTheDocument();
  });

  it("never wraps at the boundaries", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} initialIndex={0} />);
    const dialog = screen.getByRole("dialog");

    expect(screen.getByRole("button", { name: "Previous role" })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "ArrowLeft" });
    fireEvent.click(screen.getByRole("button", { name: "Previous role" }));
    expect(rec.moves).toEqual([]);
    expect(screen.getByText("1 of 3")).toBeInTheDocument();
  });

  it("stops forward movement at the last item with no silent wrap", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} initialIndex={2} />);
    const dialog = screen.getByRole("dialog");

    expect(screen.getByRole("button", { name: "Next role" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /^Skip/ })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    expect(rec.moves).toEqual([]);
    expect(screen.getByText("3 of 3")).toBeInTheDocument();
  });

  it("releases a rejected move latch when the owner resets the request", async () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} rejectMove />);
    const next = screen.getByRole("button", { name: "Next role" });

    fireEvent.click(next);
    expect(rec.moves).toEqual([1]);
    expect(screen.getByText("1 of 3")).toBeInTheDocument();
    await settle(0);
    expect(next).toBeEnabled();

    fireEvent.click(next);
    expect(rec.moves).toEqual([1, 1]);
    expect(rec.saves).toBe(0);
    expect(screen.getByText("1 of 3")).toBeInTheDocument();
  });

  it("skip only moves forward and never records a decision", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} />);

    const skip = screen.getByRole("button", { name: /Skip/ });
    expect(skip).toHaveAccessibleName(/no decision is recorded/);
    fireEvent.click(skip);

    expect(rec.moves).toEqual([1]);
    expect(rec.saves).toBe(0);
    expect(rec.exits).toBe(0);
    expect(screen.queryByText("Saved")).toBeNull();
    expect(screen.getByText("2 of 3")).toBeInTheDocument();
  });
});

describe("FocusMode save flows", () => {
  it("disables all movement while pending and advances after a confirmed save", async () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} confirmMs={30} />);
    const dialog = screen.getByRole("dialog");

    fireEvent.click(screen.getByRole("button", { name: "Save & next" }));
    expect(rec.saves).toBe(1);

    // Pending: every movement and save control is disabled; Exit is not.
    expect(screen.getByRole("button", { name: "Previous role" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next role" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /^Skip/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save & next" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Exit focus/ })).toBeEnabled();

    // Shortcuts are inert while pending too.
    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    fireEvent.keyDown(dialog, { key: "s" });
    expect(rec.moves).toEqual([]);
    expect(rec.saves).toBe(1);

    await settle(60);
    expect(screen.getByText("2 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next role" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save & next" })).toBeEnabled();
  });

  it("advances an already-saved entry without requesting a rewrite (click)", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} initiallySaved={[0]} />);

    expect(screen.getByText("Saved")).toBeInTheDocument();
    const primary = screen.getByRole("button", { name: "Next" });
    fireEvent.click(primary);

    expect(rec.moves).toEqual([1]);
    expect(rec.saves).toBe(0);
    expect(screen.getByText("2 of 3")).toBeInTheDocument();
  });

  it("advances an already-saved entry without requesting a rewrite (S shortcut)", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} initiallySaved={[0]} />);
    const dialog = screen.getByRole("dialog");

    fireEvent.keyDown(dialog, { key: "s" });
    expect(rec.moves).toEqual([1]);
    expect(rec.saves).toBe(0);
  });

  it("never saves when canSave is false, but still allows skip and back", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} canSave={false} />);
    const dialog = screen.getByRole("dialog");

    expect(screen.getByRole("button", { name: "Save & next" })).toBeDisabled();
    expect(
      screen.getByText(/Saving is unavailable for this entry/),
    ).toBeInTheDocument();

    fireEvent.keyDown(dialog, { key: "s" });
    expect(rec.saves).toBe(0);

    fireEvent.click(screen.getByRole("button", { name: /^Skip/ }));
    expect(rec.moves).toEqual([1]);
    expect(rec.saves).toBe(0);
    expect(screen.getByText("2 of 3")).toBeInTheDocument();
  });

  it("ignores a same-role save race before the integrator marks pending", async () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} deferPendingMs={20} confirmMs={20} />);
    const dialog = screen.getByRole("dialog");
    const primary = screen.getByRole("button", { name: "Save & next" });

    // Three rapid activations inside the race window (pending not yet set).
    fireEvent.click(primary);
    fireEvent.click(primary);
    fireEvent.keyDown(dialog, { key: "s" });
    expect(rec.saves).toBe(1);

    await settle(80);
    // Exactly one save and exactly one advance — no double write, no skip.
    expect(rec.saves).toBe(1);
    expect(rec.moves).toEqual([]);
    expect(screen.getByText("2 of 3")).toBeInTheDocument();
  });

  it("recovers when the integrator cancels a pending save", async () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} confirmMs={20} failSave />);

    fireEvent.click(screen.getByRole("button", { name: "Save & next" }));
    expect(rec.saves).toBe(1);
    expect(screen.getByRole("button", { name: "Save & next" })).toBeDisabled();

    await settle(50);
    // Cancelled: same position, still unsaved, controls re-enabled.
    expect(screen.getByText("1 of 3")).toBeInTheDocument();
    expect(screen.queryByText("Saved")).toBeNull();
    expect(screen.getByRole("button", { name: "Save & next" })).toBeEnabled();

    // Retry works after the cancellation.
    fireEvent.click(screen.getByRole("button", { name: "Save & next" }));
    expect(rec.saves).toBe(2);
  });

  it("keeps Exit available while a save is pending", async () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} confirmMs={30} />);
    const dialog = screen.getByRole("dialog");

    fireEvent.click(screen.getByRole("button", { name: "Save & next" }));
    expect(screen.getByRole("button", { name: "Save & next" })).toBeDisabled();

    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(rec.exits).toBe(1);

    fireEvent.click(screen.getByRole("button", { name: /Exit focus/ }));
    expect(rec.exits).toBe(2);

    await settle(60);
  });

  it("saves the last item without advancing past the end", async () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} initialIndex={2} confirmMs={20} />);

    // At the last item the primary control is an honest "Save".
    const primary = screen.getByRole("button", { name: "Save" });
    expect(primary).toBeEnabled();
    fireEvent.click(primary);
    expect(rec.saves).toBe(1);

    await settle(50);
    // Saved in place: no wrap, no advance past the end, saved state shown.
    expect(rec.moves).toEqual([]);
    expect(screen.getByText("3 of 3")).toBeInTheDocument();
    expect(screen.getByText("Saved")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });
});

describe("FocusMode end and empty states", () => {
  it("shows an honest end state with a return action at the last item", () => {
    const rec = newRec();
    const { container } = render(<Harness rec={rec} count={3} initialIndex={2} />);

    expect(screen.getByText("End of this page")).toBeInTheDocument();
    expect(
      screen.getByText(/Only this loaded page is in scope — the full catalog was not reviewed/),
    ).toBeInTheDocument();

    const live = container.querySelector('[aria-live="polite"]');
    expect(live!.textContent).toContain("End of this page");
    expect(live!.textContent).toContain("the full catalog was not reviewed");

    fireEvent.click(screen.getByRole("button", { name: "Return to results" }));
    expect(rec.exits).toBe(1);
  });

  it("shows an honest empty state when the loaded page has no roles", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={0} />);

    expect(screen.getByText("No roles on this page")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous role" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next role" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /^Skip/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save & next" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Return to results" }));
    expect(rec.exits).toBe(1);
  });

  it("handles absent children during a reload honestly", async () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} reloadMs={30} />);
    const dialog = screen.getByRole("dialog");

    fireEvent.click(screen.getByRole("button", { name: "Next role" }));
    expect(rec.moves).toEqual([1]);

    // While the next body loads: placeholder, no fabricated content, and
    // movement disabled; Exit still works.
    expect(screen.getByText("Loading role…")).toBeInTheDocument();
    expect(screen.queryByText(/Role body/)).toBeNull();
    expect(screen.getByRole("button", { name: "Next role" })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(rec.exits).toBe(1);

    await settle(60);
    expect(screen.queryByText("Loading role…")).toBeNull();
    expect(screen.getByText("Role body 1")).toBeInTheDocument();
    expect(screen.getByText("2 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next role" })).toBeEnabled();
  });
});

describe("FocusMode shortcuts", () => {
  it("maps Esc, arrows and S only from inside the mode", () => {
    const rec = newRec();
    render(
      <div>
        <button type="button">Background action</button>
        <Harness rec={rec} count={3} />
      </div>,
    );
    const dialog = screen.getByRole("dialog");

    // A key originating outside the mode is left alone.
    fireEvent.keyDown(screen.getByRole("button", { name: "Background action" }), {
      key: "Escape",
    });
    fireEvent.keyDown(screen.getByRole("button", { name: "Background action" }), {
      key: "ArrowRight",
    });
    expect(rec.exits).toBe(0);
    expect(rec.moves).toEqual([]);

    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    expect(rec.moves).toEqual([1]);
    fireEvent.keyDown(dialog, { key: "s" });
    expect(rec.saves).toBe(1);
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(rec.exits).toBe(1);
  });

  it("ignores repeats, modifiers and IME composition", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} />);
    const dialog = screen.getByRole("dialog");

    fireEvent.keyDown(dialog, { key: "ArrowRight", repeat: true });
    fireEvent.keyDown(dialog, { key: "ArrowRight", ctrlKey: true });
    fireEvent.keyDown(dialog, { key: "ArrowRight", metaKey: true });
    fireEvent.keyDown(dialog, { key: "ArrowRight", altKey: true });
    fireEvent.keyDown(dialog, { key: "ArrowRight", shiftKey: true });
    fireEvent.keyDown(dialog, { key: "s", ctrlKey: true });
    expect(rec.moves).toEqual([]);
    expect(rec.saves).toBe(0);

    const ime = new KeyboardEvent("keydown", { key: "s", bubbles: true, cancelable: true });
    Object.defineProperty(ime, "isComposing", { value: true });
    fireEvent(dialog, ime);
    expect(rec.saves).toBe(0);

    // Plain presses still work afterwards.
    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    expect(rec.moves).toEqual([1]);
  });

  it("ignores editable targets inside the content", () => {
    const rec = newRec();
    render(
      <Harness
        rec={rec}
        count={3}
        childrenFor={() => (
          <div>
            <p>Role body</p>
            <input aria-label="Private note" />
          </div>
        )}
      />,
    );
    const input = screen.getByLabelText("Private note");
    input.focus();

    fireEvent.keyDown(input, { key: "s" });
    fireEvent.keyDown(input, { key: "ArrowRight" });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(rec.saves).toBe(0);
    expect(rec.moves).toEqual([]);
    expect(rec.exits).toBe(0);
  });

  it("ignores interactive controls nested inside the content", () => {
    const rec = newRec();
    render(
      <Harness
        rec={rec}
        count={3}
        childrenFor={() => (
          <div>
            <p>Role body</p>
            <button type="button">Inner action</button>
            <a href="#details">Details link</a>
          </div>
        )}
      />,
    );
    const inner = screen.getByRole("button", { name: "Inner action" });
    const link = screen.getByRole("link", { name: "Details link" });
    inner.focus();

    for (const target of [inner, link]) {
      fireEvent.keyDown(target, { key: "s" });
      fireEvent.keyDown(target, { key: "ArrowRight" });
      fireEvent.keyDown(target, { key: "Escape" });
    }
    expect(rec.saves).toBe(0);
    expect(rec.moves).toEqual([]);
    expect(rec.exits).toBe(0);

    // The mode's own chrome still honours the shortcuts.
    const dialog = screen.getByRole("dialog");
    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    expect(rec.moves).toEqual([1]);
  });

  it("announces the position on this page through a polite live region", () => {
    const rec = newRec();
    const { container } = render(<Harness rec={rec} count={3} />);
    const live = () => container.querySelector('[aria-live="polite"]')!.textContent;

    expect(live()).toBe("Role 1 of 3 on this page.");
    fireEvent.click(screen.getByRole("button", { name: "Next role" }));
    expect(live()).toBe("Role 2 of 3 on this page.");
    fireEvent.click(screen.getByRole("button", { name: "Next role" }));
    expect(live()).toContain("Role 3 of 3 on this page.");
    expect(live()).toContain("the full catalog was not reviewed");
  });
});

describe("FocusMode accessibility", () => {
  function Wrapper({ rec }: { rec: Rec }) {
    const [show, setShow] = useState(false);
    return (
      <div>
        <button type="button" onClick={() => setShow(true)}>
          Open focus
        </button>
        <p>Background content</p>
        {show && <Harness rec={rec} count={2} afterExit={() => setShow(false)} />}
      </div>
    );
  }

  it("moves focus in, inerts the background, and restores both on exit", async () => {
    const rec = newRec();
    const user = userEvent.setup();
    render(<Wrapper rec={rec} />);

    const opener = screen.getByRole("button", { name: "Open focus" });
    const background = screen.getByText("Background content");
    await user.click(opener);

    const dialog = screen.getByRole("dialog", { name: "Focus mode" });
    expect(dialog).toHaveFocus();
    expect(opener).toHaveAttribute("inert");
    expect(background).toHaveAttribute("inert");

    await user.click(screen.getByRole("button", { name: /Exit focus/ }));
    expect(rec.exits).toBe(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(opener).not.toHaveAttribute("inert");
    expect(background).not.toHaveAttribute("inert");
    expect(opener).toHaveFocus();
  });

  it("contains Tab focus within the mode", () => {
    const rec = newRec();
    render(<Harness rec={rec} count={3} />);
    const dialog = screen.getByRole("dialog");

    const exit = screen.getByRole("button", { name: /Exit focus/ });
    const primary = screen.getByRole("button", { name: "Save & next" });

    // Tab from the last control wraps to the first.
    primary.focus();
    fireEvent.keyDown(primary, { key: "Tab" });
    expect(exit).toHaveFocus();

    // Shift+Tab from the first control wraps to the last.
    fireEvent.keyDown(exit, { key: "Tab", shiftKey: true });
    expect(primary).toHaveFocus();

    // Tab from the dialog container itself enters the cycle.
    dialog.focus();
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(exit).toHaveFocus();
  });
});

describe("FocusMode scroll reset on role change", () => {
  it("resets the reading container scroll position when the role changes", () => {
    const rec = newRec();
    const { container } = render(<Harness rec={rec} count={3} />);
    const scroll = container.querySelector<HTMLElement>(".rr-focus-scroll");
    expect(scroll).not.toBeNull();

    // Simulate the user scrolling down within the first role.
    Object.defineProperty(scroll!, "scrollTop", { value: 500, writable: true });
    expect(scroll!.scrollTop).toBe(500);

    // Changing the role (via Next) must reset the scroll position to top.
    fireEvent.click(screen.getByRole("button", { name: "Next role" }));
    expect(rec.moves).toEqual([1]);
    expect(scroll!.scrollTop).toBe(0);
  });
});
