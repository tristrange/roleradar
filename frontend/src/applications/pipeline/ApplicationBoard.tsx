/**
 * Task 08 — Applications board (M07B, ADR 0010).
 *
 * Typed presentational component implementing ApplicationBoardProps exactly
 * (../contracts). The parent (task 12 controller, wired by task 14) owns all
 * data: fetching, filtering, paging and mutations arrive as props and go back
 * through callbacks. This component does no HTTP and no notifications.
 *
 * Behavior contract for integrators:
 * - Rows are labeled only from the list projection's current_title /
 *   current_employer; fallback records show their private application ID.
 *   Unlinked cards never display previous provider data.
 * - Items render newest-activity-first with deterministic ties (updated_at
 *   desc, id desc), each record as its own card — two records that resolve to
 *   one merged role stay separate and are never deduplicated.
 * - Filter pills carry accurate counts from `counts` ("All" uses `total`);
 *   archive statuses (rejected/withdrawn) appear when they have records, and
 *   the active filter stays visible even at zero so the no-match state is
 *   reachable and reversible.
 * - Delete always asks through an accessible alertdialog with a consequence
 *   warning before onDelete fires.
 * - Paging is deterministic and parent-driven: "Showing X of Y" plus a Load
 *   more button while hasMore holds.
 *
 * Heading level: the board renders its own h1 (it is a workspace root,
 * { kind: "board" }). Task 14 may restyle but should not add a second h1.
 */

import { useId, useState } from "react";
import type {
  ApplicationBoardProps,
  ApplicationListItem,
  ApplicationStatus,
} from "../contracts";
import { Harbour, Icon, Monogram } from "../../design";
import {
  CalendarIcon,
  ConfirmDialog,
  STATUS_ORDER,
  StatusPill,
  TrashIcon,
  formatDateOnly,
  formatInstantDate,
  identityPill,
  itemDisplay,
  sortByLatestActivity,
  statusLabel,
} from "./shared";

const FILTERS: readonly (ApplicationStatus | null)[] = [null, ...STATUS_ORDER];

