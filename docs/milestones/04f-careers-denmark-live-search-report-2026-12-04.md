# M04F completion report — Careers Denmark interactive live search — 2026-12-04 UTC

Implementation branch: `docs/m04f-careers-denmark-live-search`, base `a110a7f` (main
with M04E + focused closeout). Brief: [04f-careers-denmark-live-search.md](04f-careers-denmark-live-search.md).
Decision: [ADR 0007](../decisions/0007-source-use-by-acquisition-mode.md) (mode C).
Source register: [SOURCES.md](../SOURCES.md) Careers Denmark MCP entry (M04F paragraph added).
For Codex review; **not merged** — the owner authorizes merge/deployment/rollout.

## 1. What was implemented

**Dashboard flow (mode C, ADR 0007).** One loopback search POST for the
server-approved `careersdenmark` source and the exact endpoint
`https://careersdenmark.dk/api/mcp`, beside the existing Lever board action:
`GET /live/search-sources` (server-resolved allowlist) and `POST /live/search`
(`{source, query, area, pages}`), both `Cache-Control: no-store` + the M04E
local-origin guard. Live approval stays distinct from
`[sources.careersdenmark].enabled = false` (ingest/scheduler still make zero
requests — verified, exit 2). Config validation (`[live_lookup].search_allow`)
pins the search source's `base_url` to exactly the approved endpoint and
validates the search bounds. The form (keyword term 1–120 chars trimmed, area
choice, 1–2 pages) lives in the existing live lookup area beside the board
buttons; the term is sent only on Search, never on load/filter/navigation, and
never enters the URL, browser storage, SDK logs (the `mcp` logger is raised to
CRITICAL for the action) or durable data. Copenhagen area sends the documented
upstream `region=Hovedstaden` and applies the editable `[area]` municipality
list to workplace evidence; broader Danish discovery sends no region, excludes
only explicit geographic mismatches (word-bounded non-DK tokens) and labels
unresolved rows. Work mode, Denmark eligibility, employment type and seniority
show as unknown when the source gives no evidence; a regional hit, Danish
address or bare `Remote` leaves remote eligibility unknown.

**MCP session reuse, no LLM.** `roleradar/providers/careersdenmark.py` keeps
the SDK session, argument mapping and result parser; one action initializes
once and calls `search_jobs` via the SDK's public `send_request("tools/call")`
(the pinned SDK 2.3.0's `call_tool` would otherwise issue a `tools/list` POST —
verified at the transport boundary). Default 1 page, owner-selectable 2, cap
10 rows/page and 20/action; a valid opaque `next_cursor` is followed only
within the action with the same arguments; stops at exhaustion, empty page,
malformed/repeated cursor, repeated page or a bound; in-memory dedupe by
provider namespace + ID; capped results and later-page failures are reported.
No tool discovery, details, filter refresh, prefetch or retry.

**Transport bound (pinned SDK tested).** `AccountingMcpTransport` wraps the
SDK's httpx2 client: only POSTs to the exact pinned endpoint are transmitted;
the SDK's background GET stream and DELETE termination are refused before
transmission at zero cost; redirects are never followed; per-action caps are
≤4 physical HTTP attempts, 3 MiB aggregate decoded bytes and the 10 s
wall-clock action deadline (enforced during pacing, between chunks and at
cleanup); session, client and writer lock are released on success/timeout/
cancellation. 2 s spacing and the shared host quota of ≤2,000 attempts per
rolling 24 h are enforced via the new `careersdenmark-mcp` request group
(charging every physical attempt also keeps RoleRadar under 60 tool
calls/minute). Outcomes are sanitized kinds only.

**Attribution and links.** Careers Denmark plus the row's upstream `source`
are credited; the upstream posting date is shown separately from the
observation time; the unchanged `original_url` is offered only when it
validates as a safe public HTTPS non-aggregator listing link (missing/unsafe/
generic → non-actionable, no apply action, never fetched during search).
Excerpts, contact fields and raw payloads are dropped at the mapping boundary.
The transient normalization (`LiveSearchItem`, same display-field family as the
catalog read projection plus provenance) is reusable for future deterministic
ranking where permitted.

