# Milestone 02. Expand acquisition and make it observable

Status: planning reviewed and approved; implementation proceeds in batches M02A → M02D. **Only M02A is authorized now.** M02B–D must not be implemented or merged until the preceding batch is accepted.

## Objective

Substantially expand verified job acquisition around two axes — Danish/Copenhagen roles and remote roles workable from Denmark — make ingestion configurable, repeatable, and schedulable with per-source health reporting, and make the collected catalog browsable in a minimal local discovery dashboard without hand-writing API queries. Acquisition stays deterministic: no LLM takes part in any ingestion path. All enabled sources are keyless; a disabled source makes zero requests. The M01 provider contract, identity model, and failure semantics are preserved unchanged.

Read [architecture](../ARCHITECTURE.md), both [ADRs](../decisions/), [the source register](../SOURCES.md) (adoption states and the 2026-12-02 verification pass are the evidence base), [the roadmap](../ROADMAP.md), and the [M01 completion report](01-ingest-and-inspect-report-2026-12-02.md). The work uses a private, loopback-only environment with zero paid API usage.

## Current state: M01 assessment

M01 is merged (PR #2, head `ec7a7a2`). Verified on 2026-12-02 from this checkout: `ruff format --check` clean, `ruff check` clean, `mypy` strict clean (19 files), 56 tests passed against PostgreSQL 17. CI on PR #2 passed (two `test` runs, both success) and the post-merge push to `main` passed (`ci` and CodeQL success). Codex's five P2 review findings were fixed in `7adfea1`; no review findings remain open.

The architecture is accepted as-is. Issues worth addressing, each mapped to a batch:

| # | Issue from M01 | Resolution |
| --- | --- | --- |
| I1 | `build_provider` is a hardcoded if/elif; adding sources means editing core code. | M02A: explicit provider registry keyed by a per-source `kind`. |
| I2 | One scope per source config; no way to run e.g. Freehire Copenhagen and remote-from-DK as separate runs. | M02A: named scopes per source + `--scope`; expanded Freehire/Jobicy scopes. |
| I3 | No per-source health view; `/ingestion-runs` requires manual querying. | M02D: `GET /sources` health projection. |
| I4 | `/jobs` supports only a source filter; no text or work-mode filtering for browsing. | M02B: bounded `q` and `work_mode` filters + views. |
| I5 | Freehire guest tier returns `apply_url` redirect only, `listing_url` null. | Documented, no change: the redirect is the permitted outbound link and Freehire requires no attribution. |
| I6 | Provider closure signals (`closed_at`, board id-diffs, Jobicy status) are not acted on. | M02C/M03: absence-vs-closure rules below; M03 owns lifecycle transitions. |
| I7 | The provider contract is synchronous (`httpx.Client`); an MCP adapter is async. | M02C: adapter-owned bridge inside the sync contract, per ADR 0001. |
| I8 | No per-source retention/purge procedure, required before unattended collection. | M02C records per-source retention rules; M02D enforces them operationally. |

## Source adoption

Sources carry explicit [adoption states](../SOURCES.md#adoption-states-and-evidence-axes): `enabled`, `lookup-only`, `disabled-pending-approval`, `unverified`, `deferred`, `rejected`. The three evidence axes — technical accessibility, permission for automated acquisition **and** retention, demonstrated relevant coverage — must all hold for `enabled`; a probe or permissive robots.txt is not permission. The [M02 adoption plan](../SOURCES.md#m02-adoption-plan) assigns every candidate a state and batch. Never persist full description bodies; keep canonical source URLs and attribution links. Sources without a server-side Denmark filter return their feed within page bounds — relevance is evaluated at read time, never by rejecting rows at ingestion. `denmark_eligibility` stays `unknown`; provider filters are discovery signals.

Batch assignments: **M02A** — Freehire and Jobicy (expanded scopes) + Ashby boards `teton`/`pandektes`. **M02C** — Himalayas, Arbeitnow, Remotive, Remote OK, We Work Remotely RSS (all `enabled` candidates, live-verified there), Jobdanmark and Akademikernes Jobbank (`disabled-pending-approval` adapters, shipped disabled), Careers Denmark MCP (`lookup-only`; scheduled use only after written permission resolution). Lookup-only sources (Jobnet BFF, Jobindex RSS, JaJob, Matchjob MCP, Working Nomads) and deferred sources (The Hub, IT-Jobbank) get no adapter in M02.

## Batches and workstreams

The eight workstreams are retained, organized into four batches. Each batch has its own acceptance criteria, focused commits, and a dated completion report; batches are reviewed and accepted independently.

| Batch | Workstreams | Content |
| --- | --- | --- |
| **M02A — Acquisition foundation** | WS-1, WS-2, WS-6 | Provider registry and named scopes; source-level run cadence; expanded Freehire/Jobicy scopes; reusable Ashby adapter with verified boards `teton` and `pandektes`; necessary configuration and schema changes. |
| **M02B — Early inspection dashboard** | WS-8 | Minimal job browsing UI: Local / Remote / All views with honest treatment of unknown eligibility; text, source and work-mode filtering; attribution, original links, timestamps. Keep it small; see frontend direction below. |
| **M02C — Broad source expansion** | WS-3, WS-4, WS-5 + matching | Remote APIs and RSS providers; Danish acquisition providers; MCP client integration (scripted, no LLM); source-specific usage and retention policies; basic deterministic cross-source identity matching where authoritative evidence supports it. |
| **M02D — Operational ingestion** | WS-7 | Scheduling and source-specific cadence; `ingest --all`; source health reporting (`/sources`); retention enforcement; seven-day evaluation (non-blocking). |

### WS-1. Provider registry, named scopes, source-level cadence (M02A)

- Replace the if/elif in `build_provider` with an explicit registry mapping a per-source `kind` string to an adapter factory. Unknown kind → clear error, CLI exit 2. Config gains `kind` (default: the source key, so existing configs keep working).
- Named scopes: `[sources.<key>.scopes.<name>]` tables alongside the existing `[sources.<key>.scope]` (which becomes the `default` scope; backward compatible). `roleradar ingest --source X --scope NAME` selects a scope; unknown scope → exit 2 listing available names. Run records store the scope name and params as run data.
- **Limits are enforced per source, never per named scope.** Request-level minimum intervals (`min_request_interval_seconds`) live on the provider instance and apply across all scopes of that source. Add a source-level run cadence `min_run_interval_seconds` (default 0 = off): before creating a run, compare `now` with the latest run's `started_at` for that source across all scopes; if within the cadence, refuse with a dedicated CLI exit code (4) and make zero requests. Jobicy ships with 3660 s so its documented **one automated pass per hour** holds across all geographic scopes. No queue infrastructure — one in-process lock as in M01.
- Tests: registry resolution and unknown-kind error; scope selection and unknown-scope error; cadence refusal within the interval, allowed after it, and never with the default 0; all 56 pre-M02 tests pass unmodified.

### WS-2. Ashby board adapter (M02A)

- Provider kind `ashby`: keyless `GET {base}/posting-api/job-board/{board}` returning the whole board in one response; one `fetch_page` returns the entire board as a single page with `next_position=None`. Config: one source entry per board (`kind="ashby"`, `board="teton"`, `employer_label="Teton AI"`, `min_request_interval_seconds` ≥ 60, `min_run_interval_seconds` ≥ 3600). The config key (e.g. `ashby-teton`) is the occurrence namespace — Ashby IDs are unique only per board.
- Mapping: `external_id=id`, `title`, employer from config, `location_text=location`, `geography_text` from `address.postalAddress` (locality/region/country), `work_mode` from `workplaceType` (OnSite/Remote/Hybrid), `employment_type` from `employmentType`, `listing_url=jobUrl`, `apply_url=applyUrl`, `published_at=publishedAt`.
- `isListed=false` rows are direct-link-only: they must not appear in the active feed and must not make a healthy run `partial` — exclude them without counting them as rejected, and document the choice. The board scope records `snapshot=complete_board` as run data so M03 can use id-diffs.
- **Absence is not closure:** M02A performs no missing/closure transitions at all. A complete successful board snapshot may later support a "missing + recheck" state (M03); it must never automatically imply canonical closure, and failed, partial, filtered, or suspiciously empty responses must never produce closure transitions.
- Fixtures + tests: board envelope, malformed rows, unlisted-row exclusion, empty board, invalid envelope, 404 (permanent), 429 (`Retry-After`), 5xx (transport), end-to-end run + deterministic replay.

### WS-6. Expanded Freehire and Jobicy scopes (M02A)

- `config.example.toml`: Freehire scopes `copenhagen` (existing default), `denmark` (`countries=DK`), `remote-dk` (`work_mode=remote&countries=DK`); Jobicy scopes `denmark-engineering` (existing default), `denmark-all` (`geo=denmark`), `eu-anywhere-engineering` (`geo=europe,anywhere&industry=engineering`). Only use parameters the provider honors — check `meta.ignored_params` live; the page fails on ignored configured params by design. Freehire also gets `min_request_interval_seconds=0.5` (nginx 2 req/s on offset requests); Jobicy gets `min_run_interval_seconds=3660`.
- Live-verify each new scope with ≤2 pages of ≤10 (Freehire) and, because of the one-pass-per-hour rule, **at most one Jobicy run per hour across all scopes** — verify one new Jobicy scope live in the M02A session and leave the rest to scheduled runs; demonstrate the cadence guard refusing an immediate second Jobicy run.

### WS-8. Early inspection dashboard (M02B)

- Extend `GET /jobs` with optional bounded `q` (1-100 chars; case-insensitive substring over title, employer_label, location_text, geography_text; `%`/`_` escaped) and `work_mode` (enum). Keep `source`, `limit` 1-100, `offset` ≥ 0, stable `id desc`, 422 outside bounds.
- Dashboard routes `/ui`, `/ui/jobs/{id}`, `/ui/sources`: Local / Remote / All views (work-mode based), filter form (`q`, `source`, `work_mode`), pagination, per-job attribution with `listing_url`/`apply_url` links, published/last-observed timestamps, provider-expiry-elapsed indicator, and eligibility shown honestly as `unknown` where unknown. Loopback-only, HTML-escaped, no external assets, works without JavaScript.
- **Frontend direction:** React + TypeScript remains the preferred candidate for the long-term interactive frontend (M05). For M02B prefer the smallest useful approach — a clearly-labeled *temporary* server-rendered inspection UI — and avoid substantial throwaway architecture; if a minimal React+TS setup is cheaper to review than a throwaway template layer, that is acceptable, but the UI must stay small and explicitly interim.

### WS-3. Remote-from-Denmark APIs and RSS (M02C)

One module + fixtures + tests per source (Himalayas `country=DK` search + browse; Arbeitnow `?page=`; Remotive single GET with ≤4/day source cadence; Remote OK single GET skipping the legal-notice element; We Work Remotely RSS via stdlib XML with browser-like UA), following the M01 adapter patterns. Identities: `guid`/`slug`/`id`. Feed-level `work_mode=remote` for the remote-only feeds. Geography evidence (`locationRestrictions`, `candidate_required_location`, `location`, region text) → `geography_text`. Cadence and request intervals are source-level config, as in WS-1.

### WS-4. Danish acquisition providers (M02C)

Jobdanmark JSON POST search and Akademikernes Jobbank RSS adapters — **both ship `enabled=false`** (`disabled-pending-approval` in the register) until permission for persistent ingestion/retention is recorded in SOURCES.md; interim lookup-only. Absolutize relative canonical URLs; deadline → `expires_at` with day precision when date-only. Low volume, conservative intervals, browser-like UA.

### WS-5. Careers Denmark MCP client (M02C)

- Official Python MCP SDK (`mcp`) dependency (ADR 0001). Provider kind for `https://careersdenmark.dk/api/mcp`, one run-scoped client session, synchronous `Provider` contract preserved via an adapter-owned bridge. Preserve the verified protocol evidence (negotiated `2025-11-25`; `search_jobs` → `structuredContent.jobs` + `next_cursor`, cursor follow verified; `get_job` fields; no LLM) and record the live `tools/list` schemas in SOURCES.md.
- Scripted no-model proof: a CLI probe performing initialize/tools/list/search_jobs with zero model calls, sanitized output.
- State stays `lookup-only` unless unattended acquisition and retention permissions are resolved in writing in SOURCES.md; only then may it become `enabled` for scheduling.

### WS-7. Operational ingestion (M02D)

- `roleradar ingest --all [--max-pages N]`: every enabled source once, sequentially, one lock, one run record per source, respecting each source's cadence; disabled sources skipped with zero requests. `roleradar schedule [--tick-seconds N]`: in-process loop running each enabled source whose latest run is older than its cadence; clean shutdown; no queue. Document a launchd/cron alternative invoking `ingest --all` hourly.
- Health API `GET /sources` and `GET /sources/{key}`: per source — key, kind, display name, site, enabled, scope names, cadence, last run (outcome, stop reason, counters, failure summary), run totals by outcome, occurrence count, newest `last_observed_at` + computed freshness; never-run sources appear with nulls.
- Retention enforcement per the register's per-source rules (evidence only in M02C; enforcement operational here).
- **Seven-day evaluation, non-blocking:** start the schedule after the batch checks pass; it runs alongside later milestones. Recipe in DEVELOPMENT.md: start/stop commands and a query over `/ingestion-runs` reporting per source — runs attempted, completed/partial/failed, completion rate, retries, newest observation age, manual coverage sample. The report is delivered with the M03 review; it never gates unrelated development.

### Basic exact cross-source matching (M02C, per ADR 0002)

Before the feed becomes heavily duplicated, add **basic deterministic exact matching only where strong identity evidence exists** — a shared authoritative board posting ID/URL (e.g. Freehire `source`+`external_id` upstream fields pointing at the same Ashby board posting) or a verified identical canonical listing URL. Matching links existing occurrences to one canonical vacancy reversibly: all source occurrences are preserved, the match decision is recorded with its evidence, and it can be undone. **No title-only matching, no fuzzy automatic merges, no embeddings, no LLM deduplication.** Similarity may only nominate pairs for later review. M03 keeps comprehensive entity resolution and lifecycle handling.

## Acceptance checks

Report evidence in these categories for every batch — never enable a questionable source to satisfy a numerical target:

- Implemented provider adapters (kinds, with fixture-test coverage).
- Enabled source instances and configured search scopes (names, params).
- Successful live runs (per source/scope: pages, requests, rows seen/rejected/inserted/updated, retries, stop reason, elapsed, limits encountered).
- Relevant vacancy yield (read-side counts of Denmark/Copenhagen-relevant and remote-from-Denmark rows; provider-reported match counts labeled as such).
- Observed overlap (duplicate sightings across scopes/sources, with the evidence used).
- Permission or access blockers encountered.
- Unknown eligibility and unresolved location evidence (counts, kept inspectable).

Batch-specific criteria:

| Batch | Acceptance criteria |
| --- | --- |
| M02A | Fresh install works (`uv sync --locked`, compose, `alembic upgrade head` twice); all pre-M02 tests pass unmodified; registry/kind/scope/cadence unit tests pass; Ashby fixtures + end-to-end + replay tests pass; bounded live runs per table below with ≥1 uniquely identified real vacancy per enabled source instance; run records carry scope names; the Jobicy cadence guard demonstrably refuses a second in-hour run; ruff/mypy/pytest/CI green; no live payloads, secrets, or description bodies in the diff; no schema migration unless needed (document if added, applied twice in CI). |
| M02B | `/jobs` `q`/`work_mode` filters bounded and tested (422 outside bounds); `/ui` views render seeded jobs with attribution links, honest unknown eligibility, and working filters; no external assets in the HTML; API unchanged otherwise; checks green. |
| M02C | Each adopted source live-verified within its source-level limits and recorded in SOURCES.md with state updates; MCP scripted no-LLM proof recorded + written scheduled-use decision; exact-match tests: shared-ID/URL pairs merge reversibly with zero false merges on synthetic adversarial cases (same title, different IDs stay separate); no closure transitions from partial/failed/filtered/empty responses (tests); retention rules recorded per source; checks green. |
| M02D | Cadence respected across scopes (tests + live demonstration); `ingest --all` and `schedule` behave under lock (exit codes, stale-run reconciliation); `/sources` shapes incl. never-run sources; seven-day evaluation recipe documented and started, explicitly non-blocking; checks green. |

## Bounded live verification — M02A

Re-verify terms/access first (one GET of each terms/docs page), then run bounded ingestion, counting retries as requests:

| Source/scope | Bounded live check | Hard limits |
| --- | --- | --- |
| freehire `copenhagen`, `denmark`, `remote-dk` | ≤2 pages of ≤10 each | 300 req/60 s/IP; ≤2 req/s with `offset` (0.5 s interval configured); check `ignored_params` |
| jobicy — at most ONE run this session (e.g. `eu-anywhere-engineering`) | ≤2 pages of ≤5 | 30 req/s shared; ≥1 s spacing; ≤1 pass/hour across all scopes (cadence guard) |
| ashby `teton`, `pandektes` | 1 GET each | none published; ≥60 s per board |

If a provider is unavailable or returns zero, document the live gate as pending and keep the deterministic fixture results.

## Non-goals

M02A: dashboard, scheduling/`--all`/health API, MCP, non-Ashby adapters, any cross-source matching, closure transitions. Overall M02: full dashboard views and bilingual search (M05), ranking (M06), tracking (M07), Greenhouse/Lever and further ATS adapters, employer-registry expansion beyond the two verified boards, scheduled use of lookup-only or pending-approval sources, paid/keyed APIs, scraping, LinkedIn, and any LLM involvement in acquisition. The seven-day evaluation never blocks later milestones.

## Deliverables and completion reports

Per batch, on a focused branch from the accepted base: code + synthetic fixtures + tests, `config.example.toml` entries with each source's constraints, CI green, updated [DEVELOPMENT.md](../DEVELOPMENT.md) and [SOURCES.md](../SOURCES.md) (live evidence + state changes), and a dated report next to this brief (`02a-acquisition-foundation-report-<date>.md`, etc.) containing:

1. Branch, head commit, setup and verification commands, exact check results.
2. Per-source/scope live table (scope, pages, requests, rows, retries, stop reason, elapsed, limits encountered) plus the evidence categories above.
3. Acceptance criteria met/pending with reproducible evidence (replay, failure, cadence, identity).
4. Owned decisions and deviations, permission resolutions, and open questions for review.

## Handoff

Implement one batch at a time (M02A now), committing workstream by workstream so each is reviewable independently. Run the automated checks and the bounded live verification, document results, push the branch, open a PR, and hand back to Codex for review. The owner authorizes merging; do not merge yourself, and do not start M02B–D before M02A is accepted.

## Findings carried forward from M02B (2026-12-02)

Recorded in the [M02B completion report](02b-early-inspection-dashboard-report-2026-12-02.md#4-findings-carried-forward-to-later-milestones-documented-for-review); relevant to the batches below:

1. **Shared provider request pacing (M02D):** request pacing (`MinIntervalGate`) resets between ingestion invocations. When scheduling lands, enforce per-source request limits across invocations, not only within one run.
2. **Timeouts vs pacing (M02C/M02D):** request timeouts do not account for elapsed provider pacing waits; add a regression test and fix if straightforward.
3. **Ashby secondary locations (M02C adapter work / M04):** the Ashby adapter maps only the primary location; secondary addresses on multi-location postings are omitted.
4. **No last-write-wins field resolution (M02C/M03):** `apply_page` currently overwrites canonical claim fields on re-observation. Once cross-source matching links multiple occurrences to one canonical vacancy, field resolution must use field-specific evidence and recency per ADR 0002 — never last-write-wins.
5. **Source-filtered pagination under multi-occurrence vacancies (M02C/M03):** keep `count(distinct vacancy.id)` + join + `unique()` semantics correct (and tested) when canonical vacancies acquire several occurrences.
6. **Relationship loading efficiency (M05):** the API builds full occurrence lists per list row (N+1 lazy loads); fine at ~100 rows — evaluate joined/selectin loading as the catalog grows.
