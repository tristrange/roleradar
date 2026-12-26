/**
 * Presentational chrome for the M07B workspace controller (task 12):
 * header, save indicator and banners, stepper, sticky action bar and the
 * document preview overlay. Pure props in, elements out; all state and
 * callbacks are owned by `WorkspaceController`.
 *
 * Styling uses the Copenhagen tokens (--rr-*) with the rr-app- prefix so no
 * global rule affects existing screens. Layout targets: two columns on
 * desktop/tablet, single column with a sticky bottom action bar on phones
 * (<=780px), matching the approved reference captures.
 */

import type { ReactNode, RefObject } from "react";
import { Icon } from "../../design";
import type {
  ApplicationErrorBody,
  ApplicationStatus,
  Draft,
  DraftProgress,
  DocumentsPreviewProps,
} from "../contracts";
import type { ComponentType } from "react";
import { STEPS } from "./draftState";

export const STEP_LABELS: Record<DraftProgress, string> = {
  fit: "Role fit",
  cv: "CV",
  letter: "Letter",
  apply: "Apply",
};

export const STATUS_LABELS: Record<ApplicationStatus, string> = {
  preparing: "Preparing",
  applied: "Applied",
  interview: "Interview",
  offer: "Offer",
  rejected: "Rejected",
  withdrawn: "Withdrawn",
};

export const NEXT_STEP: Partial<Record<DraftProgress, DraftProgress>> = {
  fit: "cv",
  cv: "letter",
  letter: "apply",
};

export const PREV_STEP: Partial<Record<DraftProgress, DraftProgress>> = {
  cv: "fit",
  letter: "cv",
  apply: "letter",
};

export const NEXT_LABEL: Partial<Record<DraftProgress, string>> = {
  fit: "Tailor CV",
  cv: "Write letter",
  letter: "Review & apply",
};

// --- Header ----------------------------------------------------------------------

export function AppHeader({
  backLabel = "Back",
  onBack,
  title,
  subtitle,
  status,
  saveIndicator,
}: {
  backLabel?: string;
  onBack: () => void;
  /**
   * Task 14 — optional so roots whose slot owns the page h1 (board, profile)
   * can omit a competing title and keep a single h1 per page. Roots whose
   * slots render only h2 sections (prepare, application) pass the title here.
   */
  title?: string;
  subtitle?: string | null;
  status?: ApplicationStatus;
  saveIndicator?: ReactNode;
}) {
  return (
    <header className="rr-app-header">
      <button type="button" className="rr-app-back" onClick={onBack}>
        <Icon name="back" size={16} />
        {backLabel}
      </button>
      {title ? (
        <div className="rr-app-titleblock">
          <h1 className="rr-app-title">{title}</h1>
          {subtitle ? <p className="rr-app-subtitle">{subtitle}</p> : null}
        </div>
      ) : null}
      {status ? (
        <span className={`rr-app-status rr-app-status-${status}`}>{STATUS_LABELS[status]}</span>
      ) : null}
      {saveIndicator ? <span className="rr-app-saveindicator">{saveIndicator}</span> : null}
    </header>
  );
}

// --- Banners ------------------------------------------------------------------------

export function ErrorBanner({
  error,
  actions,
}: {
  error: ApplicationErrorBody | string;
  actions?: ReactNode;
}) {
  return (
    <div className="rr-app-banner rr-app-banner-error" role="alert">
      <p>{typeof error === "string" ? error : error.message}</p>
      {actions ? <div className="rr-app-banner-actions">{actions}</div> : null}
    </div>
  );
}

export function NoticeBanner({ children, role = "status" }: { children: ReactNode; role?: "status" | "alert" }) {
  return (
    <div className="rr-app-banner rr-app-banner-warn" role={role}>
      <p>{children}</p>
    </div>
  );
}

// --- Save indicator + save banners ------------------------------------------------------

export type SaveView =
  | { state: "idle"; dirty: boolean }
  | { state: "saving" }
  | { state: "error"; error: ApplicationErrorBody }
  | { state: "conflict"; error: ApplicationErrorBody };