### The four mandatory review corrections (all implemented, none deferred)

1. **Restart-safe Retry-After embargoes.** New `live_embargoes` table
   (migration `0007_live_embargoes`) storing ONLY the scope key (request group
   / host / source) and the absolute UTC expiry. Valid `Retry-After` seconds
   and HTTP-dates are honored; the latest active expiry is preserved; the
   scope is checked under the same writer lock on every path sharing it (board
   lookup, live search, ingestion preflight, `probe-mcp`); store failures fail
   closed. A failed embargo WRITE is held in memory plus a pending-recovery
   write retried on every later locked path (fail closed until it lands), so a
   restart cannot reopen an unresolved embargo. Proven with a fresh service
   instance: a longer embargo still applies after the normal 2 s interval has
   passed, and attempts resume at expiry.
2. **Distinct outcomes.** `empty` is reserved for a validated response with
   zero raw postings; `all_rejected` (raw rows, all rejected), `partial`
   (accepted + rejected), and `filtered_empty` (accepted but the owner's local
   area filter displayed none) are distinct, with counts and sanitized
   reasons. Lever's board lookup keeps its `ok`/`empty` vocabulary plus
   `all_rejected`; the full M04E regression suite passes unchanged in behavior.
3. **Accurate request-accounting terminology and behavior.** Every physical
   outbound attempt — MCP initialization, the initialized notification, each
   tool POST — is charged to the ledger immediately before transmission;
   failures before recording cost zero. Outcomes report `accounted_attempts`
   (ledger-charged), `http_requests` (observed at the transport) and
   `tool_calls` (logical `search_jobs` calls) separately; `dispatched` is
   retained only as the compatibility flag "at least one attempt was
   accounted for", and the Lever UI copy/docs now say "accounted for (charged
   to the request ledger)" instead of "dispatched". Live-service reliance on
   private `_gate` access is removed — the flag comes from the public
   `provider_accounting()` contract — and an adapter without accounting
   reports zero (no assumed charge). `probe-mcp` no longer bypasses the
   boundary: it runs under the writer lock, honors the durable embargo and
   shared pacing (exit 3, zero requests when refused), charges every attempt,
   and prints aggregate-only output (no IDs/titles/cursors).
4. **Explicit, testable accounting contract for every live adapter.**
   `ProviderAccounting` (`attempts_recorded()` / `last_attempt_recorded()`)
   exposed via a public `accounting` attribute on both live adapters (Lever's
   gate view and the MCP transport accounting); `provider_accounting()`
   returns None for adapters without accounting.

## 2. Verification (exact commands and results, 2026-12-04 UTC)

Backend (repo root; disposable migrated PostgreSQL 17,
`ROLERADAR_TEST_DATABASE_URL=postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_verify`,
dropped afterwards):

- `uv run ruff format --check` → 148 files already formatted, clean.
- `uv run ruff check` → All checks passed.
- `uv run mypy` → Success: no issues found in 46 source files (strict).
- `uv run alembic upgrade head` on a fresh disposable DB → at head
  (`0007_live_embargoes`); the M04A migration test's head assertion updated.
