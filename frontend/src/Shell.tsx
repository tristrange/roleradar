import { flushSync } from "react-dom";
import { useLayoutEffect, useRef, useState } from "react";
import App from "./App";
import type { ApplicationWorkspaceHost } from "./App";
import { apiAvailability, fetchReady, invalidateApiRequests, readReviewAfterInterruption } from "./api";
import { createApplicationWorkspaceHost } from "./applications/workspace/host";
import { clearWriteUncertainty, getWriteUncertainty, pendingReviewWrite } from "./reviewActions";

type Phase = "hidden" | "checking" | "unavailable" | "updated" | "available";

function meta(name: string): string {
  return document.querySelector<HTMLMetaElement>(`meta[name="${name}"]`)?.content.trim() ?? "";
}

export function Shell() {
  const [phase, setPhase] = useState<Phase>("checking");
  const [checkDecisions, setCheckDecisions] = useState(false);
  const retry = useRef<() => void>(() => {});
  const isPrivate = meta("roleradar-deployment") === "tailscale-serve";
  // M07B task 14 — one stable application-workspace host (real client + the
  // nine real slots + document export) for the app lifetime. Created lazily
  // once; the controller identity stays stable across profile return.
  const workspaceHostRef = useRef<ApplicationWorkspaceHost | null>(null);
  if (workspaceHostRef.current === null) {
    workspaceHostRef.current = createApplicationWorkspaceHost();
  }

  useLayoutEffect(() => {
    const pairedRelease = meta("roleradar-release");
    let recovery: AbortController | null = null;
    let interruptedWrite = false;

    const clearPrivateQuery = () => {
      if (!isPrivate) return;
      const url = new URL(window.location.href);
      if (url.searchParams.has("q")) {
        url.searchParams.delete("q");
        window.history.replaceState(null, "", url);
      }
    };

    const invalidate = () => {
      recovery?.abort();
      invalidateApiRequests();
      interruptedWrite ||= pendingReviewWrite() !== null;
      clearPrivateQuery();
    };

    // Remove the protected DOM during the event, before a browser snapshot.
    const conceal = (next: Phase) => {
      invalidate();
      flushSync(() => setPhase(next));
    };

    const recover = () => {
      invalidate();
      if (document.visibilityState === "hidden") {
        setPhase("hidden");
        return;
      }

      const attempt = new AbortController();
      recovery = attempt;
      setPhase("checking");

      void (async () => {
        try {
          await pendingReviewWrite();
          if (attempt.signal.aborted) return;

          const currentRelease = await fetchReady(attempt.signal);
          const reread = interruptedWrite || getWriteUncertainty();
          if (reread && !attempt.signal.aborted) {
            await readReviewAfterInterruption(attempt.signal);
          }
          if (attempt.signal.aborted || document.visibilityState === "hidden") return;

          interruptedWrite = false;
          clearWriteUncertainty();
          if (reread) setCheckDecisions(true);
          const newRelease = pairedRelease && pairedRelease !== "{{ROLERADAR_RELEASE}}" &&
            pairedRelease !== currentRelease;
          setPhase(newRelease ? "updated" : "available");
        } catch {
          if (!attempt.signal.aborted) setPhase("unavailable");
        }
      })();
    };

    const hide = () => conceal("hidden");
    const unavailable = () => conceal(document.visibilityState === "hidden" ? "hidden" : "unavailable");
    const restore = () => {
      hide();
      recover();
    };
    const show = (event: PageTransitionEvent) => {
      if (event.persisted) restore();
    };
    const visibility = () => {
      if (document.visibilityState === "hidden") hide();
      else restore();
    };

    retry.current = restore;
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", show);
    window.addEventListener("popstate", restore);
    window.addEventListener("offline", unavailable);
    window.addEventListener("online", restore);
    document.addEventListener("visibilitychange", visibility);
    apiAvailability.addEventListener("unavailable", unavailable);
    recover();

    return () => {
      recovery?.abort();
      invalidateApiRequests();
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", show);
      window.removeEventListener("popstate", restore);
      window.removeEventListener("offline", unavailable);
      window.removeEventListener("online", restore);
      document.removeEventListener("visibilitychange", visibility);
      apiAvailability.removeEventListener("unavailable", unavailable);
    };
  }, [isPrivate]);

  if (phase === "available") {
    return (
      <>
        {checkDecisions && (
          <div className="shell-notice" role="status">
            Check the current decision in Review before acting again.
            <button type="button" className="tab" onClick={() => setCheckDecisions(false)}>Dismiss</button>
          </div>
        )}
        <App isPrivate={isPrivate} applicationWorkspace={workspaceHostRef.current ?? undefined} />
      </>
    );
  }
  if (phase === "hidden") return null;

  return (
    <main className="shell-unavailable">
      <h1>RoleRadar</h1>
      {phase === "checking" && <p role="status">Connecting to RoleRadar…</p>}
      {phase === "unavailable" && (
        <>
          <p role="status">RoleRadar is unavailable. Make sure the Mac is awake and Tailscale is connected.</p>
          <button type="button" className="tab" onClick={() => retry.current()}>Try again</button>
        </>
      )}
      {phase === "updated" && (
        <>
          <p role="status">A new RoleRadar release is ready.</p>
          <button type="button" className="tab" onClick={() => window.location.reload()}>Reload RoleRadar</button>
        </>
      )}
    </main>
  );
}
