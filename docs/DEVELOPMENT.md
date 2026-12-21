# Development

Milestone 01 is implemented: one Python package (`roleradar/`) run by uv, a
loopback-only PostgreSQL 17 via Docker Compose, an ingestion CLI, and a
read-only FastAPI inspection API. CI (`.github/workflows/ci.yml`) runs the
same Python 3.13 and PostgreSQL 17 as local.

## Run locally

1. Install uv and a Docker engine with Compose.
2. Run `uv sync --locked` from the repository root. This pins Python 3.13
   (`.python-version`) and creates `.venv/` with the locked dependencies. The
   project itself is NOT installed into `.venv/` (`[tool.uv] package = false`
   in `pyproject.toml`), so there is no editable-install `.pth` file to break —
   run all CLI commands from the repository root as
   `uv run python -m roleradar ...` (see
   [Running the CLI from source](#running-the-cli-from-source)).
3. Run `docker compose up -d db`. The database binds to `127.0.0.1:5432` only.
4. Configuration comes from `config.toml` (git-ignored; copy
   `config.example.toml`) or `ROLERADAR_CONFIG`; the database URL can be
   overridden with `ROLERADAR_DATABASE_URL`.
5. Run `uv run alembic upgrade head`. Running it again at head is a no-op.
6. Run the two bounded live commands from
   [the milestone](milestones/01-ingest-and-inspect.md#implementation-sequence):

   ```sh
   uv run python -m roleradar ingest --source freehire --max-pages 2 --page-size 5
   uv run python -m roleradar ingest --source jobicy --max-pages 2 --page-size 5
   ```

   M02A adds named search scopes (`--scope NAME`, default `default`; scopes are
   `[sources.<key>.scopes.<name>]` tables in the config) and board sources:

   ```sh
   uv run python -m roleradar ingest --source freehire --scope remote-dk --max-pages 2 --page-size 10
   uv run python -m roleradar ingest --source ashby-teton --max-pages 2
   ```

   M02C adds broad sources and catalog maintenance commands:

   ```sh
   uv run python -m roleradar ingest --source himalayas --max-pages 2   # hourly cadence
   uv run python -m roleradar ingest --source remotive --max-pages 1    # ≤4 req/day cadence
   uv run python -m roleradar reconcile-matches [--dry-run]   # deterministic partition-planner
                                                     # pass over the whole catalog under
                                                     # the writer lock (no network)
   uv run python -m roleradar probe-mcp --source careersdenmark --max-pages 2
                                                     # scripted no-LLM MCP lookup
                                                     # (lookup-only; persists nothing)
   ```

   M03B (availability and discovery, ADR 0005) adds typed availability
   evidence and lifecycle handling; migration `0005_availability_ledger`
   adds the occurrence status/omission columns, `board_coverage`,
   `vacancy_closure_facts`, `provider_requests.group_key` (pre-upgrade rows
   backfilled by host), the per-run status counters and `source_policies`.
   Run upgrades with the scheduler stopped. Availability-aware reads:

   ```sh
   curl 'http://127.0.0.1:8000/jobs?availability=inspect'   # all retained
                 # entries labelled with state/reason/evidence time; the
                 # default (availability=discoverable) is the normal discovery
                 # feed. Independent of view=local/remote/all.
   curl http://127.0.0.1:8000/catalog/summary   # now includes
                 # by_availability / discoverable_vacancies / availability_now
   curl http://127.0.0.1:8000/sources/jobicy    # includes recheck_due
   ```

   M06A (deterministic relevance, read-time only) adds an OPT-IN ordering to
   the discovery read path — the default `order=newest` (newest-ID-first) is
   unchanged:

   ```sh
   curl 'http://127.0.0.1:8000/jobs?view=local&order=relevance'  # relevance order
   curl 'http://127.0.0.1:8000/jobs/42?order=relevance'           # detail + explanation
   ```

   Relevance is computed over the qualifying set BEFORE pagination with a
   deterministic tie-break; each item carries a `relevance` explanation
   (dimension values, contributing field + matched term + source, reasons,
   unknowns, suitability/uncertainty). Nothing is persisted and no provider
   requests are made. The owner's preference profile is PRIVATE: copy
   `profile.example.toml` to `profile.toml` (git-ignored) and edit it; it is
   loaded from `[ranking].profile_path` in config.toml (default
   `profile.toml` next to the config file; `""` disables). A missing file
   uses the neutral built-in default; an invalid file is a config error.
   The dashboard exposes the same opt-in via the "Order" select.

   M04B1 registers three Lever boards (`lever-veo`, `lever-inpay-2` global; `lever-seb` EU).
They ship DISABLED pending a reviewed retention policy: `roleradar ingest --source lever-veo`
exits 2 with zero requests, and `roleradar boards list` / `boards verify` show their registry
state and durable bindings. The Lever list is always fetched ungrouped and unfiltered
(`mode=json&skip&limit` only); the shared `lever-postings-api` request group paces both API
hosts (30 s minimum interval, 20 requests / 60 s window). See [docs/SOURCES.md](SOURCES.md)
(M04B1 Lever section) for the bounded live verification and the permission/retention analysis.

Jobicy batch status verification runs INSIDE the source's own eligible
   pass (same lock, cadence, request groups and pacing — never a separate
   poller): `uv run python -m roleradar ingest --source jobicy` (or `--all` / `schedule`)
   commits feed pages first, then bounded status batches (oldest attempt
   first), reported via the run's `status_batches` / `status_ids_checked` /
   `status_failures` counters, kept separate from discovery-run denominators.
   Sources with `avoid_minute` set (Jobicy: 0) are skipped with zero requests
   when a run starts in that wall-clock minute. Shared provider/host request
   groups (`[[request_groups]]`, e.g. `jobicy` for jobicy.com and
   `ashby-posting-api` for api.ashbyhq.com) enforce their rolling window and
   minimum interval across all member sources and endpoints, on top of
   per-source limits; every outgoing attempt (retries included) is recorded
   under the group key. `eval-report` additionally prints per-source status
   counters, longest observed run gap, and per-group request counts.

   M03A adds the local identity-correction surface (all under the same writer
   lock, all with `--dry-run` previews; HTTP stays read-only):

   ```sh
   uv run python -m roleradar matches inspect --vacancy ID
                 # members, accepted edges (rule/version/endpoints), blocked
                 # (rejected) candidate edges, alias/split outcomes
   uv run python -m roleradar matches reject SOURCE:EXT_A SOURCE:EXT_B [--dry-run]
                 # persist a durable pair rejection and replan (idempotent)
   uv run python -m roleradar matches reverse MATCH_ID [--dry-run]
                 # reverse a current match decision: records the durable
                 # rejection and replans
   uv run python -m roleradar matches split --vacancy ID SIDE_A SIDE_B [--dry-run]
                 # reviewed two-way partition (comma-separated source:external_id
                 # lists); records every cross-pair as a durable rejection
   ```

   M02D adds operational ingestion (WS-7):

   ```sh
   uv run python -m roleradar ingest --all [--max-pages 2] [--scope next]
                 # every ENABLED source once, one lock, one run record per source;
                 # --scope next (default for --all) rotates each source's named
                 # scopes deterministically; disabled/lookup-only sources are
                 # skipped with zero requests; a source whose cadence has not
                 # elapsed is skipped with zero requests (normal, not an error)
   uv run python -m roleradar ingest --source freehire --scope next   # rotation for one source
   uv run python -m roleradar schedule [--tick-seconds 300] [--max-pages 2] [--max-ticks N]
                 # in-process loop, one pass per tick, clean SIGINT/SIGTERM
                 # shutdown; eligibility derives from the latest run's start
                 # only, so sleep/downtime never creates a catch-up backlog
   uv run python -m roleradar retention --all [--dry-run]   # enforce per-source retention
                 # (Himalayas: remove expired stored occurrences; provider-content
                 # removal, never canonical closure)
   uv run python -m roleradar eval-report [--days 7]        # operational evaluation metrics
   ```

   Source-level request limits are enforced across separate invocations via the
   persistent request ledger (`provider_requests`): `min_request_interval_seconds`
   paces from the last recorded request of the source, and
   `max_requests_in_window` / `request_window_seconds` cap requests in a rolling
   window (e.g. freehire 280/60 s, remotive 4/86400 s, jobicy 25/60 s plus its
   one-pass-per-hour run cadence). `ingest --all` exit codes: `0` all attempted
   runs completed, `1` any partial/failed, `2` usage/config error, `3` lock busy.
   Single-source ingest exit codes: `0` completed, `1` partial/failed, `2`
   disabled, unknown source/scope, unregistered kind, `3` lock busy, `4` cadence
   not elapsed (zero requests).

   Enabled sources in `config.example.toml`: freehire, jobicy, ashby-teton,
   ashby-pandektes (M02A) plus himalayas, arbeitnow, remotive, remoteok,
   weworkremotely (M02C, all keyless, source-level cadence + request-window
   caps in config, enforced across invocations by the request ledger).
   jobdanmark, jobbank and careersdenmark ship `enabled = false`
   (disabled-pending-approval / lookup-only per
   [SOURCES.md](SOURCES.md)): a disabled source makes zero requests in
   `ingest --source` (exit 2) and is skipped with zero requests by
   `ingest --all` / `schedule`. M03C: exit 5 = an infrastructure failure
   (database, migration/schema, ledger or catalog invariant) stopped the run —
   the pass stops and remaining sources are not started; such failures are
   never reported as ordinary source failures (`infrastructure_error:<category>`).
   Migration `0002_identity_and_geo` adds the `vacancy_matches` table,
   structured geography-evidence columns and the per-source `authority_tier`
   column; migration `0003_operational_state` (M02D) adds the
   `provider_requests` ledger, the `occurrence_removals` audit log and the
   per-run `retention_removed` counter; migration `0004_identity_and_erasure`
   (M03A, ADR 0004) adds stable vacancy handles (`state`, `anchor_occurrence_id`,
   `first_discovered_at`, `field_provenance`, nullable `title`), `match_edges`
   (typed minimal evidence, explicit endpoints) replacing `vacancy_matches`,
   `match_rejections` (durable pair rejections), `vacancy_aliases`, and rebuilds
   `occurrence_removals` to the allowlist (source, time, reason, counts) while
   scrubbing legacy content-bearing columns. Run upgrades with the scheduler
   stopped; apply to an existing catalog with `uv run alembic upgrade head`
   (verified on the M02D catalog via a disposable preview copy first, and on a
   clean database, run twice).

   M04A (ADR 0006) adds the typed employer/board registry. **Config upgrade:**
   add the `[[employers]]` / `[[boards]]` tables and the
   `[[matching.upstream_claims]]` decoder to `config.toml` (copy the new
   `config.example.toml`), register every board-scoped ATS source's namespace
   in `[[boards]]` with `base_url` = the vendor endpoint origin and
   `adapter.board` = the registered tenant, and drop any custom
   `[[matching.ats_posting_rules]]` (a legacy entry identical to the old
   built-in Ashby rule is accepted and ignored; anything else is a config
   error). ATS hosts are removed from `matching.canonical_url_patterns`
   (typed ATS URLs now resolve only through the registry). Migration
   `0006_board_bindings` adds the durable `board_bindings` table, seeds the
   two known live namespaces (`ashby-teton`, `ashby-pandektes`) from an
   explicit allowlist, binds any other populated board-shaped namespace from
   the reviewed config registry, and STOPS with a diagnostic if a populated
   board-shaped namespace has no reviewed binding. Run upgrades with the
   scheduler stopped (`ops/scheduler.sh ensure-stopped`), on a clean database
   (twice) and on a populated preview copy first. New CLI:

   ```sh
   uv run python -m roleradar boards list      # registry + durable binding state (read-only)
   uv run python -m roleradar boards verify    # under the writer lock, read-only check of
                                     # the reviewed registry vs durable bindings;
                                     # exit 2 on conflict
   ```

   Every writer command (`ingest`, `schedule`, `retention`, `reconcile-matches`,
   `matches`) syncs `board_bindings` under the lock BEFORE any provider request
   or catalog mutation; reassigning a populated namespace to another board is
   a config error (exit 2). Staged boards (`ashby-toogoodtogo`, `ashby-corti`,
   `ashby-light-inc`) ship `enabled = false`: `ingest --source` exits 2 with
   zero requests and `ingest --all` skips them. Bounded M04A smoke recipe
   (approved live boards only, scheduler stopped, isolated local database,
   one unfiltered metadata-only GET per approved board, group spacing
   respected, fixed request budget, stop at denial/429/schema drift, aggregate
   counts only in reports):

   ```sh
   ops/scheduler.sh ensure-stopped
   docker compose exec db psql -U roleradar -d postgres -c "CREATE DATABASE roleradar_m04a_smoke"
   ROLERADAR_DATABASE_URL=postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_m04a_smoke \
     uv run alembic upgrade head
   ROLERADAR_DATABASE_URL=... uv run python -m roleradar ingest --source ashby-teton --max-pages 1
   ROLERADAR_DATABASE_URL=... uv run python -m roleradar ingest --source ashby-pandektes --max-pages 1
   ROLERADAR_DATABASE_URL=... uv run python -m roleradar boards verify
   ROLERADAR_DATABASE_URL=... uv run python -m roleradar reconcile-matches --dry-run
   ```

   Rollback: `uv run alembic downgrade -1` drops `board_bindings` (the config
   registry still resolves the two known namespaces, so partitions are
   unchanged); re-apply with `uv run alembic upgrade head`.
7. Run `uv run python -m roleradar serve`. Query the loopback API at
   `http://127.0.0.1:8000/jobs` or open `http://127.0.0.1:8000/docs` for the
   OpenAPI UI. The API makes no network calls on startup and never ingests.

## Inspection dashboard (M02B)

The `frontend/` directory is a minimal React + TypeScript + Vite app that
browses the local catalog through the JSON API only. It has no backend of its
own and keeps the loopback-only boundary.

M05B turns it into a small app shell with four destinations on one root URL
(the existing query-state model — no router): **Browse** is the bare URL (All
scope, newest-first), **For You** (`?dest=foryou`) opens the Combined scope in
relevance order (`order=relevance`), **Live search** (`?dest=live`) mounts the
transient live lookup/search controls, and **Operations** (`?dest=ops`) shows
catalog inventory, recent ingestion runs, source health, retention
diagnostics, the configured area municipalities and the API/health links.
The geographic scope (`view=all|local|remote|combined`), committed search
(`q`), filters (`source`, `work_mode`, `inspect`), order, page and the selected
vacancy (`job`) stay in the URL query, so old links keep working and
Back/Forward restore the committed URL; a detail dialog is focus-managed
(Escape/Close, inert background, focus restoration). Operational diagnostics
(`/ingestion-runs`, `/sources`) are fetched ONLY while Operations is mounted —
routine Browse/For You navigation requests just `/jobs` and `/catalog/summary`
and never dispatches a live provider POST. The appearance control (System /
Light / Dark) stores only the validated enum in `localStorage`
(`roleradar:appearance`) and applies it as `data-appearance` on `<html>`.

```sh
cd frontend
npm ci            # install the locked dependencies (Node.js >= 22)
npm run dev       # dev server on http://127.0.0.1:5173, proxies the API to
                  # http://127.0.0.1:8000 (override with ROLERADAR_API_TARGET)
npm test          # vitest + Testing Library interaction tests (synthetic data)
npm run typecheck # tsc --noEmit
npm run build     # production build into frontend/dist/
```

To serve the built dashboard from the API process (single loopback origin):

```sh
cd frontend && npm run build && cd ..
uv run python -m roleradar serve   # dashboard at http://127.0.0.1:8000/, API routes
                          # (/jobs, /catalog/summary, /ingestion-runs, /docs)
                          # keep precedence; without frontend/dist the API is
                          # served alone (--static-dir DIR to override)
```

M04E mode-C live lookup (ADR 0007 C), served when `[live_lookup].allow` is
non-empty: `GET /live/boards` lists the reviewed allowlisted boards and
`POST /live/lookup` with body `{"source": "<key>"}` performs ONE bounded
live page fetch (one list page per click, <=100 rows, hard 10 s dispatch cap,
shared request-ledger pacing under the writer lock; cooldown/busy answer with
zero dispatch). Responses are `Cache-Control: no-store` and transient — the
backend persists only allowlisted `provider_requests` accounting, never
provider content. These routes never fire on page load or filter changes;
only the explicit dashboard button POSTs.

M04F adds the Careers Denmark live SEARCH beside the board action, served when
`[live_lookup].search_allow` is non-empty (currently `["careersdenmark"]`,
whose `base_url` must be exactly `https://careersdenmark.dk/api/mcp` —
validated at config load; `[sources.careersdenmark].enabled = false` still
blocks ALL ingest/scheduler requests):

- `GET /live/search-sources` lists the reviewed search sources (read-only).
- `POST /live/search` with body `{"source", "query", "area", "pages"}` runs
  ONE bounded search: a trimmed 1-120 character keyword term, `area`
  (`copenhagen` = region `Hovedstaden` narrows retrieval + the editable
  `[area]` municipality list filters display; `denmark` = broader discovery
  excluding only explicit geographic mismatches, unresolved rows labelled),
  `pages` 1-2 (<=10 rows/page, <=20 rows/action). The MCP session is
  initialized once per action and `search_jobs` is called directly (no tool
  discovery); a valid opaque `next_cursor` is followed only within the action
  with the same arguments; the physical traffic is bounded at the transport
  (POST-only to the pinned endpoint, no redirects, no background GET/DELETE,
  <=4 HTTP attempts, 3 MiB aggregate decoded cap, 10 s action deadline, 2 s
  spacing, shared `careersdenmark-mcp` group quota of 2,000 attempts/24 h).
  Every physical attempt — initialize, the initialized notification, each tool
  POST — is charged to the request ledger immediately before transmission and
  reported separately from tool calls and observed HTTP requests
  (`accounted_attempts` / `tool_calls` / `http_requests`; `dispatched` is the
  compatibility flag "at least one attempt was accounted for"). Outcomes
  distinguish `empty` (zero raw postings) from `all_rejected`, `partial`,
  `filtered_empty`, plus `error`/`cooldown`/`busy`. Same no-store, transient,
  in-memory-only rules; queries/cursors/results/session IDs never persist.
- **Durable embargoes (M04F):** a valid `Retry-After` (seconds or HTTP-date)
  on any live scope is persisted in `live_embargoes` (migration
  `0007_live_embargoes`) as ONLY the scope key (request group / host / source)
  + absolute UTC expiry, checked under the writer lock on every path sharing
  the scope (board lookup, search, ingest preflight, `probe-mcp`), so an app
  restart cannot reopen it; recording keeps the latest active expiry, store
  failures fail closed, and a failed embargo write persists a fail-closed
  RECOVERY MARKER on disk (`[live_lookup].embargo_marker_dir`, scope key +
  absolute expiry only) BEFORE the writer lock is released, plus a
  pending-recovery write retried on later locked paths — so even an immediate
  restart cannot reopen an unresolved embargo. Rollback:
  `uv run alembic downgrade -1` drops `live_embargoes`; disable the live
  surface by emptying `[live_lookup].allow` / `search_allow`.
  **Durability guarantees and limitations (post-merge review):** the embargo
  is restart-safe when the database write succeeds (`embargo_persistence=
  "durable"`) or when only the database write fails but the marker file is
  writable (`"recovery_marker"`, still restart-safe; flushed into the DB on
  later locked paths). If BOTH durable mechanisms fail (or no marker dir is
  configured), the embargo is held in process memory only — fail closed for
  the current runtime, but NOT restart-safe — and the outcome reports
  `embargo_persistence="unresolved"` as an operational failure requiring
  intervention; the UI says so explicitly and never claims restart safety in
  that case. An unreadable/corrupt recovery marker is quarantined (renamed to
  `*.unreadable`, never deleted or treated as "no embargo") and every scope
  fails closed (`embargo_recovery_unreadable`) until an operator resolves the
  file. Outcomes report the persistence mode on both live endpoints.
- `roleradar probe-mcp --source careersdenmark` now shares the SAME boundary:
  it runs under the writer lock, honors the durable embargo and shared pacing
  (refused with exit 3 and zero requests when embargoed/cooldown), records a
  429 Retry-After as the durable embargo under the same lock before returning
  the sanitized failure, charges every physical attempt to the ledger, and
  prints AGGREGATE-ONLY output (counts, protocol facts, accounting line —
  never IDs, titles or cursors).
- The live MCP transport bounds one action with an ABSOLUTE deadline that
  cancels the whole action (every request's header wait, every response-chunk
  read, and bounded cleanup), requests `Accept-Encoding: identity` and refuses
  compressed responses so the 3 MiB aggregate cap counts DECODED bytes.

M05D turns the Live search destination (`?dest=live`) into one labelled
workspace with two visually distinct sections: **Employer board lookup**
(one explicit button per `/live/boards` entry — Veo, Inpay — each POSTing only
the source key to `/live/lookup`) and **Keyword search** (`/live/search-sources`,
currently Careers Denmark) with a keyword + area + 1–2-page form whose input is
sent only inside the explicit Search POST body. Both share the retained
catalog's row typography, evidence badges, disclosure and link primitives
(`job-row`/`badge`/`disclosure`/`action-link`), while staying clearly live: a
visible "Live results" header with source credit, lookup time, an absolute
expiry label and "Showing N of M returned", rows that expand in place by their
session-local ordinal (no route change, catalog detail request or provider
call), in-memory Returned/Relevance order plus the "In my area" display filter,
and the detailed request/page/rejection accounting behind a closed disclosure.
Scoped empty/partial Copenhagen results offer "Prepare a broader Denmark
search", which only selects the broader area in the form — an explicit Search
press is still required. All lifetime boundaries are unchanged: memory-only
results, absolute 15-minute expiry from action start re-checked at response
resolution, render, wake and BFCache restore, clearing on navigation/history/
reload/explicit clear/superseding action, late-response rejection, no-store,
and zero provider POSTs from typing, filtering, sorting, expanding, clearing
or navigating. M05D also fixes three M05C review findings in the discovery
view: a direct URL with an eligibility filter but no remote mode is visibly
normalized to `mode=remote` (the API keeps `work_mode`/`eligibility` as
separate params); the For You "Browse the same scope newest-first" shortcut
now sets an explicit `order=newest` URL override so a saved relevance Browse
preference cannot defeat it; and routine discovery notes no longer carry
global population counts (those stay in Operations, labelled unfiltered).

`GET /jobs` accepts bounded filters used by the dashboard: `availability`
(`discoverable` default / `inspect`, independent of `view`), `q` (1-100 chars,
case-insensitive literal substring over title, employer, location and
geography), `work_mode` (enum), `eligibility` (`eligible`/`ineligible`/
`unknown`, M02C), `view` (`local` = onsite/hybrid/unknown-mode with a SUPPORTED
workplace matching the configured `[area]` municipality list through the
shared conservative place matcher (M05A, `roleradar.catalog.workplace`:
whole place components on token edges, never raw substrings — "Lyngbyvej 20,
Aarhus" or "New Copenhagen, Alaska" never match; supported outside-area
workplaces and unresolved locations stay out and are distinguishable via the
per-row `workplace` verdict), `remote` = remote AND not
classified ineligible by explicit source restrictions, `all`, and (M05B)
`combined` = the UNION of the local and remote predicates (onsite/hybrid/
unknown-mode with a supported in-area workplace OR remote with confirmed-or-
unknown Denmark eligibility), one entry per canonical vacancy — explicit
remote incompatibility and out-of-area or unresolved workplaces stay out of
`combined` and remain accessible in `all`; the M05A matcher also taints a
whole place-name match when a later comma segment names a non-Denmark country
or region ("Copenhagen, Sweden"), while configured foreign municipalities
("Berlin, Germany" under `area=["Berlin"]`), city alternatives
("Copenhagen, London, Berlin") and newline-separated alternatives keep
qualifying), plus
`source`, `limit` (1-100) and `offset`. Pagination applies to unique vacancy
ids before limit/offset (multi-occurrence vacancies never duplicate a page).
Every job row (list and detail) carries the typed `workplace` verdict
(`in_area`/`outside_area`/`unresolved` with the contributing municipality,
field and source). `GET /jobs/{id}` accepts an opt-in `presentation`
(`list` = the same projection selection as the list row at this clock — a row
that no longer qualifies answers 409 with an explicit retained-inspection
path; `inspect` = all retention-visible evidence, labelled; omitted = the
legacy detail inspection contract), carried together with `order` and
`availability` by the dashboard.
M05C adds bounded evidence and discovery-age filters to `GET /jobs` (all
applied after the retention/availability projection and before the
canonical total, ordering and pagination, at one clock/snapshot — filtered
membership and totals are identical under `order=newest` and
`order=relevance`):

```sh
curl 'http://127.0.0.1:8000/jobs?role_family=software'          # software|ai_ml|data_engineering|adjacent|not_engineering|unknown
curl 'http://127.0.0.1:8000/jobs?seniority_signal=early'         # early|senior|unknown (title-derived)
curl 'http://127.0.0.1:8000/jobs?employment_signal=full_time'    # full_time|other_known|unknown (claim first)
curl 'http://127.0.0.1:8000/jobs?discovered_within_days=7'       # 7|30 only; inclusive interval ending at the request clock
curl 'http://127.0.0.1:8000/jobs?role_family=software&discovered_within_days=30&view=combined&order=relevance'
```

`role_family`, `seniority_signal` and `employment_signal` are derived with
the SAME shared classifiers as the relevance assessment
(`roleradar.catalog.ranking`), independently of the profile preference and
under either order; `unknown` is an explicit selectable value and an unset
filter preserves unknown rows. `discovered_within_days` reads the non-null
`first_discovered_at` of the presented projection (publication and later
sightings stay independent; absent or future discovery timestamps do not
qualify). Invalid enum values or any age other than 7/30 answer 422. When
relevance ordering (or an evidence filter) needs an assessment anyway it is
computed once per vacancy and shared between filtering and ordering; the
unfiltered newest-first path computes no assessment. The dashboard also
keeps a private Browse ordering preference: only the validated `newest` /
`relevance` enum is stored in `localStorage` (`roleradar:browse-order`,
next to `roleradar:appearance`), with precedence explicit `order` URL
parameter > saved preference > universal `newest`; For You and Live search
do not read it, and invalid or unavailable storage falls back to `newest`.

M03C: the normal discovery feed requires an eligible source link (absolute
HTTP(S) listing/apply URL) on a qualifying occurrence — linkless vacancies
leave the default feed and stay inspectable via `availability=inspect` and
the detail route, labelled `no_link` (ADR 0005: the feed stays actionable).
`GET /catalog/summary` returns catalog and per-source counts, eligibility
counts, the configured area list, and the outside-area vs unresolved split
(`local_outside_area` / `local_unresolved_area`). `GET /sources` and
`GET /sources/{key}` (M02D) return the per-source health projection shown in
the dashboard's Source health panel: enabled state, scopes, cadence and
request-window caps, last attempted run vs last success, run totals, last
serviced scope, occurrence/vacancy counts, newest observation + freshness,
next eligible run time, sanitized failure summaries, and retention state.
Job responses carry `published_at_precision` so date-only source publication
is never displayed as a precise midnight UTC instant.

## Seven-day operational evaluation (M02D, non-blocking; scheduler via launchd in M03C)

After the batch checks pass, start the schedule on the dev Mac and let it run
alongside later milestones — it never gates M03 or other work. M03C provides a
minimal macOS-native launchd wrapper (`ops/scheduler.sh` + rendered
`ops/com.roleradar.scheduler.plist`) because a shell `nohup … &` scheduler did
not survive coding-session restarts; launchd keeps exactly one detached
`roleradar schedule` process alive (KeepAlive), with persistent unbuffered
logs in `~/Library/Logs/roleradar/scheduler.log`. The job is launched as
`uv run python -m roleradar schedule ...` with `WorkingDirectory` set to the
repository root — the run-from-source command form above — so it needs no
`PYTHONPATH` workaround. The privacy boundary is
unchanged: the scheduler runs only the local CLI (PostgreSQL on 127.0.0.1,
configured provider APIs); the read API stays loopback-only.

```sh
# install registers the job but does NOT start it and does NOT arm a restart
# condition (RunAtLoad=false AND KeepAlive=false at install) — no
# automatically starting service without owner approval:
ops/scheduler.sh install        # renders ~/Library/LaunchAgents/com.roleradar.scheduler.plist
ops/scheduler.sh start          # explicit owner-approved start: re-renders KeepAlive=true,
                                # bootstraps (starts now), refuses a duplicate instance
ops/scheduler.sh status         # launchd state, pid, KeepAlive state, duplicate check, log tail
ops/scheduler.sh logs [N]       # persistent log tail
ops/scheduler.sh stop           # unregisters the job (launchctl bootout sends SIGTERM —
                                # clean shutdown after the current source — and removes the
                                # KeepAlive restart condition) and re-renders KeepAlive=false,
                                # so ingestion cannot resume during a stop
ops/scheduler.sh render [true|false] [out]   # render the plist for review without installing
ops/scheduler.sh remove         # stop + unregister + delete the rendered plist (logs kept)

# BEFORE migrations or live catalog writes, verify the scheduler is stopped —
# ensure-stopped fails if any scheduler process is running, the launchd job is
# loaded with a PID, or the rendered plist still has KeepAlive=true (the DB
# advisory lock also rejects duplicate writers, but migrations do not take it):
ops/scheduler.sh ensure-stopped
# equivalent manual check: pgrep -f "roleradar schedule"
```

M09A.2 adds the scheduler's SEPARATE, explicit authorization (ADR 0009). The
owner approves the scheduler's enabled sources, cadence, scope, request budget,
retention and deployment config once, recorded as a local non-secret digest
(config file bytes + tick/page budget + launchd label) in an owner-readable
file outside the checkout (default `~/.config/roleradar/scheduler-approval.json`,
mode 0600 — never config content or credentials). `start` verifies the approval
and refuses when it is missing, revoked, or mismatched; the rendered job passes
`--approval-file`, so the running scheduler re-verifies the approval before the
first pass and before EVERY pass and fails closed (exit 2, zero provider
dispatch) on any drift after login, restart, or a material config change.
`stop` disarms both restart conditions but REMEMBERS the approval (a maintenance
stop leaves the jobs disarmed until an explicit `start`, which re-verifies).

```sh
ops/scheduler.sh install        # register disarmed (RunAtLoad=false, KeepAlive=false)
ops/scheduler.sh approve        # record the approval digest (owner action)
ops/scheduler.sh start          # verify approval, then arm KeepAlive + bootstrap
ops/scheduler.sh stop           # unregister + KeepAlive=false; approval kept
ops/scheduler.sh revoke         # remove the approval (start then fails closed)
ops/scheduler.sh status         # launchd state + approval validity + pid + log tail
```

The same record is managed from Python (`uv run python -m roleradar
schedule-approval approve|revoke|verify|status --file ... --tick-seconds N
--max-pages M`), which is what `schedule --approval-file F` re-verifies per pass.

A plain in-process loop also remains supported for ad-hoc runs:
`uv run python -m roleradar schedule --tick-seconds 300 --max-pages 2 --max-ticks N`
(SIGINT/SIGTERM stops cleanly after the current source), or an OS-level
schedule invoking the bounded CLI hourly
(`7 * * * *  cd /path/to/roleradar && uv run python -m roleradar ingest --all --max-pages 2`).

Report the evaluation results when the ACTUAL observation window completes —
state the real window and any documented interruptions; do not imply seven
uninterrupted days. A reported gap has no attributed cause without independent
evidence (never label it Mac sleep without corroboration). Source cadence
permits one eligible run on wake and does not accumulate a catch-up backlog.

Keep account credentials and local settings out of version control. Bind the
database and API to loopback. Keep live sample data in the local database. To
remove sample data, drop and recreate the database
(`docker compose exec db psql -U roleradar -d postgres -c "DROP DATABASE roleradar" -c "CREATE DATABASE roleradar"`)
and re-run `uv run alembic upgrade head`.

## Personal vacancy review (M07A)

M07A adds personal save/dismiss/restore decisions on retained catalog
vacancies (ADR 0008). Decisions live in the `vacancy_decisions` table added by
migration `0008_vacancy_decisions`; apply it with the usual
`uv run alembic upgrade head`. Each row stores only the decision state
(`saved`/`dismissed`), the UTC decision time, the original requested vacancy
handle (no foreign key — handles can be merged away into aliases), and the
captured occurrence anchor (`ON DELETE SET NULL`, cleared by the retention
purge in the same transaction). Provider content is never copied into decision
rows.

API (all responses `Cache-Control: no-store`; mutations require a loopback
Host, an exact same Origin when one is sent, a ≤ 16 KiB JSON body):

- `GET /review?tab=saved|dismissed|conflicts&limit=25&offset=0` — one
  snapshot clock; `counts` for all three tabs plus `total/limit/offset/now`.
- `PUT /review/vacancies/{job_id}` — `{state, basis}`; `basis` is the opaque
  `action_basis` issued on a read (`v1.<payload>.<HMAC>`). Re-derived under the
  writer lock; a stale basis returns 409.
- `PUT /review/decisions/{decision_id}` — clear one reference-only decision.
- `POST /review/undo` — `{receipt}`; reverts the last committed change within
  ten minutes. Receipts are in-process only and are forgotten on restart; the
  decision itself persists across restarts.
- `GET /jobs` / `GET /jobs/{id}` carry `personal_state` and `action_basis` per
  row; effective dismissals are excluded before total, ordering and
  pagination. The Vite dev proxy forwards `/review` as well as `/jobs`.

Restore semantics: Restore clears the personal decision (it does not reopen a
vacancy); on a conflict it clears the whole group atomically. Undo recreates
cleared decisions with fresh IDs and their original decision time; an Undo
never overwrites a newer decision and is rejected stale if identity changed
since. Mode-C live results stay transient — no decisions, provider references,
canonical vacancies or identity edges are created from them.

`serve` validates that the bind host is loopback and exits 2 otherwise:
`uv run python -m roleradar serve --host 127.0.0.1 --port 8000`.

## Private HTTPS access (M09A.1, ADR 0009 — implemented; activation is an owner gate)

M09A.1 adds the opt-in private deployment mode beside the default `local`
mode. Configuration lives under the existing `[api]` table (real hostnames and
logins only in the git-ignored `config.toml`; `config.example.toml` carries
placeholder-only values):

```toml
[api]
host = "127.0.0.1"          # deployment default, unchanged
port = 8000
deployment_mode = "tailscale-serve"        # omission selects "local"
private_origin = "https://<machine>.<tailnet>.ts.net"   # implicit port 443 only
tailscale_owner_login = "<owner-login>"                  # one exact Serve login
```

Startup rejects invalid modes, partial private configuration, private
settings in `local` mode, and invalid shapes: the origin must be one
canonical `https://<machine>.<tailnet>.ts.net` (no wildcard, port, IP,
trailing dot, credentials, query, fragment or path), and the login must be one
printable value without commas or control characters
(`roleradar/deployment.py`).

`roleradar serve` in private mode enforces a startup preflight before
binding: bind exactly `127.0.0.1` (the `127.0.0.1:8000` default stands),
the reviewed loopback PostgreSQL DSN, and the built frontend artifacts
(`frontend/dist/index.html` must exist). It then runs one Uvicorn worker with
`proxy_headers=False` and no URL access logs. The loopback bind guard still
applies to config and `--host` overrides in both modes (exit 2 on any
non-loopback host).

The app itself applies a fail-closed boundary before every route and static
mount (`roleradar/api/private.py`): raw loopback socket peer, exactly one
`Host` equal to the configured authority, exactly one `Tailscale-User-Login`
equal to the configured owner login (missing/duplicate/foreign/underscore
variants rejected), and no `Tailscale-Funnel-Request` marker. Forwarded
host/scheme/IP/port headers carry no authority. Review writes (`PUT`/`POST`
under `/review/`) and live POSTs (`/live/lookup`, `/live/search`) additionally
require exactly one `Origin` equal to the configured origin,
`Sec-Fetch-Site: same-origin` when present, a single `application/json`
content type, and a 16 KiB body cap enforced while streaming (absent
`Content-Length` included) before any JSON parsing. The scope scheme is forced
to `https`, so links and trailing-slash redirects stay on the configured
origin and can never downgrade to HTTP or another host. Private responses are
`Cache-Control: no-store` (except hashed `/assets/*`), `Referrer-Policy:
no-referrer`, and frame-blocked (`X-Frame-Options: DENY` + CSP
`frame-ancestors 'none'`); the `roleradar.private` logger records only method,
a route category and status. Local mode is unchanged (loopback Host, exact
same Origin when supplied, Origin-less CLI review clients still work).

```sh
# synthetic private-mode check against a disposable database (scheduler stopped):
uv run python -m roleradar --config /path/to/private-test.toml serve \
  --host 127.0.0.1 --port 8000 --static-dir frontend/dist
# then drive it with the boundary headers, e.g.:
curl -H "Host: <machine>.<tailnet>.ts.net" -H "Tailscale-User-Login: <owner-login>" \
  https://<machine>.<tailnet>.ts.net/jobs   # via Tailscale Serve in real use
```

Tests: `tests/test_m09a1_private.py` (config validation, raw-ASGI boundary
cases, fail-closed reads/writes, M07A contracts under the boundary from two
clients, both live paths with mocked transports). See
[docs/PRIVATE-HOSTING.md](PRIVATE-HOSTING.md) for the owner activation
procedure; installed-client verification, source-policy approval and actual
remote activation remain explicit owner gates.

Private backup and restore (local only, never commit dumps): take a consistent
same-catalog dump and restore it into a fresh isolated database, then reapply
current obligations before serving:

```sh
docker compose exec -T db pg_dump -U roleradar -d roleradar --no-owner --no-privileges -f /tmp/roleradar_backup.sql
docker compose exec -T db psql -U roleradar -d postgres -c "CREATE DATABASE roleradar_restore OWNER roleradar"
docker compose exec -T db psql -U roleradar -d roleradar_restore -v ON_ERROR_STOP=1 -f /tmp/roleradar_backup.sql
# verify: alembic_version, vacancy_decisions rows, then serve with
# ROLERADAR_DATABASE_URL=...roleradar_restore uv run python -m roleradar serve --host 127.0.0.1 --port 8001
```

Keep the restore offline (or scrub it) when it could resurrect restricted
content; a purged anchor stays safely detached after restore. See the
[M07A completion report](milestones/07a-personal-vacancy-review-report-2026-12-07.md)
for the verified procedure and results.

## Automatic operation on the Mac (M09A.2, ADR 0009 — implemented; activation is an owner gate)

M09A.2 adds the launchd operation layer in `ops/`. Nothing is installed or
started by this code: installation registers the web job DISARMED, and every
activation (web start, scheduler approval/start, Serve, backups) is an
explicit owner action. All host state (approval records, blocked status,
expected Compose facts, DB DSN, key) lives in owner-readable files OUTSIDE
the checkout — default `~/.config/roleradar/` (mode 0700, files 0600) — never
in LaunchAgent arguments, the checkout, or logs.

```sh
# web service (one process, one worker, no autoreload):
ops/host.sh install     # register com.roleradar.web DISARMED (RunAtLoad=false, KeepAlive=false)
ops/host.sh start       # explicit arm: RunAtLoad=true + conditional KeepAlive, bootstrap now
ops/host.sh stop        # bootout (SIGTERM reaches the exec'd server) + disarm; failed stop = exit 1
ops/host.sh status      # launchd state, actual loopback listener, startup status, DB + schema
                        # preflight, sanitized Serve status; ROLERADAR_PROBE_HTTPS=1 adds the
                        # authorized HTTPS /ready probe
ops/host.sh update --release DIR [--allow-serve-off] [--allow-no-backup] [--resume-scheduler]
ops/host.sh render [armed|disarmed] [out]   # review the rendered plist
ops/host.sh logs [N]
```

`ops/web-wrapper.sh` runs the preflight before `exec`ing the server (so launchd
signals reach the process): duplicate-start guard on the exact managed pid
(never a broad name match), occupied-port refusal, Docker Desktop start at
login, and — with ONE effective Docker context (`--context`, verified per
attempt) on every command — inspection of the recorded Compose facts AND the
ACTUAL container via `docker inspect` (image, compose project label, mounted
volume + destination, running state, effective published port bindings:
loopback `127.0.0.1:5432` only). For a stopped database the wrapper checks the
configured bindings, starts the inspected container's full ID with
`docker start`, and verifies the effective bindings against the same ID.
Compose configuration drift cannot recreate the container during startup. The configured DSN must target the expected loopback
database, and the connection must prove it: `current_database()` +
`inet_server_port()` must match the expected database on port 5432 — a
different database with the same Alembic revision cannot satisfy preflight —
plus a real credential check (`SELECT 1`, not just `pg_isready`), the Alembic
head check against the recorded expected head, and config + built-frontend
presence. Every dependency call (docker/compose/inspect, `pg_isready`/`psql`,
alembic) runs under a short per-call timeout, so a hung dependency cannot
stall the attempt. Executables resolve to absolute validated paths (host-env
`ROLERADAR_*_BIN` pins, then the Apple Silicon Homebrew locations, then PATH);
a missing required executable is a clear `blocked:` failure. Failures are
bounded per attempt: a 5-minute startup budget, retry delays capped at 30 s,
and a launchd restart throttle of 60 s (`ThrottleInterval`) with conditional
`KeepAlive {SuccessfulExit=false}` — a permanent preflight failure records a
`blocked: ...` status and exits 0 (no same-session restart; an explicit
`host.sh start` after repair clears it), a temporary failure exits 1 and is
retried by launchd after the throttle, and a dependency that recovers within
the budget is recovered automatically in the same attempt. Server stdout and
stderr are piped through `ops/log-rotate.sh` (5 MiB per file + 3 rotations per
stream, owner-only files, the active descriptor really rotated), and the
launchd bootstrap log is bounded by the same policy: the wrapper replaces its
own stdout/stderr with the rotator immediately at startup.

`ops/host.sh update` is the staged, gated release procedure: it records the
old/new release and actual vs expected Alembic heads, prepares the staged
release BEFORE downtime (the preparation marker covers `uv.lock` AND the
frontend sources, so stale `dist` artifacts are never reused merely because
`uv.lock` is unchanged), quiesces both jobs (bootout success is verified) and
any manual writers, requires the Serve mapping down for maintenance — parsed
with the real `tailscale serve status --json` schema and FAILING CLOSED on
unreadable/ambiguous status — (or `--allow-serve-off`, then re-verified off),
takes an approved backup (or `--allow-no-backup`), applies reviewed migrations
explicitly, verifies the new revision, repoints the host env, then runs the
readiness probe. The probe refuses an occupied port before launching, signals
ONLY the process tree created by this invocation (including its uv child),
and accepts `/ready` only when it is answered by the prepared release itself
(release id + schema head) — an unrelated listener or a competing process
arriving during startup is left untouched and fails the update. After
`start`, the update checks that the listener belongs to the launchd job before
and after requesting `/ready`. The current release and schema must both match
before the update reports success or resumes acquisition. If startup fails,
shutdown goes through launchd. The report distinguishes verified shutdown and
disarming from an unknown state, and records whether migrations ran.

The app answers `/ready` beside the process-only `/health`: a bounded database
check (3 s connect + statement timeout) returning `{"status": "ready",
"release": ..., "assets": ..., "schema_revision": ...}` or 503 `{"status":
"unavailable"}`. The non-secret `release` identifier is `<version>+<assets
digest>` — a short digest of the SERVED frontend build (`roleradar/release.py`,
shared by the API, the wrapper's managed-release record and the update probe) —
so M09B can detect frontend updates even when the package version is unchanged;
`assets` carries the bare digest. Both endpoints stay under the private boundary
and no-store in private mode.

Private-mode responses cache ONLY successful (200) GET/HEAD responses for
recognized content-hashed build assets (`/assets/<name>-<hex hash>.<ext>`);
error responses and every other asset remain `no-store`. Private live-endpoint
validation errors are sanitized: schema failures never echo the request input
(so the live-search query cannot leak), and source errors carry static
messages.

```sh
# temporary synthetic proxy-header probe for the installed-client check
# (placeholder values on a disposable catalog; retire before live use):
uv run python -m roleradar probe-private-boundary \
  --url http://127.0.0.1:8000 --origin https://<machine>.<tailnet>.ts.net \
  --login <owner-login>
```

Keep both live allowlists empty for the installed synthetic probe. The
positive exact-Origin case reaches review request validation (HTTP 422) with
an empty JSON object. The review decision stays unchanged, and the negative
live requests reach neither provider route.

Encrypted local backup/restore (INERT until the owner approves storage, copy
scope, erasure and restore):

```sh
ops/backup.sh approve [--note ...]   # record approval; generate the owner-only key (kept SEPARATE)
ops/backup.sh run [--dest DIR]       # consistent pg_dump, encrypted at creation, manifest, rotation window
ops/backup.sh status
ops/restore.sh run --backup FILE.enc --target-db NAME   # isolated DB, writers off, verify + replay
```

A whole-database dump contains provider and derived content: the manifest
records release, schema, included source policies and outstanding removal
obligations, and affected backups must be retired by the earliest included
source deadline. The restore path replays known removals, re-applies current
source policies, runs the retention/purge and replan paths on the isolated
copy, and never touches the original database (kept until the owner approves
cutover; start with a fresh process — M07A rotates the Undo signing key).

### Seven-day operational evaluation (M09A.2 procedure)

After separate owner authorization of the scheduler, record seven consecutive
calendar days on the ACTUAL deployment (including downtime; UTC and local
start/end). At the start record release, source keys, cadence, scopes, tick
and the approved policy digest; record any mid-window config edits with
effective times. Use `uv run python -m roleradar eval-report --days 7` for
actual attempts, outcomes (including partial/interrupted), freshness, longest
gaps, scope coverage, retention and request-group counts, plus bounded local
evidence (tick/skip reasons, run and ledger summaries, an owner diary for
sleep/wake/logout/reboot/network/maintenance, and separate HTTPS reachability
samples). Browser availability and provider dispatch have different
denominators; do not add a remote uptime service or live provider probes for
measurement. Count due opportunities against the recorded cadence/eligibility
and latest run start; report skipped ones with their evidenced cause (busy,
embargo, budget, verified unavailability); count missed nominal intervals as
ESTIMATES only when enablement, cadence and outage bounds are recorded — they
contribute zero provider attempts. Record the live start date only when
authorized and observed. The ready-to-use report template (window/config,
scheduler and phone coverage, per-source results, after recovery, evidence
limits) and a simulated downtime/recovery example live in the
[M09A.2 brief](milestones/09a.2-automatic-operation.md#seven-day-operational-evaluation)
and the completion report.

## Verify a change

```sh
uv run ruff format --check
uv run ruff check
uv run mypy
uv run pytest
cd frontend && npm run typecheck && npm test && npm run build
# ops tooling (M09A.2): shell syntax + plist lint of the rendered templates
for f in ops/*.sh; do bash -n "$f"; done
ops/host.sh render armed /tmp/web.plist && plutil -lint /tmp/web.plist
ops/scheduler.sh render false /tmp/sched.plist && plutil -lint /tmp/sched.plist
```

Tests run against a disposable PostgreSQL database configured with
`ROLERADAR_TEST_DATABASE_URL` (default
`postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test`).
Create it once and apply migrations before the suite:

```sh
docker compose exec db psql -U roleradar -d postgres -c "CREATE DATABASE roleradar_test"
ROLERADAR_TEST_DATABASE_URL=postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test \
  uv run alembic upgrade head
uv run pytest
```

The suite uses synthetic fixtures and mocked HTTP; it makes no external
provider calls. CI repeats all of the above on PostgreSQL 17, including
applying the migration twice on a clean database.

Run the live probe explicitly when verifying provider availability, schema,
filters, authentication, rate behavior, or costs. Record request shape, scope,
outcome, and safe counts in the source register. Respect the provider's
request and retention rules.

Review public PR text, screenshots, and CI logs and artifacts for live
provider content, secrets, and personal data. Use synthetic records in
examples and screenshots. Report live checks with request shapes, aggregate
counts, and sanitized failures. [GitHub repository visibility](https://docs.github.com/en/repositories/managing-your-repositorys-settings/managing-repository-settings/visibility).

## Running the CLI from source

RoleRadar is an application run from the source tree, not an installed
library. `pyproject.toml` sets `[tool.uv] package = false`, so `uv sync
--locked` installs only the dependencies and never creates an editable-install
`.pth` file in `.venv`. Run every CLI command from the repository root as:

```sh
uv run python -m roleradar <command> ...
# reliable startup command for the API:
uv run python -m roleradar serve
```

`python -m` puts the repository root first on `sys.path`, so the `roleradar/`
source tree is imported directly — no `.pth` file, no `PYTHONPATH`, and no
`chflags` repair after `uv sync`. This works identically on macOS and Linux
with any CPython 3.13 point release.

Background (the former macOS issue): uv marks the files it installs on macOS
with the `UF_HIDDEN` flag, and CPython 3.13 point releases skip hidden `.pth`
files in `site.py` (`site.addpackage`). The old editable install therefore
stopped working after every `uv sync`, and `uv run roleradar ...` failed with
`ModuleNotFoundError: No module named 'roleradar'`; the manual workarounds were
`chflags nohidden .venv/lib/python3.13/site-packages/_editable_impl_roleradar.pth`
or prefixing commands with `PYTHONPATH=$PWD`. With `package = false` no such
`.pth` is ever created, so neither workaround is needed. `uv run alembic ...`
keeps working as before because `alembic.ini` sets `prepend_sys_path = .`, and
the launchd scheduler (`ops/scheduler.sh` + `ops/com.roleradar.scheduler.plist`)
uses the same `uv run python -m roleradar schedule ...` command form with
`WorkingDirectory` set to the repository root, so it needs no `PYTHONPATH`
either.

## Hand a milestone back

Branch from the reviewed base and keep changes scoped to the milestone. Run
the brief's acceptance checks and add a dated completion report next to the
brief. Include exact commands, test results, safe live counts, and outstanding
dependencies. Preserve local databases and existing workspace changes. Use
the [agent instructions](../AGENTS.md) to route architecture and scope
decisions.
