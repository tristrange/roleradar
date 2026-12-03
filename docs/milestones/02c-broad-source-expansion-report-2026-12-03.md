# M02C completion report — broad source expansion + deterministic cross-source matching — 2026-12-03

Implementer: Mistral. Reviewer: Codex (pending). Branch: `feat/m02c-broad-source-expansion` from `main` @ `cfc0bb4`; not merged. Commits: `3673681` M02B review corrections, `f388afc` identity + geo classifier (migration `0002_identity_and_geo`), `b192733` remote providers, `4637c33` Danish adapters (disabled), `078fa6c` Careers Denmark MCP, `2be7fff` pacing-timeout + Ashby secondary locations, `1e5bcf9` reconcile refresh fix.

## 1. Branch, head, setup and verification commands, exact results

- Setup (repo root, dev Mac): `uv sync --locked` (adds the official `mcp` SDK); `docker compose up -d db` (postgres:17, 127.0.0.1:5432); `cp config.example.toml config.toml`; `uv run alembic upgrade head` (applied `0002_identity_and_geo` to the existing M02A catalog — 112 vacancies / 112 occurrences preserved; also verified on a clean database `roleradar_clean`: upgrade ran `0001 → 0002`, second run a no-op, `alembic current` = `0002_identity_and_geo (head)`, 4 tables present). Commands run with `PYTHONPATH=$PWD` (macOS `.pth` workaround). Frontend: `npm ci` already installed.
- Checks (2026-12-03 UTC), repo root unless noted:

| Check | Command | Result |
| --- | --- | --- |
| Format | `uv run ruff format --check` | 64 files already formatted |
| Lint | `uv run ruff check` | All checks passed |
| Types (backend) | `uv run mypy` | Success: no issues in 30 source files (strict) |
| Tests (backend) | `ROLERADAR_TEST_DATABASE_URL=…roleradar_test uv run pytest` | **169 passed** (101 pre-M02C unmodified and passing + 68 new), disposable PostgreSQL 17 |
| Types (frontend) | `cd frontend && npm run typecheck` | clean |
| Tests (frontend) | `cd frontend && npm test` | **16 passed** |
| Build (frontend) | `cd frontend && npm run build` | ✓ built (dist served by `roleradar serve`) |

New backend tests: `tests/test_matching.py` (adversarial identity: upstream-board-id and canonical-URL merges with recorded evidence, reversibility incl. absorbed-vacancy snapshot restore, replay-after-merge idempotence, conflicting metadata preserved per occurrence with tier-0 title winning, same-title distinct requisitions NOT merged, provider-owned URLs never merge, expiry-of-one-occurrence is not closure, authority-then-recency field resolution, recency tie-break within a tier, reconcile over an existing catalog incl. idempotence + refresh, source-filtered pagination over unique vacancy ids with a 2-occurrence vacancy), `tests/test_geo.py` (classifier token/timezone rules, eligible/ineligible/conflict/no-evidence, API `eligibility` filter + `view=remote` exclusion + summary `by_eligibility`), `tests/test_providers_m02c.py` (5 remote adapters: mapping, pagination, envelopes, legal-notice/expired-row exclusion, browser UA, registry, config cadence, end-to-end run with eligibility classification + replay, structural no-description-column rule), `tests/test_providers_danish.py` (jobdanmark POST body/mapping/day-precision dates, jobbank RSS, disabled-source zero-request, registry), `tests/test_providers_careersdenmark.py` (fake MCP session: mapping, cursor pagination, error envelope, end-to-end run with session close, CLI probe output + exit codes, lookup-only disabled), `tests/test_pacing.py` (+ timeout-accounts-for-pacing-wait regression), `tests/test_api_filters.py` (+ outside-area/unresolved split), plus small signature updates in `tests/test_ingestion.py` / `tests/test_providers_ashby.py` for the extended `apply_page` and secondary locations.

New frontend tests: Discovered column shows first `first_observed_at` (not last observed), out-of-area vs unresolved labels, 100-char q cap in input and pushed URL, exactly one history entry per update under StrictMode, remote-view exclusion note.

## 2. Live verification (2026-12-03 UTC, bounded, within source limits)

MCP scripted no-LLM probe (official SDK, zero model calls, nothing persisted):
`uv run roleradar probe-mcp --source careersdenmark --max-pages 2` → exit 0 — `initialize: protocol=2025-11-25 server=Careers Denmark 1.4.2202`; `tools: search_jobs, get_job, list_filters, list_partner_jobs`; `search_jobs page 1: jobs=5 ids=[2488832, 2488831, 2227568, 2178154, 2165175] next_cursor=yes`; `page 2: jobs=5 ids=[1956818, …] next_cursor=yes`. 3 HTTP calls total (well under 60/min, 2000/day).

