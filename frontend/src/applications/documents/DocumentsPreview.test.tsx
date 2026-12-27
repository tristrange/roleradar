/**
 * Task 10 — DocumentsPreview tests: exact same plain text as export, no
 * executable markup, missing-document honesty, read-only submitted copies,
 * keyboard close. Synthetic data only.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DocumentsPreview } from "./DocumentsPreview";
import { documentText, renderDocumentHtml } from "./drafting";
import { makeDraft, makeFact, makeSnapshot } from "./harness";

const SNAPSHOT = makeSnapshot(
  [
    makeFact({
      fact_id: "exp-a",
      role: "Backend Engineer",
      organization: "Example ApS",
      cv_line: "Built and operated Python backend services.",
    }),
  ],
  { display_name: "Ada Example" },
);

describe("DocumentsPreview", () => {
  it("renders exactly the saved text — the same source as the export", () => {
    const text = "Ada Example\n\nExperience\nBuilt services — præcist.\n\nSkills\nPython";
    const draft = makeDraft({ cv_text: text, snapshot: SNAPSHOT });
    render(
      <DocumentsPreview draft={draft} kind="cv" onDownload={vi.fn()} onClose={vi.fn()} />,
    );
    const preview = screen.getByTestId("rr-doc-preview-text");
    expect(preview.textContent).toBe(text);
    // The export uses the identical plain-text source.
    expect(documentText(draft, "cv")).toBe(text);
    expect(renderDocumentHtml(draft, "cv")).toContain(text);
  });

  it("renders the letter text for kind=letter", () => {
    const draft = makeDraft({ cv_text: "cv body", letter_text: "letter body" });
    render(
      <DocumentsPreview draft={draft} kind="letter" onDownload={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByTestId("rr-doc-preview-text").textContent).toBe("letter body");
    expect(screen.getByRole("dialog", { name: "Letter preview" })).toBeInTheDocument();
  });

  it("never executes hostile markup: content renders as inert text", () => {
    const hostile =
      '<img src=x onerror="alert(1)"><script>alert(2)</script><b>bold</b>';
    const draft = makeDraft({ cv_text: hostile });
    const { container } = render(
      <DocumentsPreview draft={draft} kind="cv" onDownload={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByTestId("rr-doc-preview-text").textContent).toBe(hostile);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
  });

  it("shows an honest missing state and disables download for absent text", () => {
    const onDownload = vi.fn();
    const draft = makeDraft({ cv_text: null, snapshot: SNAPSHOT, selected_order: ["exp-a"] });
    render(
      <DocumentsPreview draft={draft} kind="cv" onDownload={onDownload} onClose={vi.fn()} />,
    );
    expect(screen.getByText(/No CV text is saved/)).toBeInTheDocument();
    // No regeneration from the snapshot into the preview.
    expect(screen.queryByText(/Built and operated/)).not.toBeInTheDocument();
    const download = screen.getByRole("button", { name: "Download HTML" });
    expect(download).toBeDisabled();
    fireEvent.click(download);
    expect(onDownload).not.toHaveBeenCalled();
  });

  it("treats whitespace-only text as missing", () => {
    const draft = makeDraft({ letter_text: "  \n " });
    render(
      <DocumentsPreview draft={draft} kind="letter" onDownload={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByText(/No cover letter text is saved/)).toBeInTheDocument();
  });

  it("labels a frozen draft as a read-only submitted copy", () => {
    const draft = makeDraft({ cv_text: "Submitted text.", frozen: true });
    render(
      <DocumentsPreview draft={draft} kind="cv" onDownload={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByText(/Submitted copy — read-only/)).toBeInTheDocument();
    expect(screen.getByTestId("rr-doc-preview-text").textContent).toBe("Submitted text.");
  });

  it("invokes onDownload with the kind and onClose from both close controls", () => {
    const onDownload = vi.fn();
    const onClose = vi.fn();
    const draft = makeDraft({ cv_text: "text" });
    render(
      <DocumentsPreview draft={draft} kind="cv" onDownload={onDownload} onClose={onClose} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Download HTML" }));
    expect(onDownload).toHaveBeenCalledWith("cv");
    fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("closes on Escape and moves focus to the close button on mount", () => {
    const onClose = vi.fn();
    const draft = makeDraft({ cv_text: "text" });
    render(
      <DocumentsPreview draft={draft} kind="cv" onDownload={vi.fn()} onClose={onClose} />,
    );
    expect(screen.getByRole("button", { name: "Close preview" })).toHaveFocus();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("handles long and non-ASCII text without truncation", () => {
    const text = ("Søren Åberg — line with em dash – and Danish æøå.\n".repeat(300)).trim();
    const draft = makeDraft({ cv_text: text });
    render(
      <DocumentsPreview draft={draft} kind="cv" onDownload={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByTestId("rr-doc-preview-text").textContent).toBe(text);
  });
});
