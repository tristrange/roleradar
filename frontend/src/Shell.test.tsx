import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Shell } from "./Shell";
import { putVacancyDecision } from "./api";

vi.mock("./App", () => ({ default: () => <p>Synthetic protected vacancy</p> }));

const vacancy = "Synthetic protected vacancy";
const fetchMock = vi.fn<typeof fetch>();
const ready = (release = "0.1.0+build123") =>
  new Response(JSON.stringify({ status: "ready", release, schema_revision: "0008_vacancy_decisions" }));

function addMeta(name: string, value: string) {
  const item = document.createElement("meta");
  item.name = name;
  item.content = value;
  document.head.append(item);
}

function visibility(state: DocumentVisibilityState) {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(state);
  fireEvent(document, new Event("visibilitychange"));
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
  addMeta("roleradar-deployment", "tailscale-serve");
  addMeta("roleradar-release", "0.1.0+build123");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.querySelectorAll('meta[name^="roleradar-"]').forEach((item) => item.remove());
  window.history.replaceState(null, "", "/");
});

it("conceals the previous view at hide and waits for a new authorized response", async () => {
  fetchMock.mockResolvedValueOnce(ready());
  render(<Shell />);
  await screen.findByText(vacancy);

  visibility("hidden");
  expect(screen.queryByText(vacancy)).toBeNull();

  let authorize: (response: Response) => void = () => {};
  fetchMock.mockImplementationOnce(() => new Promise((resolve) => { authorize = resolve; }));
  visibility("visible");
  expect(screen.queryByText(vacancy)).toBeNull();
  await act(async () => {});
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await act(async () => authorize(ready()));
  await screen.findByText(vacancy);
});

it("ignores an old readiness success after a newer history recovery fails", async () => {
  let authorize: (response: Response) => void = () => {};
  fetchMock.mockImplementationOnce(() => new Promise((resolve) => { authorize = resolve; }));
  fetchMock.mockResolvedValueOnce(new Response("", { status: 503 }));
  render(<Shell />);
  await act(async () => {});
  fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  await screen.findByRole("button", { name: "Try again" });
  await act(async () => authorize(ready()));
  expect(screen.queryByText(vacancy)).toBeNull();
  expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(["/ready", "/ready"]);
});

it("scrubs legacy private queries and keeps the old build concealed after a release change", async () => {
  window.history.replaceState(null, "", "/?q=synthetic-secret&view=local");
  fetchMock.mockResolvedValueOnce(ready("0.1.0+build234"));
  render(<Shell />);
  await screen.findByRole("button", { name: "Reload RoleRadar" });
  expect(window.location.search).toBe("?view=local");
  expect(screen.queryByText(vacancy)).toBeNull();
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(["/ready"]);
});

it("keeps the active view on writer contention and conceals it on a service outage", async () => {
  const message = "another catalog writer holds the database lock; retry shortly";
  fetchMock.mockResolvedValueOnce(ready());
  render(<Shell />);
  await screen.findByText(vacancy);

  fetchMock.mockResolvedValueOnce(
    Response.json({ detail: { error: "writer_busy", message } }, { status: 503 }),
  );
  await act(async () => {
    await expect(putVacancyDecision(1, "saved", "synthetic-basis")).rejects.toThrow(message);
  });
  expect(screen.getByText(vacancy)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();

  fetchMock.mockResolvedValueOnce(new Response(null, { status: 503 }));
  await act(async () => {
    await expect(putVacancyDecision(1, "saved", "synthetic-basis")).rejects.toMatchObject({
      status: 503,
    });
  });
  expect(screen.queryByText(vacancy)).toBeNull();
  expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
});