export function SaveIndicator({ save }: { save: SaveView }) {
  if (save.state === "saving") return <span role="status">Saving…</span>;
  if (save.state === "conflict") return <span role="alert">Changed elsewhere</span>;
  if (save.state === "error") return <span role="alert">Not saved</span>;
  if (save.dirty) return <span role="status">Unsaved changes</span>;
  return <span role="status">Saved</span>;
}

export function SaveBanner({
  save,
  onRetry,
  onDiscard,
}: {
  save: SaveView;
  onRetry: () => void;
  onDiscard: () => void;
}) {
  if (save.state === "error") {
    return (
      <ErrorBanner
        error={save.error}
        actions={
          <button type="button" className="rr-app-secondary" onClick={onRetry}>
            Retry save
          </button>
        }
      />
    );
  }
  if (save.state === "conflict") {
    return (
      <div className="rr-app-banner rr-app-banner-warn" role="alert">
        <p>{save.error.message}</p>
        <div className="rr-app-banner-actions">
          <button type="button" className="rr-app-primary" onClick={onRetry}>
            Retry save
          </button>
          <button type="button" className="rr-app-secondary" onClick={onDiscard}>
            Discard my unsaved changes
          </button>
        </div>
      </div>
    );
  }
  return null;
}

// --- Stepper --------------------------------------------------------------------------------

export function Stepper({
  current,
  disabled,
  onJump,
}: {
  current: DraftProgress;
  disabled: boolean;
  onJump: (step: DraftProgress) => void;
}) {
  const currentIndex = STEPS.indexOf(current);
  return (
    <nav className="rr-app-stepper" aria-label="Application steps">
      {STEPS.map((s, i) => (
        <button
          key={s}
          type="button"
          className={
            s === current
              ? "rr-app-step rr-app-step-current"
              : i < currentIndex
                ? "rr-app-step rr-app-step-done"
                : "rr-app-step"
          }
          aria-current={s === current ? "step" : undefined}
          disabled={disabled}
          onClick={() => onJump(s)}
        >
          <span className="rr-app-step-index" aria-hidden="true">
            {i < currentIndex ? <Icon name="check" size={12} /> : i + 1}
          </span>
          {STEP_LABELS[s]}
        </button>
      ))}
    </nav>
  );
}

// --- Sticky action bar ------------------------------------------------------------------------

export function ActionBar({
  step,
  onBack,
  onSaveExit,
  onNext,
}: {
  step: DraftProgress;
  onBack: () => void;
  onSaveExit: () => void;
  onNext: () => void;
}) {
  const next = NEXT_STEP[step];
  return (
    <div className="rr-app-actions">
      {step === "fit" ? (
        <button type="button" className="rr-app-secondary" onClick={onSaveExit}>
          Save &amp; exit
        </button>
      ) : (
        <button type="button" className="rr-app-secondary" onClick={onBack}>
          <Icon name="back" size={14} />
          Back
        </button>
      )}
      {next ? (
        <button type="button" className="rr-app-primary" onClick={onNext}>
          {NEXT_LABEL[step] ?? "Next"}
          <Icon name="next" size={14} />
        </button>
      ) : null}
    </div>
  );
}

// --- Preview overlay ------------------------------------------------------------------------------

export function PreviewOverlay({
  kind,
  draft,
  documentsPreview: DocumentsPreview,
  onDownload,
  onClose,
  dialogRef,
}: {
  kind: "cv" | "letter";
  draft: Draft;
  documentsPreview: ComponentType<DocumentsPreviewProps>;
  onDownload: (kind: "cv" | "letter") => void;
  onClose: () => void;
  dialogRef: RefObject<HTMLDivElement | null>;
}) {
  return (
    <div
      className="rr-app-preview-overlay"
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          onClose();
        }
      }}
    >
      <div
        className="rr-app-preview-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={kind === "cv" ? "CV preview" : "Letter preview"}
        tabIndex={-1}
        ref={dialogRef}
      >
        <DocumentsPreview draft={draft} kind={kind} onDownload={onDownload} onClose={onClose} />
      </div>
    </div>
  );
}
