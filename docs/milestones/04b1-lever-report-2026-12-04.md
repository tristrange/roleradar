# M04B1 completion report — Lever — 2026-12-04 UTC

Implementation branch: `feat/m04b1-lever`, base `c90f0fe` (reviewed M04A on merged
M03C `03f6839`). Brief: [04b-lever-and-greenhouse.md](04b-lever-and-greenhouse.md)
(B1 only; Greenhouse is B2 and untouched). Decision: [ADR 0006](../decisions/0006-employer-board-identity.md).
Source register: [SOURCES.md](../SOURCES.md) "M04B1 Lever" section. For Codex review;
**not merged** — the owner authorizes merge/deployment.

## 1. What was implemented (Lever only)

- **Lever Postings API adapter** (`roleradar/providers/lever.py`, kind `lever`,
  registered in `roleradar/providers/base.py`) with reusable **global**
  (`https://api.lever.co/v0/postings/{tenant}`) and **EU**
  (`https://api.eu.lever.co/v0/postings/{tenant}`) endpoint profiles from the
  registry vendor profile. Keyless documented GET, always **ungrouped and
  unfiltered**: the adapter only ever sends `mode=json&skip=N&limit=M`; config
  validation rejects any scope parameter on a Lever source (the documented
  `location`/`team`/`department`/`commitment`/`level`/`group` filters would
  silently narrow scope). The JSON list response is a **bare array** (no
  envelope/total/`hasNextPage`/stable ordering/atomic snapshot): pagination
  advances by the rows actually received (`skip += len(page)`), only a fully
  empty page terminates, and a short page triggers exactly one terminal check.
  Forward progress is validated (canonical non-negative-integer positions
  only; the runner's `repeated_cursor` guard applies). Bounds: page size 50
  (hard cap 100), **3 MB decoded-payload cap** read through a capped stream
  before JSON decoding, rows-per-page validated against the requested `limit`,
  plus the runner's request/run-budget caps and the shared
  `lever-postings-api` request group (both API hosts, 30 s minimum interval,
  20 requests / 60 s window — Lever documents no public GET quota, so this is
  RoleRadar pacing shared provider-wide across instances).
- **Field policy (allowed fields only; everything else discarded at the
  mapping boundary):** public posting `id` (kept separate from any
  requisition/display name), `text`, `hostedUrl` + `applyUrl` (original listing
  and application links preserved unchanged), `categories.location` (primary
  workplace location), `categories.allLocations` (primary + alternates as
  geography evidence), `country`, `categories.commitment` (employment type as
  claimed), `workplaceType` (`on-site`/`onsite`/`hybrid`/`remote`; missing,
  `unspecified` or conflicting values stay UNKNOWN). Description bodies,
  `lists`, `additional*`, salary text and any personal fields are never mapped.
  `createdAt` is a **creation** timestamp and is deliberately **not** mapped to
  `published_at`: the documented list shape has no publication/update/deadline
  field, so publication stays unknown (no invented dates). Workplace location,
  work mode and geographic/candidate eligibility remain independent facts; the
  list has no candidate-location restriction field, so Denmark eligibility
  stays unknown.
- **Registry/config** (`config.example.toml` and the private `config.toml`):
  employers `veo`, `inpay`, `seb`; boards `lever-veo` (global, `staged`),
  `lever-inpay-2` (global, `staged`), `lever-seb` (EU, `lookup-only`) — all
  `snapshot_capable = false`, positive-only, `authority_tier = 0`, sources
  `enabled = false` with 43200 s / 86400 s cadence defaults, page size 50,
  30 s per-source interval. `lever` now has `adapter_kind` in
  `VENDOR_PROFILES`; a Lever source must be a registered board with
  `base_url` equal to the region's registry origin and `adapter.board` equal
  to the registered tenant (config-load validation).
- **Identity safeguards (the three M04A findings):**
  1. **Populated-namespace guard:** `registry._conflicts` now also raises when
     the reviewed registry wants to create a *new* ATS binding for an
     already-populated non-ATS namespace (`stored = None` conflict) — such a
     binding would reinterpret historical data. Regression test:
     `test_new_ats_binding_on_populated_non_ats_namespace_rejected` (sync +
     verify raise before writes; service run fails with zero requests and no
     run record).
  2. **Tightened UUID validation:** Lever `id_pattern` and both posting-host
     patterns now require a strict lowercase 8-4-4-4-12 hex UUID — the format
     verified on every live `id` observed 2026-12-04 (previously any 36
     dash/hex characters). The evidenced `/apply` route variant
     (`applyUrl = hostedUrl + "/apply` on every observed row) is canonicalized
     under both Lever host profiles.
  3. **Regionless Lever claims never resolve:** `MatchingConfig.resolve_board_any_region`
     returns `None` for any vendor with more than one documented data plane
     (Lever global/EU) — even when exactly one matching tenant is registered —
     so a regionless upstream claim stays inspection evidence (ADR 0006).
     No Lever upstream-claim decoder is configured. Test:
     `test_regionless_lever_claim_stays_unresolved_even_with_one_board`
     (1 shape-eligible raw claim, 0 links applied; the typed regional URL
     still links). Durable identity/retention obligations on
     pause/remove/retire are unchanged (M04A preservation tests still pass).
- **Positive-only lifecycle:** the Lever adapter never attaches a
  `BoardSnapshot`; pagination exhaustion alone does not establish a
  trustworthy atomic snapshot, so no omission/closure negatives are derived
  from Lever pages. Wrong-tenant / wrong-region links (strictly parsed) are
  quarantined as row rejections with safe reasons.

## 2. Source adoption and retention decision

Reviewed the Lever public API's third-party provisions against the four levels:

| Level | Evidence | State |
| --- | --- | --- |
| Public retrieval | Postings API docs: "all job postings in the `published` state are publicly viewable. These jobs may be scraped by third parties." | **Permitted** — bounded probes done 2026-12-04 (below). |
| Recurring collection | Each run is a fresh retrieval of published posts; same vendor statement. | Technically the same permission, but see retention. |
| Temporary private metadata caching | Docs silent on retention duration/reuse of collected content; subscriber ToS governs the customer service, not third-party collectors. | **Not established.** |
| Historical retention | Same — none of the reviewed documents grants independent historical retention. | **Not established.** |

Technical accessibility alone is not permission. **Decision: no unattended
acquisition** — all three Lever sources ship `enabled = false` (`ingest
--source lever-*` exits 2 with zero requests, verified on the private DB
2026-12-04). **Focused proposal (documented, NOT implemented):** a narrowly
scoped private metadata cache limited to the allowed fields above, with an
enforceable TTL no longer than the 7-day observation freshness policy, purge
through the existing ADR 0004 erasure path, removal on a documented unpublish
signal where detectable, and no derived claims. This needs a new retention
mechanism (cache TTL + guaranteed scrub) beyond the engine's current
provider-expiry/explicit-removal support, so it is recorded in
[SOURCES.md](../SOURCES.md) as a proposal for separate review (likely a
superseding ADR to the ADR 0006 retention clause) rather than silently
expanding this milestone.

## 3. Production compatibility (private DB was at 0005 after M04A)

- Scheduler verified stopped before any migration: `ops/scheduler.sh
  ensure-stopped` → "OK — no scheduler process, no running/keep-alive launchd
  job"; `pgrep -f "roleradar schedule"` empty; no launchd roleradar job.
- **Disposable preview copy of the actual catalog:** `CREATE DATABASE
  roleradar_m04b1_preview TEMPLATE roleradar` (at 0005, 1829 occurrences /
  1828 vacancies / 1 match edge / 1 alias / 49 runs), then
  `ROLERADAR_DATABASE_URL=...roleradar_m04b1_preview uv run alembic upgrade head`
  → `0006_board_bindings`; second run is a no-op. Verified on the preview:
  ashby bindings seeded `populated=t` with rule version `m04a.1`; all catalog
  counts unchanged; `reconcile-matches --dry-run` → `groups=1828
  unchanged=1828 merges=0 splits=0`; a full (non-dry) `reconcile-matches` also
  changed nothing and created the Lever/staged bindings **unpopulated**;
  `boards verify` → OK. The supported M03 match (1 edge, Freehire–ashby-teton),
  stable handles, durable rejections (0), retention state (0 removals) and
  before/after partition are identical — **no partition changes**.
- **Private DB migration applied within the established workflow** (scheduler
  stopped, preview verified first): `ROLERADAR_DATABASE_URL=...roleradar uv run
  alembic upgrade head` → `0006_board_bindings` (re-run no-op). Post-upgrade on
  the private DB: 1829 occurrences / 1828 vacancies / 1 match edge / 49 runs
  intact; `reconcile-matches --dry-run` → 1828 groups unchanged, 0 merges/splits;
  `boards verify` → OK; `ingest --source lever-veo` / `lever-seb` → exit 2, zero
  requests. No unsupported partition changes were applied.

## 4. Bounded live verification (within provider limits, nothing persisted)

2026-12-04 UTC, outside ingestion (no ledger entries, no DB writes, aggregate
counts only; descriptions discarded). Per board **two GETs** — one page
(`limit=100&skip=0&mode=json`) plus one terminal check (`skip=<rows>`) — ~3 s
spacing, all HTTP 200, no 429, no redirects outside the profile:

| Board | Requests | Page 1 | Terminal check | Envelope / IDs / links |
| --- | --- | --- | --- | --- |
| `veo` (global) | 2 | 21 rows | 0 rows (exhausted) | bare array; 21/21 unique strict-UUID IDs; hostedUrl all `jobs.lever.co`; applyUrl = hostedUrl+`/apply` 21/21 |
| `inpay-2` (global) | 2 | 6 rows | 0 rows | same shape, all `jobs.lever.co` |
| `seb` (EU) | 2 | 100 rows (cap hit) | 47 rows (more exist) | same shape, all `jobs.eu.lever.co` |

Field availability observed: `workplaceType` present on all rows (`onsite` on
veo/inpay-2; `hybrid`/`onsite` on seb), `categories.commitment` present on all
veo/inpay-2 rows (`Full Time`/`Full-time`; department-like values on seb),
`country` = `DK` on all veo/inpay-2 rows (mixed on seb), `categories.location`/
`allLocations` present. `createdAt` present (creation) — not mapped to
publication. No `level` field in the list response — experience stays unknown.

## 5. Relevant yield (vs Sol's baseline: 13 local + 39 Denmark-eligible remote engineering candidates, 2026-12-03)

Fresh read-only baseline re-measurement on the private DB 2026-12-04 (1828
vacancies; provisional title/area screen, stated in
[SOURCES.md](../SOURCES.md)): see report basis there — the historical
comparison point remains **13 local / 39 remote** per the
[M04 baseline](04-danish-employer-expansion.md#current-local-baseline).

| Metric | veo | inpay-2 | seb (first 100) |
| --- | ---: | ---: | ---: |
| Gross retrieved vacancies (bounded probe) | 21 | 6 | 100 |
| Discoverable vacancies (all listed/published on the public surface) | 21 | 6 | 100 |
| Copenhagen-area engineering candidates (title + area token screen) | 12 | 1 | 0 |
| Explicit full-time evidence (commitment) | 12 / 12 | 1 / 1 | 0 / 100 (field weak on this board) |
| Known experience suitability | 0 (no level field) | 0 | 0 |
| Unknown experience suitability | 12 | 1 | 0 core |
| Remote-mode rows / DK-eligible remote | 0 / 0 | 0 / 0 | 0 / 0 (eligibility unknown) |
| Confirmed duplicates vs retained catalog | 0 | 0 | 0 |

- **Confirmed duplicates: 0** across all three boards (read-only check: no
  `lever.co` listing/apply URLs, no Lever upstream claims, no Veo/Inpay/SEB
  employer labels in `source_occurrences`).
- **Incremental relevant yield (potential, not persisted):** ≈ **+13 Copenhagen
  engineering candidates** (veo 12 + inpay-2 1) against the 13-candidate local
  baseline — all with explicit full-time evidence and unknown experience
  suitability (missing evidence stays unknown, never an exclusion). Because the
  boards stay disabled, **nothing was persisted and no production yield was
  added**.
- **Permission and activation blockers:** retention of a private copy is not
  established (see §2), so all Lever boards are registered but disabled; SEB
  additionally fails adoption/yield requirements for activation (EU regional
  verification only).

## 6. Verification and handoff

Exact commands and results (2026-12-04 UTC):

- `uv run ruff format --check` → 127 files already formatted, clean.
- `uv run ruff check` → All checks passed.
- `uv run mypy` → Success: no issues found in 39 source files (strict).
- `ROLERADAR_TEST_DATABASE_URL=postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test
  uv run alembic upgrade head` then `uv run pytest` on a fresh disposable
  PostgreSQL 17 → **418 passed** (new: `tests/test_providers_lever.py` 17
  tests, `tests/test_m04b1_lever.py` 21 tests + `tests/fixtures/lever/*`).
  The four untracked stale duplicate files `tests/test_m03c_* 2.py` were
  excluded; they fail identically on base `c90f0fe` (pre-existing, unrelated).
  All existing regression coverage (M03A rejections/alias/purge, M04A registry/
  bindings/identity, migrations) passes unchanged.
- Frontend: `cd frontend && npm run typecheck` clean, `npm test` 19 passed,
  `npm run build` succeeded (no frontend files touched).
- Acceptance-matrix coverage (synthetic fixtures + mocked HTTP, no network in
  tests): paging (skip/limit advance, terminal empty page, forward-progress
  validation), response bounds (row-limit violation, 3 MB decoded-payload cap),
  malformed responses (bad JSON, non-array envelope), 429 (retry + Retry-After)
  / 404 / 410 / 500 / timeout mapping, retries through the service (429 then
  success), cadence (second run refused with zero requests), early/capped
  termination (`max_pages`), wrong tenant/region row rejection, duplicate IDs,
  invalid links, conflicting/missing mode → UNKNOWN, positive-only (no snapshot
  ever), disabled board → zero requests + exit 2, regional separation (global vs
  EU profiles, same tenant string never merges), typed URL variants (query,
  `/apply`), strict-UUID rejection of 36-char non-UUID segments, identity
  contradictions (regionless claim inert; URL link applies), replay in both
  orders + reconcile idempotence, populated-namespace binding regression,
  config linkage (endpoint origin per region, `adapter.board`, state gating,
  snapshot/filter scope rejection).
- Live: bounded probes in §4 (6 GETs total across the three boards, within the
  agreed one-page-plus-terminal-check budget per board); production-shaped
  checks in §3.

**Status distinction:** *implemented* — Lever adapter, registry/config, identity
safeguards, tests, docs; *staged* — `lever-veo`, `lever-inpay-2`; *lookup-only* —
`lever-seb`; *enabled* — none (0 new boards enabled; Ashby's two remain the only
enabled boards); *live-verified* — the three boards' public endpoints and field
shape (§4), plus the private DB's 0006 migration on a preview copy and then in
the established workflow; *persisted* — no Lever data persisted anywhere (boards
disabled; probes outside ingestion).

**Outstanding gates:** (1) reviewed, enforceable retention policy (cache TTL +
scrub proposal in SOURCES.md / §2) before any Lever board can be enabled —
requires owner/Codex decision on the new mechanism; (2) Lever completeness
certification (stable traversal under mutations or a supported atomic export)
before any future omission semantics; (3) an independently verified
aggregator→Lever contract with regional evidence before any upstream-claim
decoder; (4) SEB activation additionally needs Danish yield evidence. Non-goals
respected: no Greenhouse/Teamtailor, no ranking, no frontend changes, no merge
into main, seven-day evaluation untouched and non-blocking.

## 7. Addendum — PR #11 review fixes (2026-12-04, commit after `426e502`)

Addressed the single unresolved Codex P2 finding on `roleradar/providers/lever.py`
(repeated-page detection):

- **P2 (stalled traversal invisible to `repeated_cursor`).** A server that repeats a
  nonempty page (e.g. because it stops honoring `skip`) always produced a fresh
  cursor, so the runner's `repeated_cursor` check could not detect it and identical
  rows would be committed until the budget/`max_pages` — possibly reported as
  completed. Fix: the provider instance (run-scoped) now records the posting-ID set
  of every nonempty page and raises `InvalidResponseError("repeated page: posting
  traversal did not advance")` when a page's ID set was already returned at an
  earlier position. The page fails (not retried), earlier committed pages are
  preserved and the run reports **partial** — never completed on a stalled cursor.
  Tests: `test_repeated_page_fails_the_traversal`,
  `test_distinct_pages_do_not_trigger_the_repeated_guard` (adapter level, the
  repeated-page fixture case from the M04B brief), and
  `test_lever_service_run_stalled_traversal_preserves_first_page` (service level:
  partial outcome, 1 page committed, 3 rows inserted, 0 updated, 2 requests).

Re-verification after the fix (2026-12-04 UTC): 418 tests passed (3 new) on a fresh
disposable PostgreSQL, `ruff format --check` / `ruff check` clean, `mypy` strict
clean (39 source files). No frontend files touched.