Bounded live ingestion runs (CLI, local DB; all HTTP 200, no 429/Retry-After):

| Run | Source / scope | Pages | Rows seen | Rejected | Inserted | Updated | Retries | Stop | Elapsed | Exit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 11 | himalayas `default` (`country=DK&sort=recent`) | 2 | 38 | 0 | 38 | 0 | 0 | max_pages | 2031 ms | 0 |
| 12 | arbeitnow `default` (`?page=1..2`, 300/page) | 2 | 600 | 0 | 600 | 0 | 0 | max_pages | 3088 ms | 0 |
| 13 | remotive `default` (`search=denmark`, 1 req of ≤4/day) | 1 | 16 | 0 | 16 | 0 | 0 | exhausted | 172 ms | 0 |
| 14 | remoteok `default` (single GET, legal notice skipped) | 1 | 100 | 0 | 100 | 0 | 0 | exhausted | 1275 ms | 0 |
| 15 | weworkremotely `default` (`remote-jobs.rss`) | 1 | 100 | 0 | 99 | 1 | 0 | exhausted | 1327 ms | 0 |

Cadence and permission guards demonstrated live: immediate himalayas re-run → exit **4** ("minimum run interval is 3600s across all scopes", zero requests); immediate remotive re-run → exit **4** (21600 s); `ingest --source jobdanmark|jobbank|careersdenmark` → exit **2** "disabled … no requests were made" each. WWR's 1 updated row is a duplicate guid inside the feed itself — identity held (updated, not duplicated).

Lookup-only probes (no persistence): jobdanmark `/api/jobsearch/settings` 200 + one bounded POST search (shape verified: `items[]` + `totalPages`, DD-MM-YYYY dates, `/job/{slug}` urls); jobbank `/job/rss/?page=1&amt=5` 200 (item shape verified); Greenhouse/Lever survey probes for M04 (wolt 200 with 7 DK-text postings of 200; sumup 351/0; jobgether 3954/21; netlight 40/1).

Cross-source matching on the live catalog: `roleradar reconcile-matches` applied **1** confirmed match on the pre-existing catalog — freehire `software-engineer-product-teton-e46kmust` (upstream `ashby`/`teton:f1570952-…`) → `ashby-teton` `f1570952-…` (rule `upstream_board_id`), evidence recorded; 111 vacancies / 112 occurrences afterwards. Reversal demonstrated live (112 vacancies restored, all 112 occurrences preserved, `reversed_at` set) and re-applied. A second reconcile pass over the expanded catalog applied 0 further matches.

## 3. Evidence categories (local DB after M02C live runs)

- **Provider kinds implemented (fixture-tested):** `freehire`, `jobicy`, `ashby` (M02A) + `himalayas`, `arbeitnow`, `remotive`, `remoteok`, `weworkremotely`, `jobdanmark`, `jobbank`, `careersdenmark` (M02C) — all behind the kind registry.
- **Enabled source instances:** 9 — freehire, jobicy, ashby-teton, ashby-pandektes, himalayas, arbeitnow, remotive, remoteok, weworkremotely. Scopes: freehire default/denmark/remote-dk; jobicy default/denmark-all/eu-anywhere-engineering; ashby boards default; one default scope per M02C remote source (himalayas `country=DK&sort=recent`, remotive `search=denmark`, wwr `feed=remote-jobs.rss`, …).
- **Disabled (zero requests, exit 2):** jobdanmark, jobbank (`disabled-pending-approval`), careersdenmark (`lookup-only`).
- **Raw occurrences / canonical vacancies / confirmed matches:** 965 occurrences, 964 vacancies, **1 active match** (freehire↔ashby-teton, rule `upstream_board_id`, reversible; reversal demoed live). 15 runs, all `completed`.
- **Relevant yield (read-side, reported separately):** Local view (onsite/hybrid in the configured Copenhagen area): **41**. Remote feed (remote AND not explicitly ineligible): **237**; remote vacancies excluded as explicitly ineligible: **114** (inspectable via All / `eligibility=ineligible`). All view: 964. By work mode: remote 351, onsite 39, hybrid 10, unknown 564. Per-source occurrences: arbeitnow 600, remoteok 100, weworkremotely 99, freehire 50, ashby-teton 39, himalayas 38, jobicy 16, remotive 16, ashby-pandektes 7. Himalayas `country=DK` is the provider's own query (its reported `totalCount` 4871 is a provider count, not confirmed eligibility); the 38 collected rows all carry DK-permitting restrictions or worldwide. Large remote feeds (arbeitnow 600 rows, mostly non-DK) do not disguise the small Copenhagen yield — local (41) and remote-from-DK (237) are reported separately above.
- **Geographic evidence:** structured `candidate_locations` present on himalayas 38, remotive 16, remoteok 100, weworkremotely 99 occurrences; `timezone_restrictions` on all 38 himalayas rows (numeric UTC offsets rendered as `UTC±n` tokens). Vacancy-level eligibility from the deterministic classifier: eligible **134**, ineligible **114**, unknown **716**; evidence stored per vacancy (`eligibility_evidence`) and exposed by the API + dashboard.
- **Observed overlap:** 1 confirmed cross-source duplicate (above). **Unresolved potential duplicates (documented, NOT auto-merged):** 3 cross-source same-title+employer pairs whose rows carry only provider-owned/aggregator URLs — no authoritative shared ID or canonical employer URL, so they stay separate per ADR 0002; nominated for M03 review. No closure transitions exist; provider expiry is read-side only (`provider_expiry_elapsed`), never canonical closure.
- **Permission/access blockers:** jobdanmark + jobbank remain `disabled-pending-approval` (no written permission for persistent ingestion/retention; lookup-only probes only); Careers Denmark MCP remains `lookup-only` (unattended acquisition + retention not resolved in writing — persistent use stays disabled); Jobnet BFF/Jobindex RSS/JaJob/Matchjob/Working Nomads remain lookup-only with no adapters; The Hub/IT-Jobbank deferred.
- **Unknown eligibility / unresolved locations:** 716 vacancies unknown eligibility (no explicit restrictions — honest unknown); local view notes outside-area vs no-evidence separately (`local_outside_area` vs `local_unresolved_area`).