export function ApplicationBoard({
  items,
  counts,
  total,
  loading,
  error,
  statusFilter,
  onFilterChange,
  onOpen,
  onDelete,
  onLoadMore,
  hasMore,
}: ApplicationBoardProps) {
  const headingId = useId();
  const [pendingDeleteId, setPendingDeleteId] = useState<number | null>(null);

  const sorted = sortByLatestActivity(items);
  const pendingItem =
    pendingDeleteId === null
      ? null
      : (items.find((item) => item.id === pendingDeleteId) ?? null);

  const summaryParts = STATUS_ORDER.map((status) => ({
    status,
    count: counts[status] ?? 0,
  }))
    .filter((part) => part.count > 0)
    .map((part) => `${part.count} ${statusLabel(part.status).toLowerCase()}`);
  const summary =
    summaryParts.length > 0 ? summaryParts.join(" · ") : "No applications yet";

  // Archive statuses appear when they hold records; the active filter always
  // stays visible so a zero-match filter can be seen and cleared.
  const visibleFilters = FILTERS.filter(
    (filter) =>
      filter === null || (counts[filter] ?? 0) > 0 || statusFilter === filter,
  );

  return (
    <section
      className="rr-pipeline-board"
      aria-labelledby={headingId}
      aria-busy={loading}
    >
      <header className="rr-pipeline-board-header">
        <div className="rr-pipeline-board-heading-group">
          <h1 id={headingId} className="rr-pipeline-board-heading">
            Applications
          </h1>
          <p className="rr-pipeline-board-summary">{summary}</p>
        </div>
        <Harbour className="rr-pipeline-board-harbour" />
      </header>

      <div className="rr-pipeline-filters" role="group" aria-label="Filter by status">
        {visibleFilters.map((filter) => {
          const active = statusFilter === filter;
          const count = filter === null ? total : (counts[filter] ?? 0);
          return (
            <button
              key={filter ?? "all"}
              type="button"
              className={`rr-pipeline-filter${active ? " rr-pipeline-filter-active" : ""}`}
              aria-pressed={active}
              onClick={() => onFilterChange(filter)}
            >
              {filter === null ? "All" : statusLabel(filter)}{" "}
              <span className="rr-pipeline-filter-count">{count}</span>
            </button>
          );
        })}
      </div>

      {error !== null && sorted.length > 0 && (
        <div role="alert" className="rr-pipeline-banner rr-pipeline-banner-error">
          {error.message}
        </div>
      )}

      {loading && sorted.length === 0 ? (
        <div role="status" className="rr-pipeline-state">
          Loading applications…
        </div>
      ) : error !== null && sorted.length === 0 ? (
        <div role="alert" className="rr-pipeline-state rr-pipeline-state-error">
          <p>Applications could not be loaded.</p>
          <p className="rr-pipeline-state-detail">{error.message}</p>
        </div>
      ) : sorted.length === 0 ? (
        <div className="rr-pipeline-state">
          {statusFilter !== null ? (
            <>
              <p>No applications match the “{statusLabel(statusFilter)}” filter.</p>
              <button
                type="button"
                className="rr-pipeline-button"
                onClick={() => onFilterChange(null)}
              >
                Show all applications
              </button>
            </>
          ) : (
            <>
              <p>No applications yet.</p>
              <p className="rr-pipeline-state-detail">
                Applications you prepare from a retained role appear here.
              </p>
            </>
          )}
        </div>
      ) : (
        <>
          <ul className="rr-pipeline-list">
            {sorted.map((item) => (
              <BoardCard
                key={item.id}
                item={item}
                onOpen={onOpen}
                onDeleteRequest={setPendingDeleteId}
              />
            ))}
          </ul>
          <div className="rr-pipeline-paging">
            <p className="rr-pipeline-paging-count">
              Showing {sorted.length} of {total}
            </p>
            {hasMore && (
              <button
                type="button"
                className="rr-pipeline-button"
                onClick={onLoadMore}
                disabled={loading}
              >
                {loading ? "Loading…" : "Load more"}
              </button>
            )}
          </div>
          {loading && hasMore && (
            <p role="status" className="rr-pipeline-loading-more">
              Loading more applications…
            </p>
          )}
        </>
      )}

      {pendingItem !== null && (
        <ConfirmDialog
          title={`Delete application #${pendingItem.id}?`}
          body={
            <p>
              This permanently removes the application record
              {itemDisplay(pendingItem).linked
                ? ` for “${itemDisplay(pendingItem).title}”`
                : ""}
              , including its documents, notes, reminder and status history.
              This cannot be undone. Other applications and the vacancy catalog
              are not affected.
            </p>
          }
          confirmLabel="Delete permanently"
          cancelLabel="Keep application"
          onCancel={() => setPendingDeleteId(null)}
          onConfirm={() => {
            const id = pendingItem.id;
            setPendingDeleteId(null);
            onDelete(id);
          }}
        />
      )}
    </section>
  );
}

function BoardCard({
  item,
  onOpen,
  onDeleteRequest,
}: {
  item: ApplicationListItem;
  onOpen: (id: number) => void;
  onDeleteRequest: (id: number) => void;
}) {
  const display = itemDisplay(item);
  const pill = identityPill(item.identity_state);

  return (
    <li
      className={`rr-pipeline-card${display.linked ? "" : " rr-pipeline-card-unlinked"}`}
      data-testid={`application-card-${item.id}`}
    >
      <button
        type="button"
        className="rr-pipeline-card-main"
        onClick={() => onOpen(item.id)}
      >
        <Monogram
          employerLabel={display.employer}
          vacancyId={item.id}
          className="rr-pipeline-monogram"
        />
        <span className="rr-pipeline-card-body">
          {display.employer !== null && (
            <span className="rr-pipeline-card-employer">{display.employer}</span>
          )}
          <span className="rr-pipeline-card-title">{display.title}</span>
          {pill !== null && (
            <span
              className={`rr-pipeline-card-flag rr-pipeline-card-flag-${item.identity_state}`}
            >
              {pill}
            </span>
          )}
        </span>
        <span className="rr-pipeline-card-meta">
          <StatusPill status={item.status} />
          {item.reminder_date !== null ? (
            <span className="rr-pipeline-card-date">
              <CalendarIcon size={15} />
              <span className="rr-pipeline-visually-hidden">Reminder due </span>
              {formatDateOnly(item.reminder_date)}
            </span>
          ) : (
            <span className="rr-pipeline-card-date">
              Updated {formatInstantDate(item.updated_at)}
            </span>
          )}
          <Icon name="next" size={16} className="rr-pipeline-card-chevron" />
        </span>
      </button>
      <button
        type="button"
        className="rr-pipeline-card-delete"
        aria-label={`Delete application #${item.id}`}
        onClick={() => onDeleteRequest(item.id)}
      >
        <TrashIcon size={16} />
      </button>
    </li>
  );
}