- `uv run pytest -p no:warnings --ignore="tests/test_m03c_availability 2.py"
  --ignore="tests/test_m03c_failures 2.py" --ignore="tests/test_m03c_ops 2.py"
  --ignore="tests/test_m03c_report 2.py"` → **508 passed, 0 failed**
  (464 baseline + 44 new). The four untracked stale duplicate files were
  excluded from the selection without removing them (pre-existing).
  New coverage (`tests/test_m04f_transport.py`, `test_m04f_live_search.py`,
  `test_m04f_embargo.py`, plus updated `test_providers_careersdenmark.py`):
  the pinned SDK driven through the accounting transport against a mock
  JSON-RPC server — exact HTTP attempts per action (initialize + initialized
  + one POST per page; no `tools/list`), blocked SDK side requests (GET/DELETE/
  off-endpoint/5th attempt) refused at zero cost, no redirects, 429 with
  Retry-After seconds and HTTP-date, 3 MiB aggregate cap, deadline before
  charge and slow-drip during read, charge failure = closed gate with zero
  transmission; search guards (empty/malformed/repeated cursor, repeated page,
  row bound, page limit, later-page failure reported with earlier pages kept,
  cross-page dedupe); service-level allowlist/validation refusals with zero
  requests, region narrowing, area filter, geography false positives, unsafe
  and generic links non-actionable, upstream attribution, distinct outcomes,
  cooldown/busy, durable embargo across a fresh instance with resume at
  expiry, longer-embargo preservation, write-failure recovery, ledger failures
  before and after a charge, ingest embargo preflight, probe-mcp sharing the
  boundary (aggregate-only, refused under embargo), config validation, and
  zero durable provider-content writes (full-table before/after diff + marker
  scans of every table and captured logs — only `provider_requests` changes).
  Lever regression: `tests/test_m04e_live.py` + `test_m04e_lever.py` all pass.

Frontend (`frontend/`): `tsc --noEmit` clean; `vitest run` → **35 passed**
(31 existing + 4 new M04F search tests: no dispatch on load/filter, query only
in the POST body and never in the URL, transient rendering with attribution
and separate accounting counts, distinct outcome messages, navigation clears);
`vite build` succeeded.

Running-app smoke with a mocked MCP transport (real config load → real engine
→ `build_live_lookup_service` → `create_app`, disposable migrated DB
`roleradar_m04f_smoke`, dropped afterwards): all endpoints no-store; search
returned `partial` (5 raw / 1 shown / 1 rejected / 3 filtered), 4 accounted
attempts for 2 pages with `region=Hovedstaden` + cursor on the followed page;
cooldown sent zero requests; 403/404/422/cross-origin refusals with zero
requests; read routes zero requests; DB after: only `provider_requests`
changed; marker scan clean; `ingest --source careersdenmark` still exit 2.

**Bounded live smoke (owner-approved in session, 2026-12-04 UTC; disposable
migrated DB `roleradar_m04f_live`, dropped afterwards; scheduler stopped;
aggregates only — real postings/IDs/URLs never printed, logged or persisted):**

- Search 1 — Copenhagen area (`region=Hovedstaden`), 1 page: `ok`,
  **10 raw rows, 9 shown (all Copenhagen-area), 1 filtered, 0 rejected,
  0 duplicates, capped (full page — more may exist)**; 9/9 rows with a
  validated actionable original HTTPS listing link; unknowns across shown
  rows: work mode unknown 9/9, employment type absent 9/9, upstream source
  present 9/9, posted date present 9/9. Wall time to usable results **4.52 s**.
- Search 2 — broader Denmark, 2 pages: `ok`, **20 raw rows (row bound),
  18 shown, 2 filtered (explicit non-DK geography), 0 rejected, 0 duplicates,
  capped**; area labels: 12 area / 5 Denmark / 1 unresolved; 18/18 actionable
  links. Wall time to usable results **6.34 s**.
- Request accounting: exactly **7 HTTP attempts** (3 + 4: initialize +
  initialized notification + search POSTs), **3 `search_jobs` tool calls**,
  **7 accounted attempts** — each charged exactly once to the
  `careersdenmark-mcp` group (host `careersdenmark.dk`); 2 s shared spacing
  respected (an immediate second submission correctly answered `cooldown`
  with zero dispatch in the first attempt of the run). Within the approved
  bounds (≤2 searches, ≤3 tool calls, ≤7 HTTP attempts). No throttle or error
  occurred; `live_embargoes` stayed empty.