## 4. M02C acceptance criteria

| Criterion (brief §M02C) | Status | Evidence |
| --- | --- | --- |
| Each adopted source live-verified within source-level limits and recorded in SOURCES.md with state updates | Met | §2 table + SOURCES.md M02C pass; 5 remote sources → `enabled`; danish/MCP stay disabled/lookup-only |
| MCP scripted no-LLM proof recorded + written scheduled-use decision | Met (proof) / pending (permission) | §2 probe output; state stays `lookup-only` — persistent use NOT enabled (no written permission) |
| Exact-match tests: shared-ID/URL pairs merge reversibly, zero false merges on adversarial cases (same title, different IDs stay separate) | Met | test_matching.py (8 adversarial tests) + live match/reverse demo |
| No closure transitions from partial/failed/filtered/empty responses | Met | no closure code path exists; expiry-is-not-closure test; architecture unchanged |
| Retention rules recorded per source; no description bodies persisted | Met | SOURCES.md table; structural test (no description column/field); adapters never map bodies |
| Reconcile existing catalog + future observations | Met | `reconcile-matches` (CLI, dry-run supported, idempotent, refreshes fields) + per-page matching in `apply_page`; live demo |
| Field resolution not last-write-wins | Met | authority tier + recency per field (tests) |
| Source-filtered pagination on unique vacancy ids before limit/offset | Met | `/jobs` id-subquery restructure + test with a 2-occurrence vacancy |
| N+1 occurrence loads | Met | `selectinload` on list + detail |
| Adversarial identity tests (conflicting metadata, replay after merge, reversing, same-title distinct, multi-occurrence pagination) | Met | test_matching.py |
| Migration introduced and verified | Met | `0002_identity_and_geo`; clean DB twice + existing catalog |
| Geographic eligibility classifier: explicit restrictions only, no office-address inference, remote-feed exclusion with All-view inspectability | Met | test_geo.py + API + frontend note; view=remote 237 / excluded 114 |
| Coverage priorities: local vs remote yield reported separately; Greenhouse/Lever/Teamtailor review | Met | §3 (41 local vs 237 remote); ATS survey recorded in SOURCES.md — Greenhouse (wolt/sumup) and Lever (jobgether/netlight) verified keyless with real DK postings → bring forward with M04; Teamtailor: no keyless public API found today |
| Engineering backlog: timeout-vs-pacing regression fix; Ashby secondary locations | Met | `2be7fff` + regression test; secondaryLocations in geography evidence |
| Corrective M02B changes with regression tests, no redesign | Met | `3673681` (first-observed Discovered, area labels, q cap, history side effect, tests) |
| Lookup-only/pending-approval sources not persistently enabled | Met | exit-2 zero-request live checks + tests |
| ruff / mypy strict / pytest / frontend typecheck+tests+build | Met | §1 |
| Dashboard inspected with expanded catalog | Met | §5 below |

## 5. Dashboard inspection (expanded catalog)

