import type { ReactNode } from "react";
import { usePhoneLayout } from "../discovery/usePhoneLayout";
import { WorkspaceShell } from "./WorkspaceShell";
import type { DetailMode, WorkspaceShellProps } from "./WorkspaceShell";
import "./integration.css";

export interface WorkspaceFrameProps
  extends Omit<WorkspaceShellProps, "children" | "detailMode" | "detailPane"> {
  children: ReactNode;
  /** Nonmodal detail for desktop/tablet. The frame maps it to presentation="pane". */
  detailPane?: ReactNode;
  /** Explicit-selection detail for phone. The frame maps it to presentation="modal". */
  modalDetail?: ReactNode;
  detailMode?: DetailMode;
}

/**
 * Owns the responsive presentation boundary, not selection or data fetching.
 * A panel is a sibling region above 780px; an explicit phone selection is a
 * modal below that boundary. Automatic desktop previews never become phone
 * modals because callers only supply modalDetail for an explicit job URL.
 */
export function WorkspaceFrame({
  children,
  detailPane,
  modalDetail,
  detailMode = "panel",
  ...shellProps
}: WorkspaceFrameProps) {
  const phone = usePhoneLayout();
  const modalOpen = phone && modalDetail != null;
  return (
    <>
      <div className="app rr-ws-app-root" {...(modalOpen ? { inert: true } : {})}>
        <WorkspaceShell
          {...shellProps}
          detailMode={detailMode}
          detailPane={detailMode === "panel" && !phone ? detailPane : undefined}
        >
          {children}
        </WorkspaceShell>
      </div>
      {modalOpen ? modalDetail : null}
    </>
  );
}
