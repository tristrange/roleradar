# M07A personal vacancy review — completion report (2026-12-07)

- Branch: `feat/m07a-personal-vacancy-review` (PR [#25](https://github.com/tristrange/roleradar/pull/25)); Codex review findings resolved on the branch
- Base: main `0e05dbc` (M05D + M06A.2 merged, both post-merge workflows passing)
- Commits: `fa1ce19` (approved planning docs preserved from `docs/m07a-personal-vacancy-review`), `a1a8c92` (backend, ADR 0008), `c85581b` (frontend), `cd9e838` (320px wrap fix + detail badge dedup), plus this report and docs commit
- Design: [brief](07a-personal-vacancy-review.md) · [ADR 0008](../decisions/0008-personal-vacancy-decisions.md)
- Migration revision: `0008_vacancy_decisions` (after `0007_live_embargoes`), verified on fresh install, upgrade from `0007`, and a second upgrade to head
- Status: **merged on main at `97c6961`** (PR [#25](https://github.com/tristrange/roleradar/pull/25)); both post-merge CI workflows passed. Post-merge focused correctness closeout: [07a-focused-correctness-closeout-2026-12-07.md](07a-focused-correctness-closeout-2026-12-07.md). Scheduled acquisition untouched, zero provider requests, no LLM inference

## 1. Data model and migration

One new table, `vacancy_decisions` ([roleradar/models.py:606](/Users/thomasstrange/Documents/projects/roleradar/roleradar/models.py#L606), migration [alembic/versions/0008_vacancy_decisions.py](/Users/thomasstrange/Documents/projects/roleradar/alembic/versions/0008_vacancy_decisions.py)):

| Column | Type | Notes |
| --- | --- | --- |
| `id` | BigInteger PK | never reused; Undo recreates cleared rows with fresh IDs and the original `decided_at` |
| `state` | String(20) | CHECK constraint `saved \| dismissed` only — "unreviewed" is the absence of a row |
| `decided_at` | timestamptz | UTC decision time |
| `vacancy_id` | BigInteger, indexed, **no FK** | the original requested handle — a polymorphic reference (active, content-free, or alias handle); a merge deletes the absorbed handle row, which is exactly why a FK would break |
| `occurrence_id` | BigInteger FK → `source_occurrences`, nullable, `ON DELETE SET NULL`, indexed | the occurrence anchor captured at decision time; the retention purge clears the pointer in the same transaction |

No provider-owned content (title, employer, provider ID, URL, description, rank, eligibility, availability) is ever stored in the decision row — enforced and asserted by `test_decision_rows_contain_no_provider_content`. User-owned decision data stays separate from provider-owned catalog content.

## 2. API contracts

All routes under the existing app; mutations are guarded (loopback Host required, exact same Origin when present — null/malformed/cross-origin → 403, body ≤ 16 KiB → 413, JSON only → 415, sanitized validation errors → 422). `/jobs*`, `/jobs/{id}` and `/review*` responses carry `Cache-Control: no-store`, including error responses. `serve` refuses a non-loopback bind host (exit 2).

| Route | Contract |
| --- | --- |
| `GET /review?tab=saved\|dismissed\|conflicts&limit≤100&offset≥0` | One clock/snapshot; `counts` (saved/dismissed/conflicts) computed at that clock; rows sorted by latest `decided_at` desc with a stable tiebreak; `total`, `limit`, `offset`, `now` page fields |
| `PUT /review/vacancies/{job_id}` | Body `{state: saved\|dismissed\|unreviewed, basis}`; `saved`/`dismissed` only on an eligible unreviewed vacancy; `unreviewed` clears the resolved group (atomic conflict restore) |
| `PUT /review/decisions/{decision_id}` | Body `{state: "unreviewed", basis}`; clears one currently reference-only decision; cannot change an association or clear a newly resolved group |
| `POST /review/undo` | Body `{receipt}`; reverts exactly the last committed review change while the receipt and its preconditions hold |
| `GET /jobs`, `GET /jobs/{id}` | Each row carries `personal_state` (`saved`/`dismissed`/`conflict`/`unreviewed`) and an opaque `action_basis`; effective dismissals are excluded **before** total, ordering and pagination in both Browse and For You |

Typed errors: 404 `unknown_target`, 409 `stale_basis` / `invalid_basis` (basis re-derived under the writer lock and compared — catches stale bases after another decision, an interleaved merge/split/purge, or an identity change before Undo), 422 `invalid_request`, 503 `writer_busy` (nonblocking ingestion writer lock held; reads keep working), plus the guard 403/413/415.

The opaque action basis is `v1.<b64url(payload)>.<b64url(HMAC-SHA256)>` with a per-process key; the payload binds kind, requested handle, canonical target, member IDs, anchor and affected decisions. Undo receipts are random in-process tokens with a ten-minute life, replaced on the next commit, consumed on undo (repeat = no-op 200), and forgotten on restart — verified by `test_state_persists_across_app_restart_and_receipts_are_forgotten`.

## 3. Identity behavior (ADR 0008)

Resolution lives in [roleradar/catalog/decisions.py](/Users/thomasstrange/Documents/projects/roleradar/roleradar/catalog/decisions.py):

- The **captured occurrence's current group membership** is the only automatic basis for following a decision to a canonical group. The anchor is never replaced by a later catalog anchor.
- An ambiguous (`review_needed`) alias blocks the action and marks the decision as needing review — a decision is never silently transferred to an unrelated vacancy.
- A group whose persisted members are all retention-hidden resolves **SUSPENDED** ("Awaiting retention cleanup"); a content-free group or handle resolves **REFERENCE_ONLY** ("Details unavailable"); a cleared anchor resolves as an unresolved reference ("Reference needs review"). Effective dismissal = a resolved group where **all** decisions are dismissed; conflicts and unlinked references leave the vacancy visible in discovery.
- Canonical merges and splits are exercised with the real planner: merge saved+unreviewed in both handle orders, two agreeing decisions collapse to one group (restore + group Undo), saved+dismissed creates a reviewable conflict that stays discoverable, split without clearing the conflict resolves each record by its own captured occurrence, alias actions capture the exact requested handle, a purged anchor leaves a safely detached reference (`ON DELETE SET NULL` + explicit pointer clear in the purge transaction).
- Writer coordination: every mutation takes the nonblocking ingestion writer lock (reconcile excluded) inside one transaction; a failed multi-record change rolls back entirely with no success receipt; an interleaved merge is rejected `stale_basis`.

## 4. Verification (exact commands and results)

All against disposable PostgreSQL 17 (`docker compose`, database `roleradar_test` + throwaway UI databases). Provider HTTP fully mocked; the UI screenshots use a synthetic seeded database (`roleradar_m07a_ui`, 12 synthetic vacancies, 5 decisions). Four pre-existing untracked `tests/test_m03c_* 2.py` duplicates are broken on main too and were excluded from the run; they are not part of this branch.

```sh
uv run ruff format --check   # 188 files already formatted
uv run ruff check            # All checks passed!
uv run mypy                  # Success: no issues found in 51 source files
IGNORES=(--ignore="tests/test_m03c_availability 2.py" --ignore="tests/test_m03c_failures 2.py" \
         --ignore="tests/test_m03c_ops 2.py" --ignore="tests/test_m03c_report 2.py")
uv run pytest -p no:cacheprovider "${IGNORES[@]}"
# → 964 passed, 32 warnings in 29.72s  (42 new M07A tests, listed in Appendix A)
cd frontend
npx tsc --noEmit -p tsconfig.json   # only pre-existing errors in untracked "src/App.test 2.tsx"
npx vitest run --exclude '**/App.test 2.tsx' --exclude '**/node_modules/**'
# → 96 passed (82 existing + 14 Review tests)
npm run build               # ✓ built (index-mFkGyGn8.js, 305.45 kB)
```

Migration checks: `alembic upgrade head` on a fresh database, `0007 → 0008` upgrade preserving the catalog with an empty decision table, and a second upgrade to head — covered by [tests/test_migration_m07a.py](/Users/thomasstrange/Documents/projects/roleradar/tests/test_migration_m07a.py) (`test_clean_upgrade_to_head_twice_and_table_shape`, `test_upgrade_from_0007_preserves_catalog_and_starts_empty`, `test_consistent_backup_restored_into_isolated_db_preserves_decisions`).

### Backup and recovery (isolated)

A consistent same-catalog `pg_dump --no-owner --no-privileges` of the synthetic `roleradar_m07a_ui` database (migration-current at `0008_vacancy_decisions`, 12 vacancies, 6 decision rows) was restored with `psql -v ON_ERROR_STOP=1` into a fresh isolated database `roleradar_m07a_restore` on the same disposable PostgreSQL container. Verification:

- Identical decision content: 6 rows, 5 distinct handles, states `dismissed,dismissed,saved,saved,saved,saved` in both databases; `alembic_version` = `0008_vacancy_decisions` in both; 12 vacancies in both.
- A second app instance served from the restored database only: `GET /health` → ok; `GET /review` → counts `{saved: 3, dismissed: 1, conflicts: 1}` identical to the source; `GET /jobs?limit=3` → `total: 11` (12 minus one effective dismissal — dismissal filtering before totals works on the restored copy) with `personal_state` carried on rows.
- The test-suite TEMPLATE-copy restore (`test_consistent_backup_restored_into_isolated_db_preserves_decisions`) covers decision IDs and alias interpretation in isolation. Per ADR 0008, an old snapshot that could resurrect restricted content stays offline or is scrubbed; a purged anchor stays safely detached after restore (pointer is NULL, decision remains a reference).

### No-transient-content scan

`test_review_makes_zero_provider_requests_and_persists_no_live_content` and `test_live_ordinal_cannot_address_a_review_target` assert that review reads/mutations make zero provider HTTP calls, that mode-C live results create no `vacancy_decisions` rows, no canonical vacancies, no identity edges and no provider references, and that a coincident live ordinal cannot address a review target. Existing acquisition permissions, request accounting, expiry and embargo behavior are unchanged (no new outbound code paths). **Scan result: clean.**

### Rendered production UI (headless Chrome against the production build, synthetic data)

Widths 1280 / 768 / 390 / 320 CSS px, light and dark, keyboard-reachable native buttons with `aria-expanded`/`aria-controls`, focus moved to the next surviving row after a dismissal, `aria-live` announcements, and Undo visible in the page and inside the detail dialog. Horizontal scrollWidth equals the viewport at every width with the review disclosure open (320px regression fixed in `cd9e838`: the panel is a sibling of the toggle inside the wrapping row, verified `scrollWidth = 320` open and closed).

| Screenshot | View |
| --- | --- |
| ![Browse 1280 light, actions open](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/01-browse-1280-light-actions-open.png) | Browse 1280 light, row disclosure open |
| ![Browse 1280 light, saved + undo](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/02-browse-1280-light-saved-undo.png) | Save from a row, Undo pill visible |
| ![Review saved 1280 light](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/03-review-saved-1280-light.png) | Review destination, Saved tab |
| ![Review conflicts 1280 light](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/04-review-conflicts-1280-light.png) | Conflicts tab |
| ![Review saved 1280 dark](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/05-review-saved-1280-dark.png) | Review 1280 dark |
| ![Browse 768 light](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/06-browse-768-light.png) | Browse 768 light |
| ![Browse 390 dark, actions open](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/07-browse-390-dark-actions-open.png) | Browse 390 dark, disclosure open |
| ![Browse 320 light, actions open](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/08-browse-320-light-actions-open.png) | Browse 320 light, disclosure open (no overflow) |
| ![Detail 1280 light, review section + in-dialog undo](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/09-detail-1280-light-review-section.png) | Detail dialog with Review section and Undo |
| ![Browse 320 light, saved + undo](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/10-browse-320-light-saved-undo.png) | 320px save with "Saved Security Engineer." + Undo |
| ![Review 320 dark](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/11-review-320-dark.png) | Review 320 dark |
| ![Detail 390 dark](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/12-detail-390-dark-review-section.png) | Detail dialog 390 dark |
| ![Review 768 dark, conflicts](/Users/thomasstrange/Documents/projects/roleradar/docs/milestones/assets/m07a/13-review-768-dark-conflicts.png) | Review 768 dark, Conflicts tab |

Live search shows the note "Live results are temporary. Save and dismiss are available for vacancies in your catalog." — no controls, no persistence from mode C.

## 5. Known limitations

- Undo receipts are in-process only: a restart forgets them (by design, ADR 0008), so Undo after an app restart is a 422, not an error — the decision itself persists.
- The action basis key is per-process; a basis issued before a restart is invalid after it (409 `invalid_basis`), which is intentional tamper resistance, not a bug.
- Review rows for SUSPENDED groups render "Awaiting retention cleanup" until the locked purge + replan runs; no automatic resolution is attempted.
- Reference-only and unresolved decisions are listed in Review but cannot be actioned through the vacancy route; only the dedicated decision route can clear a reference-only decision.
- The Review list sorts by latest `decided_at`; within one group the tiebreak is stable (state, handle) but not user-configurable.
- The four untracked `tests/test_m03c_* 2.py` duplicates predate this branch, are broken on main, and were left untouched (not committed).

## 6. Codex review findings and resolutions

PR [#25](https://github.com/tristrange/roleradar/pull/25) was reviewed by Codex (five P2 findings, all substantive, all fixed on the branch):

| Finding | Resolution |
| --- | --- |
| Dev proxy rewrote Host (`changeOrigin`) while the browser Origin stayed at `localhost:5173`, so every dev-proxy review mutation 403'd | `frontend/vite.config.ts` no longer sets `changeOrigin`; the browser's own loopback Host/Origin pair is forwarded unchanged and matches the backend guard. Regression test `test_review_mutation_accepts_matching_loopback_dev_proxy_pair` encodes the accepted dev-proxy pair and the still-rejected mismatched pair |
| Detail actions posted to the canonical `job.id` while the basis is bound to the requested alias handle → 409 on aliased detail links | `JobDetail.tsx` now mutates `job.resolved_from ?? job.id`; test asserts the PUT targets the alias handle |
| Review pending keys stayed set after a rejected restore, disabling the row's Restore permanently | `ReviewView.tsx` releases the pending key when the action settles with a failure (`onActEnd`); test asserts the button is re-enabled after a 503 |
| A lost success response was treated as a definitive failure without rereading server state | `reviewActions.ts` distinguishes `ApiError` (definite rejection) from transport errors (uncertain): on uncertain it refetches list/detail (`bump()`) before announcing; same for Undo. Test asserts a refetch follows the failed PUT |
| Decision-kind Undo revalidated only the coarse `handle_status`, so a purge+replan moving the captured occurrence could silently recreate the decision against a changed group | `decision_association_context()` (catalog/decisions.py) captures handle status + anchor's current canon/members at action time; `_apply_undo` revalidates it under the writer lock and returns 409 `stale_receipt` on mismatch. Tests: `test_decision_undo_after_association_move_is_stale` (409, nothing recreated) and `test_decision_undo_with_unchanged_association_still_works` (control) |

Codex re-reviewed `c79b87a` and raised two further P2s, also fixed:

| Finding | Resolution |
| --- | --- |
| A stale/invalid-basis 409 never triggered a refetch, so retrying repeated the same 409 indefinitely | `reviewActions.ts` calls `bump()` on any 409 `ApiError` (act and undo), refreshing the issued bases; test: stale-409 → refetch → retry succeeds with the fresh basis |
| Collapsing the detail disclosure unmounted the focused action button and the post-mutation refetch could drop focus to `<body>`, outside the dialog's trap | `ReviewActions` moves focus to the surviving toggle on collapse (detail variant), and `JobDetail` restores focus to the review toggle after the reconciliation refetch (waiting for the refetched job so the toggle exists); test asserts focus is the toggle inside the dialog |

A third Codex pass raised two more P2s, also fixed:

| Finding | Resolution |
| --- | --- |
| A committed reference restore whose response was lost returned 404 on an identical retry instead of the prior success + receipt | `_apply_decision` recognizes a retry of the latest identical committed request (`request_key` match with a held receipt) and returns the prior success with the receipt; test `test_reference_restore_retry_after_lost_response_returns_prior_receipt` covers retry + Undo |
| A successful Restore in the Review list unmounted the focused row and dropped focus to `<body>` | `ReviewView` recovers focus to the results heading after list reconciliation when focus fell to the body; test asserts focus lands on the heading after the row is removed |

After all fixes: backend 964 passed (ruff format/check, mypy clean), frontend 96 passed (tsc clean apart from the pre-existing untracked `App.test 2.tsx` junk), production build OK, and PR CI is green (6/6 checks: ci test, ci frontend, CodeQL python/actions/javascript-typescript). The stale untracked `" 2"` duplicate files that were briefly committed by accident are removed from the branch again and excluded locally via `.git/info/exclude`; they remain untracked on disk exactly as on main.

## 7. Remaining review gates

1. Codex review findings resolved on the branch (see above); PR [#25](https://github.com/tristrange/roleradar/pull/25) was merged at `97c6961` after review.
2. Owner acceptance of ADR 0008 status change to "implemented" — recorded in [ADR 0008](../decisions/0008-personal-vacancy-decisions.md).
3. **Merged at `97c6961`.** No scheduled acquisition started, no provider requests made, no LLM inference added. The seven-day scheduler evaluation remains a separate owner-approved activity. The post-merge focused correctness closeout is recorded separately: [07a-focused-correctness-closeout-2026-12-07.md](07a-focused-correctness-closeout-2026-12-07.md).

## Appendix A — M07A test inventory (42 tests, all passing)

- `tests/test_m07a_review.py` (15): row state/basis, save from row+detail keeping discovery position, dismiss hiding from both discovery modes, restore + undo of save/dismiss, idempotent repeats and identical-retry receipts, undo never overwrites a newer decision, receipt expiry, stable counts/pagination, dismissal on page boundary, origin/loopback/size/body guard rejections, no-store + forgery rejection, zero provider requests + no live persistence, live-ordinal targeting blocked.
- `tests/test_m07a_identity.py` (9): merges (both handle orders, agreeing decisions, saved+dismissed conflict), split with conflict, alias action/anchor capture, ambiguous alias block, anchor never replaced, purged anchor detach + purge pointer clear, content-free reference rendering.
- `tests/test_m07a_lifecycle.py` (10): availability labels on review rows, writer-lock 503 with working reads, no ingestion-run side effects, full rollback on failure, stale rejection on interleaved merge, persistence across restart with forgotten receipts, stale undo after identity change, decision-kind undo stale after the captured occurrence moves groups, decision-kind undo control with unchanged association, reference-restore retry after a lost response returns the prior receipt.
- `tests/test_m07a_ops.py` (5): loopback bind validation, lawful claims after partial erasure, linkless/stale rows stay reviewable, counts/now/page fields, no provider content in decision rows.
- `tests/test_migration_m07a.py` (3): clean upgrade to head twice + table shape, upgrade from `0007` preserving the catalog, consistent backup restored into an isolated DB preserving decisions.

Round four (one P2, fixed): `DiscoveryView` now recovers focus to the acted-on row's review toggle after a non-removing Save/Restore reconciles (results-heading fallback), and refocuses immediately on a definite rejection; test asserts focus returns to the row's toggle. Final state: backend 964 passed, frontend 96 passed, ruff/mypy/tsc clean, PR CI 6/6 green.