`frontend/dist` rebuilt; `uv run roleradar serve` (loopback) with SPA at `/` (index + asset 200, no external assets). API: `/catalog/summary` → 964 vacancies / 965 occurrences, by_eligibility {eligible 134, ineligible 114, unknown 716}, 9 sources with attribution; `/jobs` views: all **964**, local **41**, remote **237**; `?eligibility=ineligible` → 114, invalid value → 422; `/jobs/57` shows the merged vacancy with both occurrences (freehire + ashby-teton), board-resolved title, eligibility evidence; himalayas rows show `candidate_locations`/`timezone_restrictions`; remoteok "US Only" rows classified ineligible and excluded from the remote view. Frontend tests cover the new notes/badges/labels.

## 6. Owned decisions, deviations, open questions

- **Matching rules are deliberately narrow** (upstream board identity; canonical listing URL on a non-provider host). Aggregator-internal URLs (jobicy.com/…, remoteok.com/…, weworkremotely.com/…) are provider-owned and never drive merges. The 3 same-title+employer cross-source pairs are documented as unresolved, not merged.
- **Authority tiers come from config** (`authority_tier`, ashby boards = 0); stored per occurrence so reconciliation works without config at match time.
- **Survivor selection on merge** is deterministic: lowest min-tier, then oldest vacancy id; the absorbed vacancy is snapshotted into the match evidence so reversal restores it exactly.
- **Geo classifier**: empty Himalayas `locationRestrictions` is mapped to `("Worldwide",)` per the API docs; timezone offsets (incl. fractional) are rendered as `UTC±n` tokens; conflicts → `unknown`. Eligibility ≠ employment authorization; office address never used.
- **Himalayas expired-on-arrival rows are dropped by the adapter** (terms require removal of expired jobs) without a rejection count, like Ashby `isListed=false`; later expiry stays persisted and read-side badged only (purge is M02D retention enforcement). Note: under psycopg3, absent JSONB values are stored as JSON `null` and read back as `None` (invisible through the API).
- **Remotive cadence** encoded as 21600 s run interval + 30 s request pacing (its ~4/day, >2/min advisory). Live run used 1 of the ~4 daily requests.
- **JSONB `null` vs SQL NULL** cosmetic note above; no functional impact.
- **Deviation:** none beyond the brief. Careers Denmark stays `lookup-only` — the written permission question for unattended use is still open and is the only gate for enabling it.
- **Open questions for review:** (1) whether `q` should also search occurrence-level text now that vacancies can have several occurrences (currently canonical fields only); (2) whether `/jobs` list responses should slim down as the catalog grows (finding 6 from M02B, still fine at ~1k rows with selectinload); (3) jobbank deadline via `validThrough` would need per-page HTML fetches — deferred; (4) Greenhouse/Lever/Teamtailor adapters: recommend Greenhouse+Lever in M04 with the employer registry (live-verified tenants exist); Teamtailor needs a documented keyless interface first.

## Handoff

Branch `feat/m02c-broad-source-expansion` pushed with focused commits (corrections → identity/geo → remote providers → Danish providers → MCP → backlog fixes → docs/report). All checks green locally (§1). Not merged; M02D not started. Awaiting Codex review.

## Addendum — PR #5 review fixes (2026-12-03, after Codex review of `433399f`)

All four P2 findings fixed in `fix(m02c): address PR #5 review findings`; suite grew from 169 to 187 tests (ruff/mypy clean, frontend unchanged and green):

1. **Board-identity matching now works in both ingestion orders** (`matching.py`): a reverse lookup matches an arriving board row (`<kind>-<board>` source key) against existing aggregator claims (`upstream_source`/`upstream_external_id` = `board:id`). Regression test: freehire claim first, ashby board row second → merged with `lookup=reverse` evidence.
2. **New occurrences can join an already-matched vacancy** (`matching.py`): the active-match guard now only blocks when the existing match already links the moved occurrence into the survivor; a stale link to a different vacancy is reversed first (recorded, reversible). Regression test: third source sharing a canonical URL joins the matched vacancy (1 vacancy / 3 occurrences / 2 active matches).
3. **Geo classifier no longer treats unrecognized restrictions as exclusion** (`geo.py`): restriction strings are split into items (comma/semicolon/slash); each item is classified True (permits DK) / False (recognized non-DK geography) / None (unreliable, e.g. "Anywhere in the US", city names); qualified cover phrases and mixed cover+exclusion items yield None; `unknown` votes carry no evidence. Effect on the live catalog after reclassification: ineligible 114 → 105 (9 roles with qualified phrases were falsely excluded and are now honestly `unknown`); eligible 134 unchanged. Regression tests for item parsing, three-state votes, and the vacancy-level outcomes.
4. **Canonical optional fields are cleared when all occurrences withdraw them** (`service.py`): `refresh_vacancy` resets `employer_label`/`location_text`/`employment_type`/`geography_text` to None before re-resolving (title stays non-null). Regression test: replay with `location_text=None` clears the canonical location and removes the vacancy from `view=local` while keeping it in `all`.
