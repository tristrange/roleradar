/**
 * Task 15 correction — tests for the same-document history guard in
 * `useQueryState` (hooks.ts): entry stamping, guard veto with traversal
 * reversal (cancel keeps both the URL and the local work), guard allow
 * (deliberate discard continues to the requested entry), and repeated
 * traversal. jsdom implements joint-session history with popstate, so these
 * tests drive real history traversals.
 */

import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setHistoryGuard, useQueryState } from "./hooks";

function Probe() {
  const [params, update, replace, navNonce] = useQueryState();
  return (
    <div>
      <span data-testid="params">{params.toString()}</span>
      <span data-testid="nonce">{navNonce}</span>
      <button onClick={() => update({ dest: "profile" })}>push-profile</button>
      <button onClick={() => update({ page: "2" })}>push-page</button>
      <button onClick={() => replace({ page: "3" })}>replace-page</button>
    </div>
  );
}

const settle = () => act(() => new Promise((r) => setTimeout(r, 30)));

describe("useQueryState history guard (task 15 correction)", () => {
  beforeEach(() => {
    // Fresh stack per test: replace the current entry and drop extra entries
    // by traversing to the start where possible.
    window.history.replaceState(null, "", "/");
    setHistoryGuard(null);
  });

  afterEach(() => {
    setHistoryGuard(null);
  });

  it("stamps the initial entry and every push with a monotonic index", async () => {
    render(<Probe />);
    await settle();
    expect((window.history.state as { rr?: number }).rr).toBe(0);

    await act(async () => screen.getByText("push-profile").click());
    expect(window.location.search).toBe("?dest=profile");
    expect((window.history.state as { rr?: number }).rr).toBe(1);

    await act(async () => screen.getByText("push-page").click());
    expect((window.history.state as { rr?: number }).rr).toBe(2);

    // replace keeps the current index
    await act(async () => screen.getByText("replace-page").click());
    expect((window.history.state as { rr?: number }).rr).toBe(2);
    expect(window.location.search).toBe("?dest=profile&page=3");
  });

  it("applies an allowed traversal and increments navNonce", async () => {
    render(<Probe />);
    await act(async () => screen.getByText("push-profile").click());
    await act(async () => screen.getByText("push-page").click());
    expect(screen.getByTestId("params")).toHaveTextContent("dest=profile&page=2");
    const nonceBefore = Number(screen.getByTestId("nonce").textContent);

    setHistoryGuard(() => true);
    await act(async () => window.history.back());
    await settle();

    expect(window.location.search).toBe("?dest=profile");
    expect(screen.getByTestId("params")).toHaveTextContent("dest=profile");
    expect(Number(screen.getByTestId("nonce").textContent)).toBe(nonceBefore + 1);
  });

  it("veto reverses the traversal: URL and displayed state both stay put", async () => {
    render(<Probe />);
    await act(async () => screen.getByText("push-profile").click());
    await act(async () => screen.getByText("push-page").click());
    const nonceBefore = Number(screen.getByTestId("nonce").textContent);

    const guard = vi.fn(() => false);
    setHistoryGuard(guard);
    await act(async () => window.history.back());
    await settle();
    // Let the reversal traversal complete.
    await settle();

    // The pointer returned to the entry matching the displayed state.
    expect(window.location.search).toBe("?dest=profile&page=2");
    expect(screen.getByTestId("params")).toHaveTextContent("dest=profile&page=2");
    // No navigation was applied: navNonce untouched, guard prompted once (the
    // reversal popstate is accepted silently, never re-prompted).
    expect(Number(screen.getByTestId("nonce").textContent)).toBe(nonceBefore);
    expect(guard).toHaveBeenCalledTimes(1);
  });

  it("handles repeated traversal: every vetoed Back is reversed independently", async () => {
    render(<Probe />);
    await act(async () => screen.getByText("push-profile").click());
    await act(async () => screen.getByText("push-page").click());

    const guard = vi.fn(() => false);
    setHistoryGuard(guard);
    for (let i = 0; i < 3; i++) {
      await act(async () => window.history.back());
      await settle();
      await settle();
      expect(window.location.search).toBe("?dest=profile&page=2");
      expect(screen.getByTestId("params")).toHaveTextContent("dest=profile&page=2");
    }
    expect(guard).toHaveBeenCalledTimes(3);
  });

  it("a vetoed Forward is reversed too", async () => {
    render(<Probe />);
    await act(async () => screen.getByText("push-profile").click());
    await act(async () => screen.getByText("push-page").click());
    // Move back one (allowed), then veto the forward.
    setHistoryGuard(() => true);
    await act(async () => window.history.back());
    await settle();
    expect(window.location.search).toBe("?dest=profile");

    const guard = vi.fn(() => false);
    setHistoryGuard(guard);
    await act(async () => window.history.forward());
    await settle();
    await settle();

    expect(window.location.search).toBe("?dest=profile");
    expect(screen.getByTestId("params")).toHaveTextContent("dest=profile");
    expect(guard).toHaveBeenCalledTimes(1);
  });

  it("a throwing guard fails open and never traps the owner", async () => {
    render(<Probe />);
    await act(async () => screen.getByText("push-profile").click());
    await act(async () => screen.getByText("push-page").click());

    setHistoryGuard(() => {
      throw new Error("boom");
    });
    await act(async () => window.history.back());
    await settle();

    expect(window.location.search).toBe("?dest=profile");
    expect(screen.getByTestId("params")).toHaveTextContent("dest=profile");
  });

  it("restores the displayed URL when a veto hits an unstamped entry", async () => {
    render(<Probe />);
    await act(async () => screen.getByText("push-profile").click());
    // Simulate an entry created outside the hook (no rr stamp).
    await act(async () => {
      window.history.pushState(null, "", "/?external=1");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await settle();

    setHistoryGuard(() => false);
    await act(async () => window.history.back());
    await settle();

    // Best-effort: the displayed URL is restored at the current entry.
    expect(window.location.search).toBe("?dest=profile");
  });
});