- Overlap (in-memory, exact posting-level evidence only): 19 distinct returned
  listing URLs, **5 exact matches** against the retained catalog (1,829
  occurrences, read-only). Unresolved overlap and denominators: single-action
  samples; no cross-page/cross-source identity beyond exact URL equality was
  claimed.
- Zero durable provider-content writes: full-table before/after diff changed
  only `provider_requests` (7 rows); a scan of every table for every observed
  title/URL found **0 leaks**; `source_occurrences`, `ingestion_runs`,
  `vacancies`, `board_bindings` and all match tables unchanged.
- Yield caveat: a 2-action sample establishes protocol behavior and bounded
  Danish yield (9 Copenhagen-area actionable rows for a "software engineer"
  query on one page); relevance and marginal yield remain inconclusive at this
  sample size.

## 3. Status distinctions

*implemented* — Careers Denmark mode-C search, transport bound, durable
embargo, accounting contract, outcome distinctions, frontend, tests, docs;
*live-verified* — bounded smoke above (owner-approved in session); *persisted*
— no provider content anywhere, only allowlisted `provider_requests` rows (and
the sanitized `live_embargoes` row when a throttle occurs); *lookup-only* —
`careersdenmark` state unchanged, `enabled = false`, scheduled acquisition
still gated on the written permission resolution; Lever boards unchanged
(`lever-veo`, `lever-inpay-2` mode C as in M04E; SEB still rejected).

## 4. Out of scope (respected)

No merge; no scheduler start or change; no persistent caching (mode B); no
catalog writes, save actions, matches or closure evidence from live results; no
employer/provider outreach; no other ATS adapters; no M06A work on this branch;
no full-text retention (excerpts never mapped). Real postings and IDs kept out
of Git, logs and this report.

## 5. Rollback

Remove `careersdenmark` from `[live_lookup].search_allow` (the search routes
disappear; board lookup unaffected), and/or `uv run alembic downgrade -1` to
drop `live_embargoes`. No data rollback is needed because nothing
provider-derived is persisted.

## 6. Remaining gates

1. Codex review of this branch; owner merge/rollout authorization (separate).
2. Careers Denmark mode A/B remain unestablished — the written permission
   resolution in [SOURCES.md](../SOURCES.md) is still open (ask
   `hello@careersdenmark.dk` about machine cadence, client field/TTL rights,
   upstream rights and takedown delivery before any cache or catalog use).
3. Live yield at this sample size is inconclusive beyond protocol behavior;
   a larger owner-approved sample would be needed to measure marginal
   relevant yield vs the retained catalog.
4. The cross-page overlap metric export for multi-page Lever acquisition
   remains deferred (M04E gate), unchanged.

## 7. Codex review fixes on PR #15 (2026-12-04, same branch)

All five review findings were fixed in-branch (commit after `86f56bc`); none
deferred:

1. **P1 — embargo recovery across an immediate restart.** A failed embargo
   database write now persists a fail-closed recovery MARKER on disk
   (`[live_lookup].embargo_marker_dir`, scope key + absolute UTC expiry only)
   before the writer lock is released; markers are reloaded at service startup
   and merged into every `active_expiry` read, and the first later locked path
   flushes them into `live_embargoes` (clearing the marker). New test:
   restart IMMEDIATELY after the failed write (no intervening lookup) still
   returns cooldown with zero dispatch.
2. **P1 — absolute action deadline.** The complete MCP action (session setup,
   each request's header wait, every response-chunk read, and bounded
   cleanup) now runs under one absolute cancellation deadline
   (`asyncio.wait_for` on the remaining budget at each layer plus an
   action-level wrap), so a stalled or slow-drip response cannot hold the
   shared writer lock past the 10 s cap. Cancellation is propagated (never
   masked as a page failure). Tests: stalled header wait, stalled chunk read,
   stalled whole action (the SDK's `notifications/cancelled` POST is charged
   like any physical attempt).
3. **P2 — decoded-bytes cap.** The transport sends `Accept-Encoding: identity`
   and refuses any compressed response, so the 3 MiB aggregate cap counts the
   decoded bytes the SDK parses (a gzip body can no longer expand past it).
