# M07A focused correctness closeout — post-merge review of `97c6961` (2026-12-07)

- Base: main `97c6961` (M07A merged via PR [#25](https://github.com/tristrange/roleradar/pull/25); both post-merge CI workflows passed)
- Scope: the three remaining correctness concerns from the post-merge review. Each was **reproduced with a failing test before fixing** (all ten new tests in `tests/test_m07a_correctness_closeout.py` failed on `97c6961` for the buggy paths, then passed after the fix).
- Changes: [roleradar/api/review.py](/Users/thomasstrange/Documents/projects/roleradar/roleradar/api/review.py), [roleradar/catalog/decisions.py](/Users/thomasstrange/Documents/projects/roleradar/roleradar/catalog/decisions.py), [roleradar/api/app.py](/Users/thomasstrange/Documents/projects/roleradar/roleradar/api/app.py) (one call site), plus the new test file
- Status: prepared as a focused PR for Codex review — **not merged**. No application tracking, no new providers, no LLM inference, no scheduler startup; ADR 0008, migration `0008_vacancy_decisions`, retention boundaries, mode-C isolation and user-facing behavior are unchanged.

## Finding 1 — Undo receipt concurrency (`ReviewWriter.undo`)

**Reproduced.** `undo()` retrieved and validated the held receipt (token match, consumption, ten-minute expiry) *before* acquiring the shared writer lock. An interleaved committed review change could therefore replace the receipt before Undo obtained the lock, and a concurrent duplicate Undo could pass the consumption check before the first one consumed it.

- `test_undo_rejects_receipt_replaced_by_newer_committed_action`: an Undo paused at the lock-acquisition seam while a committed save on another vacancy replaces the receipt. On `97c6961` the undo still applied (deleting the still-valid first decision); after the fix it answers typed `409 unknown_receipt` and both committed decisions stay intact.
- `test_concurrent_duplicate_undo_applies_exactly_once`: two duplicate Undo attempts for one restore receipt, the second entering the lock path only after the first fully completed. On `97c6961` the undo applied twice (the cleared decision was recreated as two duplicate rows); after the fix exactly one undo applies (`changed=True`), the duplicate is a no-op (`changed=False`), and the receipt is consumed.

Both regressions drive one `ReviewWriter` directly from two threads with event gates at the `_acquire` seam — deterministic, no sleeps, single-process `serve` scope preserved.

**Resolution.** `undo()` now takes the writer lock first and revalidates the receipt's identity (token), current ownership (still the held receipt), consumption state and expiration *under the lock*, before opening the transaction. The single-process receipt contract and the transaction semantics are unchanged: the receipt is still held only in the local API process, consumed after commit under the lock, replaced by the next committed change, forgotten on restart, and never in browser storage, the URL or the database. Only the malformed-input `422` stays outside the lock (it touches no shared state); a busy lock now answers `503 writer_busy` before the receipt checks, which the existing writer-coordination test already accepts.

## Finding 2 — Identical-request retries (`_apply_vacancy`, `_apply_decision`)

**Reproduced.** The cached-success path for a retry of the latest identical committed request keyed only on the request key, an unconsumed receipt, and the *displayed* desired state still matching. It bypassed changed identity/association preconditions and receipt expiry: on `97c6961`, retries after an interleaved merge, split or retention replan returned `200` cached success with the old receipt even though the recorded post-action identity no longer matched, and a retry past the ten-minute life still handed out the dead receipt.

**Resolution.** Under the writer lock, cached success (or its receipt) is now returned only when all of these hold: the request key matches the latest committed request, the receipt is still live (unconsumed **and** within its ten-minute life — `_live_receipt`), the recorded post-action context still matches (`_vacancy_context_intact`: handle/canonical/member/anchor identity plus the expected affected decision set; `_reference_context_intact`: handle status plus the captured occurrence's current canonical group and members via the existing `decision_association_context` machinery), and the desired state still matches. Otherwise the retry is a typed `409 stale_basis` (vacancy) or `404 unknown_target` (decision), requiring a fresh read.

**Coverage** (all in `tests/test_m07a_correctness_closeout.py`):

| Scenario | Retry result after the fix |
| --- | --- |
| Interleaved merge (real planner) | `409 stale_basis`; decision intact; receipt also stale for Undo; fresh-basis control succeeds as a no-op without the stale receipt |
| Interleaved split (real planner, anchor-pinned handle) | `409 stale_basis`; fresh-basis control succeeds |
| Retention change (expired member purged, membership settles) | `409 stale_basis`; captured anchor and decision row intact |
| Receipt expired (>10 min) | `409 stale_basis`; expired receipt never returned; fresh-basis no-op repeat carries `undo_receipt: null`; Undo of the dead receipt is `409 receipt_expired` |
| After Undo consumed the receipt | Replay is a fresh committed change with a **new** receipt — the consumed one is never re-issued (and is `unknown_receipt` once replaced) |
| Decision clear, then association moved | `404 unknown_target`; Undo of that receipt is `409 stale_receipt` |
| Decision clear, then receipt expired | `404 unknown_target`; Undo is `409 receipt_expired` |
| Legitimate lost-response controls | Identical retry within the receipt life still returns the prior success and receipt on both endpoints (also covered by the pre-existing `test_desired_state_repeat_is_noop_and_identical_retry_returns_prior_receipt` and `test_reference_restore_retry_after_lost_response_returns_prior_receipt`) |

## Finding 3 — Reference action bases (`decision_basis_payload`)

**Investigated and reproduced.** The reference action basis bound only the decision ID, handle, status, reason and state. Changed canonical membership can leave those coarse fields unchanged: e.g. a decision whose captured occurrence moves from one content-free group to another stays `reference_only` / `details_unavailable` (same status, reason, handle, state) while its canonical group and member set change — on `97c6961` the stale basis still cleared the reference (`200`). The same gap exists for an unresolved `anchor_erased` reference whose handle becomes an alias of an active target.

**Resolution.** `decision_basis_payload(session, resolved)` now also binds the complete captured occurrence association by reusing the existing `decision_association_context` machinery (handle status + anchor's current canonical group and member IDs). The bases stay compact, opaque and HMAC-signed, and contain only local IDs — no provider-owned content. On write, the payload is re-derived under the lock and compared, so an interleaved association change is now `409 stale_basis` even when the coarse resolution status is unchanged.

**Targeted regression.** `test_reference_action_stale_after_association_move_with_same_coarse_status`: a reference-only decision in one content-free group is moved to a second content-free group (coarse fields provably unchanged — the review row still shows `Details unavailable`); the stale basis is rejected `409 stale_basis` and the reference is not cleared, while a freshly issued basis clears it (`200`).

## Verification (exact commands and results, 2026-12-07, disposable PostgreSQL 17)

```sh
uv run ruff format --check
# → 182 files already formatted
uv run ruff check
# → All checks passed!
uv run mypy
# → Success: no issues found in 51 source files
IGNORES=(--ignore="tests/test_m03c_availability 2.py" --ignore="tests/test_m03c_failures 2.py" \
         --ignore="tests/test_m03c_ops 2.py" --ignore="tests/test_m03c_report 2.py")
uv run pytest -p no:cacheprovider "${IGNORES[@]}"
# → 974 passed, 32 warnings in 30.37s   (964 at merge + 10 new closeout tests;
#    the four ignored files are the pre-existing untracked " 2" duplicates, broken on main too)
# Clean-database migration check (CI parity):
#   CREATE DATABASE roleradar_closeout_check; alembic upgrade head  → 0008_vacancy_decisions
#   alembic upgrade head (again) → no-op; alembic current → 0008_vacancy_decisions (head)
cd frontend
npm run typecheck        # errors only in the pre-existing untracked "src/App.test 2.tsx" (as on main)
npx vitest run --exclude '**/App.test 2.tsx' --exclude '**/node_modules/**'
# → 96 passed (96)
npm run build            # → ✓ built (index-BwNZFJqa.js, 307.00 kB)
```

All tests use synthetic fixtures and mocked transports; review reads/writes make zero provider requests. No database content changed (no new migration): the fixes are read-path validation and basis-payload binding only.

## Preserved invariants

- ADR 0008 contract unchanged (single decision row per personal decision, captured occurrence anchor, no provider content in decisions or bases/receipts); receipts stay in-process, ten-minute life, replaced on the next committed change, consumed by Undo, forgotten on restart.
- Migration `0008_vacancy_decisions` and retention boundaries untouched (verified: clean-DB double upgrade to head; existing retention/erasure tests pass).
- Mode-C isolation untouched: live results still get no review actions, no durable references; `test_review_makes_zero_provider_requests_and_persists_no_live_content` and `test_live_ordinal_cannot_address_a_review_target` pass.
- User-facing behavior unchanged: same routes, same typed errors, same desired-state semantics; the only behavioral tightening is that stale retries/undos now answer typed `409`/`404` instead of acting on replaced or stale context.
- No application tracking, no new providers, no LLM inference, no scheduler startup. Not merged — prepared for Codex review.

## Test inventory added (`tests/test_m07a_correctness_closeout.py`, 10 tests)

1. `test_undo_rejects_receipt_replaced_by_newer_committed_action` (finding 1)
2. `test_concurrent_duplicate_undo_applies_exactly_once` (finding 1)
3. `test_vacancy_retry_after_interleaved_merge_is_stale_not_cached` (finding 2)
4. `test_vacancy_retry_after_interleaved_split_is_stale_not_cached` (finding 2)
5. `test_vacancy_retry_after_retention_replan_is_stale_not_cached` (finding 2)
6. `test_vacancy_retry_after_receipt_expiry_is_stale_and_receipt_not_returned` (finding 2)
7. `test_vacancy_replay_after_undo_is_a_fresh_change_never_a_consumed_receipt` (finding 2, consumption control)
8. `test_decision_retry_after_association_change_is_rejected` (finding 2)
9. `test_decision_retry_after_receipt_expiry_is_rejected` (finding 2)
10. `test_reference_action_stale_after_association_move_with_same_coarse_status` (finding 3)
