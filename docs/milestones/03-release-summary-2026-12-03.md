# M03 release summary — identity and lifecycle — 2026-12-03

M03 is implemented across three review batches: **M03A merged (`1ddb418`)**, **M03B merged (`ea185bb`)**, **M03C merged (`03f6839`)**. Brief: [03-identity-and-lifecycle.md](03-identity-and-lifecycle.md); decisions: [ADR 0004](../decisions/0004-reconcilable-identity-and-removal.md), [ADR 0005](../decisions/0005-availability-evidence.md); batch reports: [M03A](03a-identity-and-erasure-report-2026-12-03.md), [M03B](03b-availability-and-discovery-report-2026-12-03.md), [M03C](03c-operational-closeout-report-2026-12-03.md).

## What M03 delivered

- **Identity (M03A):** one shared locked partition planner serves ingest, reconcile, corrections and purge; automatic links only on strong posting-level evidence (upstream board ID, typed allowlisted ATS posting URL, canonical employer listing URL); durable rejections block re-application including transitive bridges; stable handles with resolvable aliases and content-free unresolved state; typed minimal match evidence; allowlisted removal audit with restricted-data scrubbing; Himalayas excluded from auto-matching with expiry-driven erasure enforced at write and read time.
- **Availability and discovery (M03B):** typed latest facts per occurrence (observation, direct status with receipt/response/effective times, attempt health, validated board omission/unlisting, expiry) plus trusted board coverage and synthetic-only vacancy-closure facts; canonical projection at read time with one clock and one snapshot; validated Ashby snapshots with quarantine; Jobicy batch status inside the source's own eligible pass; shared request-limit groups; availability-aware API + dashboard inspection mode.
- **Operational closeout (M03C):** failure isolation (adapter errors contained and sanitized, infrastructure failures stop the pass and are never misreported), availability corrections (bounded closed-listing recheck policy, aged-active fallback ordering, canonical closure no longer ages out, linkless vacancies inspect-only), corrected evaluation report (measured facts only, explicit denominators, no sleep attribution), launchd scheduler wrapper with explicit start/stop and an ensure-stopped guard before migrations.

## Release evaluation (identity, reviewed release set)

| Set | Pairs | TP | FP | FN | TN | Precision | Recall | Unresolved | Rule version |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Synthetic labelled set (in Git) | 33 | 14 | 0 | 0 | 17 | 1.0 | 1.0 | 0 (2 indeterminate pairs excluded from denominators) | m03a.1 |
| Real-example private review (aggregate only, no provider content committed) | 1 predicted merge + 8 sampled non-merged pairs | 1 | 0 | not measurable (limitation stated) | 8 | — | — | 0 | m03a.1 |

Requirement met: **zero false automatic merges and no unreviewed predicted merge in the reviewed release set, with demonstrated supported true positives.** A synthetic-only result establishes behavior on that set; it cannot estimate market-wide precision. Sample composition and limitations are detailed in the M03C report §6.

## Lifecycle

Snapshot/status/availability fixture matrix (25 tests across `test_m03b_snapshots.py`, `test_m03b_status.py`, `test_m03c_availability.py`) passes with **zero false closure transitions**: failed/partial/filtered/empty/suspicious snapshots never close; listing-level closure never becomes canonical closure; confirmed canonical closure persists and only newer conflicting authority forces recheck; reopening requires fresh explicit evidence.

## Operational evidence (actual, not implied)

Recorded window 2026-12-02 16:51 → 2026-12-03 19:12 UTC (~26.4 h): 49 runs, 48 completed, 1 failed/interrupted, completion 98% (48/49), 0 retries, 47 ledger requests, 0 retention removals, Jobicy verification 1 batch / 53 IDs / 0 failures (reported separately). Longest observed gap 7.6 h. Documented interruptions: scheduler process absent 17:24–18:17 UTC (no cause assigned) and stopped since 19:12 UTC; all run/ledger evidence preserved. The seven-day evaluation remains open and non-blocking; the M03C launchd wrapper supports a detached scheduler once installed and started. Installation and live behavior have yet to be verified.

## Verification (branch, 2026-12-03 UTC)

ruff format 98 files, ruff check clean, mypy strict clean (37 files), **329 backend tests passed** (main baseline 312 + 17 M03C), frontend npm ci + typecheck + 19 tests + build green, clean PostgreSQL 17 migration to head run twice (no schema change in M03C). These were the implementation-branch results before Codex review and merge.

## Next

M04 per the [review brief](04-danish-employer-expansion.md): verified namespace/vendor/tenant/region mappings, Copenhagen-first employer registry, reusable ATS adapters, shared pacing, incremental relevant Danish yield, then deterministic ranking once coverage suffices.