4. **P2 — probe-mcp embargo persistence.** `probe-mcp` now records an observed
   429 Retry-After under the writer lock via the shared boundary (durable row,
   or recovery marker + fail-closed warning when the database write fails)
   before returning the sanitized failure; a later probe is refused (exit 3,
   zero requests). Test covers the recorded row and the refusal.
5. **P2 — frontend busy state.** `LiveSearchPanel.clear()` now resets `busy`
   (as the board-lookup panel does), so navigation during an in-flight search
   re-enables the Search button; the late response is still discarded. New
   vitest covers it.

Re-verification after the fixes (2026-12-04 UTC): ruff format/check clean,
mypy strict clean (46 files), **517 pytest passed** (464 baseline + 53 M04F,
stale `" 2"` duplicates still excluded), frontend tsc clean, **36 vitest
passed**, `vite build` OK. No live smoke was re-run (no provider-facing
behavior changed beyond the bounds above; the owner-approved smoke results in
section 3 stand).

## 8. Post-merge focused review corrections (2026-12-04 UTC, this branch)

Post-merge review of `1f1d4a0` (PR #15). Each reported issue was reproduced
before fixing where practical. No provider-facing request contract changed, so
the owner-approved live smoke was NOT repeated. All transport bounds, durable
request accounting, disabled persistent acquisition (`enabled = false`, zero
ingest/scheduler requests) and zero durable provider-content writes are
preserved — the full-table before/after diff test still passes unchanged.

1. **Geographic correctness** (`roleradar/live/geo.py`, `_map_search_result`).
   Reproduced: the old `_NON_DENMARK_RE` bound `(?<!...)` only to the first
   and `(?!...)` only to the last alternative, so short tokens matched inside
   unrelated words ("Duke", "Medusa", "Osloer", "PolenStreet" were all false
   mismatches). Fixed by wrapping the whole grouped alternation; removed a
   duplicate `berlin` token. Added `workplace_excludes_denmark()`: multiple
   valid workplace locations are alternatives (OR) — an explicit foreign
   alternative ("Copenhagen / Stockholm", "Copenhagen, London, Berlin") no
   longer excludes a vacancy with verified Copenhagen/Danish evidence, while
   exclusively foreign locations ("Stockholm, Göteborg, Malmö") still do;
   other Danish workplaces ("Aarhus, Danmark") and unresolved remote geography
   ("Remote, worldwide") stay displayed. Remote/Denmark eligibility is never
   inferred from a Danish workplace or a regional search — it stays unknown.
   Semantics stay consistent with the catalog classifier
   (`roleradar/catalog/geo.py`, same word-boundary rule, separate module); no
   shared logic was changed — if M06A extracts a shared token list, coordinate
   the change there. New `tests/test_live_geo.py` (word-boundary regressions,
   multi-location matrix) plus service-level tests for Copenhagen/Stockholm,
   Copenhagen/London/Berlin, exclusively Swedish, other Danish and unresolved
   rows in both area views.
2. **Durable embargo recovery** (`roleradar/ingestion/embargo.py`,
   `LiveLookupService`, `McpLiveBoundary`, CLI probe, ingest preflight).
   `record_or_marker()` no longer silently suppresses a failed recovery-marker
   write when the database write also failed: it raises `EmbargoStorageError`,
   and the outcome reports `embargo_persistence` — `"durable"` (DB row,
   restart-safe), `"recovery_marker"` (marker on disk, still restart-safe,
   retried into the DB later), or `"unresolved"` (NO durable storage worked:
   in-process fail-closed embargo preserved and surfaced as a sanitized
   operational failure requiring intervention — explicitly NOT restart-safe,
   never claimed as such). Unreadable recovery markers are quarantined
   (renamed `*.unreadable`, never deleted or treated as "no embargo") and make
   every `active_expiry` read fail closed (`EmbargoRecoveryUnreadableError` →
   sanitized `embargo_recovery_unreadable`, zero dispatch) until an operator
   resolves the file; the ingestion preflight and `probe-mcp` fail closed the
   same way. Latest-active-expiry preservation now spans both durable
   mechanisms (DB row vs marker). New tests: DB-write failure, filesystem-write
   failure (both fail → raised, nothing durable written), restart with a valid
   marker, marker/DB latest-expiry merge, unreadable-marker quarantine, and the
   service-level `unresolved`/`embargo_recovery_unreadable` outcomes. The
   actual durability guarantees and limitations are documented in
   `roleradar/ingestion/embargo.py`, `roleradar/live/service.py` and
   [DEVELOPMENT.md](../DEVELOPMENT.md).
3. **Listing vs application semantics.** `original_url` is now mapped as the
   original LISTING link only (`listing_url`, preserved unchanged when it
   validates); `apply_url` stays absent unless separate supported
   application-link evidence exists (none is documented for search results).
   Link validation now also rejects non-public hosts (localhost, private/
   loopback/link-local IPs, `.local`/`.internal` names) and generic
   career-page roots (`/careers`, `/jobs`, language roots) while keeping
   specific posting paths; aggregator links, credentials and non-HTTPS were
   already rejected. Listing URLs are never fetched to establish liveness.
   Frontend no longer shows an "Apply" action for search rows.
4. **Partial-result integrity** (`CareersdenmarkProvider._search_paged_async`).
   Reproduced: parsing sat outside the tool-call exception boundary, so a
   malformed second page escaped as a whole-action `InvalidResponseError` and
   discarded the accepted first page. Parsing is now inside the boundary: a
   later-page parse failure keeps the earlier pages, records a sanitized
   failure kind (`page_failures`, e.g. `invalid_response`), stops with
   `stop_reason="page_failed"`, and the service reports an explicit `partial`
   outcome with `later_page_failed`; throttle/accounting/cancellation/deadline
   failures stay terminal and never request further pages. New regression
   tests: valid first page + malformed second page (transport and
   service level, asserting no third page is requested), repeated page,
   invalid cursor, malformed first page fails the action.
5. **Frontend correctness** (`LiveLookupPanel`, `LiveSearchPanel`).
   The 15-minute transient lifetime is now armed at lookup/search INITIATION
   (click), not at response receipt — a slow response cannot extend it;
   navigation clearing, late-response guards, `pageshow`/`visibilitychange`
   re-checks, render guards and memory-only handling are unchanged. Unknown
   employment type, seniority and remote eligibility are now displayed as
   unknown badges on live search rows (never omitted, never inferred from a
   Danish workplace label). The busy message no longer describes the
   multi-request MCP action as "one bounded request". The UI surfaces
   `embargo_persistence="unresolved"` as a not-restart-safe warning requiring
   intervention. New vitest cases: initiation-armed deadline (held response +
   clock past the deadline never renders), unknown badges, multi-request
   loading copy, unresolved-embargo warning.

**Verification after these corrections (2026-12-04 UTC):** `ruff format --check`
and `ruff check` clean, `mypy` strict clean (46 files), **570 pytest passed,
0 failed** (stale `" 2"` duplicates still excluded), frontend `tsc --noEmit`
clean, **40 vitest passed**, `vite build` OK. New coverage:
`tests/test_live_geo.py` plus new cases in `test_m04f_embargo.py`,
`test_m04f_live_search.py`, `test_m04f_transport.py`,
`test_providers_careersdenmark.py` and `frontend/src/App.test.tsx` as listed
above. The zero-durable-provider-content-writes test (full-table diff + marker
scan) still passes: only `provider_requests` / `live_embargoes` change.

## 9. Post-merge P2 integration fixes (branch `fix/m04f-p2-integration-fixes`, base `c214bee`)

Three narrowly scoped findings from the post-merge review of PR #16, each
reproduced before fixing (the new tests fail on `c214bee`, pass after):

1. **Unresolved Codex P2 — `embargo_persistence` dropped at the API boundary.**
   `POST /live/lookup` and `POST /live/search` built their response models
   without forwarding `outcome.embargo_persistence`, so the frontend's
   `unresolved` / `recovery_marker` warnings could never fire (the schemas and
   the frontend types already declared the field). Fixed in
   `roleradar/api/app.py` (both mappings) with the shared
   `EmbargoPersistence` literal now defined in `roleradar/ingestion/embargo.py`
   and used by the service outcomes, `McpLiveBoundary.record_throttle` and the
   API schemas. HTTP-level regression tests post a synthetic 429 with
   `Retry-After` through both endpoints and assert `durable`, `recovery_marker`
   (DB write failed, marker on disk) and `unresolved` (both durable mechanisms
   failed) reach the response body, plus `null` on ok/cooldown responses:
   `test_api_lookup_forwards_embargo_persistence_*` (test_m04e_live.py) and
   `test_api_search_forwards_embargo_persistence_*` (test_m04f_live_search.py).
2. **MCP response row bounds enforced before acceptance.**
   `_search_paged_async` checked the accumulated row count only AFTER
   accepting a whole page, so an oversized provider response was accepted in
   full (e.g. 25 rows on a limit-10 page, or 20 accepted against
   `max_rows=15`). The per-page limit and the total action row bound are now
   enforced BEFORE accepting a page: at most `min(limit, remaining max_rows)`
   raw rows of the page are accepted (observations first, then rejected rows),
   earlier valid pages are preserved, `raw_rows` still reports the
   provider-sent count, and the violation is reported accurately with
   `capped=True` and `stop_reason="page_bound"` (single page over the
   per-page limit) or `"row_bound"` (total action bound); no further page is
   requested after a bound violation. Regression tests:
   `test_search_oversized_page_is_truncated_to_the_per_page_limit`,
   `test_search_total_row_bound_is_enforced_within_a_later_page_keeping_earlier_pages`,
   `test_search_first_page_oversized_past_the_total_bound_is_truncated`,
   `test_search_oversized_page_truncation_counts_rejected_rows_toward_the_bound`
   and `test_search_oversized_page_is_bounded_and_reported_at_service_level`
   (test_m04f_transport.py / test_m04f_live_search.py);
   `test_search_reports_capped_on_a_full_page` now uses an exactly-full page
   (10 rows at limit 10, which still continues and caps).
3. **`EmbargoStore.record_or_marker()` could shrink a longer recovery-marker
   embargo.** Confirmed: with a longer marker on disk, a shorter new write
   either landed a shorter DB row and then cleared the marker (DB direction),
   or overwrote the marker with the shorter expiry (marker direction). The
   store now reads the scope's existing marker expiry first and writes
   `max(new expiry, marker expiry)` to whichever mechanism lands, so clearing
   the marker after a successful DB write is always safe and the marker rewrite
   on the DB-failure path keeps the longer expiry — latest-expiry preservation
   now really spans both durable mechanisms, as the module docstring claimed.
   Tests cover both storage directions at the store level
   (`test_record_or_marker_preserves_*`, `test_record_or_marker_a_longer_new_expiry_still_extends_a_shorter_marker`)
   and every entry point: `McpLiveBoundary.record_throttle` (probe-mcp) and
   `LiveLookupService._record_embargo` / `_flush_pending_embargo_locked`
   (reached through the public `search()`).

No provider-facing request contract, privacy guarantee or request limit
changed; no new provider requests, acquisition expansion, refactoring or
M06A changes. The zero-durable-provider-content-writes tests still pass.

**Verification after these fixes (2026-12-04 UTC):** `ruff format --check` and
`ruff check` clean, `mypy` strict clean (46 files), **591 pytest passed,
0 failed** (stale untracked `" 2"` duplicates excluded, as before; they fail
identically on `c214bee`), frontend `tsc --noEmit` clean, **40 vitest passed**,
`vite build` OK.
