# ADR 0010. Application tracking, career profile and private document lifetime

Status: proposed for owner review (M07B task 01, migration `0009_applications`). Extends the user-record contract in [ADR 0004](0004-reconcilable-identity-and-removal.md) and the personal-decision pattern in [ADR 0008](0008-personal-vacancy-decisions.md); source-use rules in [ADR 0007](0007-source-use-by-acquisition-mode.md) and the private boundary in [ADR 0009](0009-private-mac-deployment.md) are unchanged.

Date: 2026-12-23.

## Decision

Track job applications as an **independent personal aggregate** beside — never inside — the vacancy catalog and the M07A review decisions. Keep a **singleton editable career profile** whose facts are the only evidence an application draft may snapshot. Freeze the shared contracts and schema in migration `0009` (additive over `0008`) and the typed ports in `roleradar/applications/`. No route is reachable until the integration tasks wire them.

### Durable identity

- An application is keyed by its **own stable private ID**, never by a catalog identity. `target_handle` stores the originally requested retained vacancy **handle** as a polymorphic reference (active, content-free or aliased) with deliberately **no foreign key** to `vacancies` — a merge deletes the absorbed handle row and leaves a `vacancy_aliases` row, which would break such a key (same reasoning as `vacancy_decisions`, ADR 0008).
- `anchor_occurrence_id` is the **captured occurrence anchor** — the only basis for automatically following the record to a current group. It is an indexed nullable FK to `source_occurrences` with **ON DELETE SET NULL**, so a retention purge or required erasure clears the pointer in the same transaction **without cascading loss of the owner's personal record** (ADR 0004/0007). The anchor follows the alias's own lawful anchor when acting through an alias; later catalog anchor changes never replace a captured anchor.
- **One application per unambiguous resolved target** is enforced at creation time under the shared advisory writer lock (transaction-level uniqueness), never by a database constraint: a later merge can legitimately make two previously separate applications resolve to the same current vacancy, and both stay independently visible. Applications are never auto-merged, never depend on a saved/dismissed decision, and never FK only to the current canonical vacancy.
- On lost association (anchor erased, handle content-free, or target withheld) the record survives as a **private unlinked entry**: notes, reminder date, status history and the draft snapshot remain; no catalog content, title, URL or link is retained or shown. There is no automatic reassignment or lookalike search.

### Private data

- **No provider payload, title, URL, generated copy of a listing, or inferred skill is ever stored in durable application or profile state.** The profile holds only the owner's independently authored material (display name, contact lines, summary, and ordered education/experience/skill facts with server-assigned stable `fact_id` values). The draft's evidence snapshot copies **only user-authored profile facts** (stable fact IDs + content) at a validated profile revision — catalog fields are never copied into snapshots.
- **Exactly which user-authored fields survive source disappearance:** notes, reminder date (date-only, no notifications), current status, the append-only status history, and the draft snapshot (selected profile facts, per-fact overrides, selected order, CV text, letter text/template, progress). What does **not** survive: the catalog association itself (the anchor pointer is cleared) and any catalog-derived display — an unlinked record shows no previous provider data.
- The profile is a **singleton** (CHECK id = 1) with an optimistic `revision`. An explicit **confirmed clear** nulls all content and sets `cleared_at` in the same revisioned write; drafts keep their independent snapshots, and the clear discloses that copies survive. Deletion of an owner's application record (with its draft and history) is always possible behind an explicit confirmation and revision check, and never touches the catalog or any other record.
- No application or profile text, receipt, basis or link appears in logs, URL query state, caches, browser storage or telemetry. Mutation input is never trusted for vacancy identity, availability or display text; every write re-derives identity under the writer lock through the read-only `IdentityPort`.

### Document lifetime

- A draft is **revisioned** and editable **only while status = preparing**. `preparing → applied` happens **only on explicit owner confirmation** (with a fresh basis revalidating the exact current target); submitted statuses (`applied`, `interview`, `offer`, `rejected`, `withdrawn`) accept **explicit correction among themselves** but **never regress into an editable draft** — the draft row freezes as the submitted snapshot.
- Status history is **append-only, UTC, and atomic** with the status change. A correction appends one new event; an idempotent retry of the current status appends **no duplicate event**. CV and letter are optional; a missing document requires explicit acknowledgment before handoff. Notes and reminder dates remain editable in every status; date-only reminders carry no notifications. Downloads render locally (print-to-PDF via local HTML); no LLM, upload service, automated submission, scraping, analytics or PDF parsing.
- **One evidence snapshot per draft**: a deliberate capture validates the profile revision against the current profile and replaces the prior snapshot atomically. A later profile edit or clear never alters a submitted document.

### Schema and migration guarantees

Migration `0009_applications` is strictly **additive** over `0008_vacancy_decisions` (four new tables: `career_profile`, `applications`, `application_drafts`, `application_status_events`); it changes no existing table. Constraints enforce the status/progress value sets and the profile singleton; indexes provide deterministic newest-first listing and append-only history order. The **downgrade refuses while any new table is populated** — no destructive downgrade of populated tables — and drops only the new tables once empty. Upgrade from a populated prior schema, repeat-head idempotence, FK erasure (SET NULL without record loss), cold start and same-lineage restore are covered by `tests/test_m07b_contract_schema.py`.

## Scope boundary

This ADR freezes contracts, ports and schema only. It changes no acquisition, ranking, provider-rights, hosted-access or provenance behavior, adds no endpoint on the task-01 branch, and introduces no new runtime dependency, state framework or external service. Route implementation (task 06), the identity port (task 04), the service (task 05) and the frontend features (tasks 07-12) consume the frozen seam; integration (tasks 13-15) wires and verifies them.
